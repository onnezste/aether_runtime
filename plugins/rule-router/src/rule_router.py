"""Four-tier router for picking which Model provider handles each turn.

Tiers (in order, first match wins):

    L1  rules         — regex / keyword / length match → fixed model
    L2  per-user prefs — session_id / user_id → preferred model
    L3  classifier    — short cheap model decides "complexity tier"
    L4  online learning — adjust rule weights from outcomes

The router exposes Router:1.0 with one method:

    route(messages, available, hints={}) → str   # model identifier

`available` is the list of registered Model providers (their tag strings).
`hints` is open-ended metadata: {"session_id": ..., "user_id": ..., "ts": ...}.

Calling code is responsible for passing the returned model identifier
to Model.complete(... model=<name>).
"""
from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# Hardcoded default rules (operator overrides via L2/L4 file).
DEFAULT_RULES: list[dict[str, Any]] = [
    # Short greetings → cheapest tier
    {"name": "tiny", "pattern": r"^(hi|hello|hey|yo|ping|sup)\b", "model": "qwen3:0.5b"},
    # Long messages or code-block likely → bigger tier
    {"name": "code", "pattern": r"```|def |class |SELECT |INSERT ", "model": "qwen3:8b"},
    {"name": "long", "min_chars": 600, "model": "qwen3:8b"},
]


@dataclass(slots=True)
class _RuleStats:
    fires: int = 0
    wins: int = 0  # decremented if outcome is bad

    @property
    def weight(self) -> float:
        if self.fires == 0:
            return 1.0
        return max(0.05, min(2.0, self.wins / self.fires + 1.0))


@dataclass(slots=True)
class _UserPref:
    user_id: str
    model: str
    set_at: float = field(default_factory=time.time)


class RuleRouterPlugin:
    name = "rule-router"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self.rules: list[dict[str, Any]] = list(DEFAULT_RULES)
        self.user_prefs: dict[str, _UserPref] = {}
        self.stats: dict[str, _RuleStats] = defaultdict(_RuleStats)
        self.data_dir: Path = Path.home() / ".aether" / "router"

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        custom = kernel.get_config("router.data_dir")
        if custom:
            self.data_dir = Path(custom)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._load_state()
        kernel.register_capability(
            "Router",
            "1.0.0",
            self,
            provides=["route", "set_user_pref", "report_outcome", "stats"],
            trust_level="experimental",
        )
        kernel.log("info", "rule_router.registered", rule_count=len(self.rules))

    # ------------------------------------------------------------------
    # capability surface
    # ------------------------------------------------------------------

    def route(
        self,
        messages: list[dict[str, str]],
        available: list[str] | None = None,
        hints: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Pick a model. Returns {"model": "...", "rule": "...", "tier": 1|2|3|4}."""
        hints = hints or {}
        available = available or []
        last_user = next(
            (m for m in reversed(messages) if m.get("role") == "user"), None
        )
        text = (last_user or {}).get("content", "") or ""

        # L2 - per-user pref (checked before rules so user prefs win)
        user = hints.get("user_id") or hints.get("session_id")
        if user and user in self.user_prefs:
            pref = self.user_prefs[user]
            if not available or pref.model in available:
                return {"model": pref.model, "rule": f"user:{user}", "tier": 2}

        # L1 - rules
        chosen = self._match_rule(text)
        if chosen is not None:
            rule_name, model = chosen
            self.stats[rule_name].fires += 1
            if not available or model in available:
                return {"model": model, "rule": rule_name, "tier": 1}

        # L3 - classifier (cheap LLM) — best effort, optional
        cls = self._classify_complexity(text)
        if cls is not None:
            return {"model": cls, "rule": "classifier", "tier": 3}

        # L4 - learned default: pick the rule with the highest weight that has fired
        if self.stats:
            best_rule = max(self.stats.items(), key=lambda kv: kv[1].weight)[0]
            for r in self.rules:
                if r["name"] == best_rule:
                    return {"model": r["model"], "rule": best_rule, "tier": 4}

        # fallback
        fallback = available[0] if available else "qwen3:8b"
        return {"model": fallback, "rule": "fallback", "tier": 4}

    def set_user_pref(self, user_id: str, model: str) -> str:
        self.user_prefs[user_id] = _UserPref(user_id=user_id, model=model)
        self._save_state()
        if self.kernel is not None:
            self.kernel.audit("set_user_pref", user_id=user_id, model=model)
        return "ok"

    def report_outcome(self, rule: str, success: bool) -> str:
        """Caller signals whether the routed model produced a satisfactory answer."""
        s = self.stats[rule]
        s.fires = max(s.fires, 1)
        s.wins += 1 if success else -1
        self._save_state()
        return "ok"

    def stats_snapshot(self) -> dict[str, Any]:
        return {
            name: {"fires": s.fires, "wins": s.wins, "weight": s.weight}
            for name, s in self.stats.items()
        }

    stats = stats_snapshot  # alias to match provides

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    def _match_rule(self, text: str) -> tuple[str, str] | None:
        n = len(text)
        for r in self.rules:
            if "pattern" in r and re.search(r["pattern"], text, re.IGNORECASE):
                return r["name"], r["model"]
            if "min_chars" in r and n >= r["min_chars"]:
                return r["name"], r["model"]
            if "max_chars" in r and n <= r["max_chars"]:
                return r["name"], r["model"]
        return None

    def _classify_complexity(self, text: str) -> str | None:
        """Cheap heuristic — production swaps in a tiny LLM call.

        Note: we deliberately do NOT call a Model provider here to avoid
        circular dependency (Router resolves Model; Model would ask the
        Router back). Future enhancement is a `cheap_model` config that
        points directly at a low-tier model identifier.
        """
        if len(text) > 1200:
            return "qwen3:14b"
        if any(k in text.lower() for k in ("explain", "analyze", "why", "how does")):
            return "qwen3:8b"
        return None

    def _load_state(self) -> None:
        f = self.data_dir / "state.json"
        if not f.is_file():
            return
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return
        for uid, info in data.get("user_prefs", {}).items():
            self.user_prefs[uid] = _UserPref(uid, info["model"], info.get("set_at", 0.0))
        for name, s in data.get("stats", {}).items():
            self.stats[name] = _RuleStats(fires=s["fires"], wins=s["wins"])

    def _save_state(self) -> None:
        f = self.data_dir / "state.json"
        payload = {
            "user_prefs": {
                u.user_id: {"model": u.model, "set_at": u.set_at}
                for u in self.user_prefs.values()
            },
            "stats": {n: {"fires": s.fires, "wins": s.wins}
                      for n, s in self.stats.items()},
        }
        f.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                     encoding="utf-8")


def create_plugin() -> RuleRouterPlugin:
    return RuleRouterPlugin()
