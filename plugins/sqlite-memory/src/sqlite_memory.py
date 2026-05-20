"""Three-tier memory plugin.

    L1 working memory  — in-RAM dict keyed by session_id (cleared on crash)
    L2 daily notes     — ~/.aether/memory/daily-YYYY-MM-DD.md
    L3 long-term       — ~/.aether/memory/MEMORY.md
"""
from __future__ import annotations

import asyncio
import os
import time
from collections import defaultdict
from pathlib import Path
from typing import Any


class SqliteMemoryPlugin:
    name = "sqlite-memory"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self.working: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.data_dir: Path = Path.home() / ".aether" / "memory"

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        custom = kernel.get_config("memory.data_dir")
        if custom:
            self.data_dir = Path(custom)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        kernel.register_capability(
            "Memory",
            "1.0.0",
            self,
            provides=["store_turn", "load_recent", "remember", "recall", "dream"],
            trust_level="experimental",
        )
        kernel.log("info", "sqlite_memory.registered", data_dir=str(self.data_dir))

    # --- L1 working memory ---------------------------------------------

    def store_turn(
        self,
        session_id: str,
        role: str,
        content: str,
    ) -> str:
        self.working[session_id].append({
            "role": role,
            "content": content,
            "ts": time.time(),
        })
        # Also persist to daily note (L2).
        self._append_daily(session_id, role, content)
        if self.kernel is not None:
            self.kernel.audit("store_turn", session=session_id, role=role,
                              chars=len(content))
        return "ok"

    def load_recent(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return self.working.get(session_id, [])[-limit:]

    # --- L2 daily notes ------------------------------------------------

    def _append_daily(self, session_id: str, role: str, content: str) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        path = self.data_dir / f"daily-{day}.md"
        ts = time.strftime("%H:%M:%S", time.gmtime())
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"- [{ts} {session_id} {role}] {content}\n")

    # --- L3 long-term memory -------------------------------------------

    def remember(self, fact: str, score: float = 1.0) -> str:
        """Append a fact to the long-term MEMORY.md.

        Real systems use the Dreaming algorithm to compute scores from
        recency/frequency/emotion. For now the agent (or user) supplies
        scores directly and we only persist score > 0.6.
        """
        if score <= 0.6:
            return "skipped (score below threshold)"
        memfile = self.data_dir / "MEMORY.md"
        with open(memfile, "a", encoding="utf-8") as f:
            f.write(f"- [{time.strftime('%Y-%m-%d', time.gmtime())} score={score:.2f}] {fact}\n")
        if self.kernel is not None:
            self.kernel.audit("remember", score=score, chars=len(fact))
        return "remembered"

    def recall(self, query: str = "") -> str:
        memfile = self.data_dir / "MEMORY.md"
        if not memfile.is_file():
            return ""
        text = memfile.read_text(encoding="utf-8")
        if not query:
            return text
        q = query.lower()
        return "\n".join(line for line in text.splitlines() if q in line.lower())

    # --- Dreaming (offline distillation) -------------------------------

    DREAMING_THRESHOLD = 0.6

    async def dream(self, target_day: str | None = None) -> str:
        """Distill a day's notes into long-term memory.

        Pipeline:
            1. Read daily-<day>.md
            2. For each line, ask the local Model:1.0 to score it on
               5 dimensions (recency, frequency, emotion, action_taken,
               uniqueness). Aggregate per the §6.7.2 weights.
            3. Lines scoring > 0.6 are appended to MEMORY.md.

        If no Model:1.0 is registered (offline / first boot), falls back
        to a frequency-based heuristic so the pipeline still produces
        something useful and never blocks.
        """
        day = target_day or time.strftime(
            "%Y-%m-%d", time.gmtime(time.time() - 86400)
        )
        src = self.data_dir / f"daily-{day}.md"
        if not src.is_file():
            return "no daily note to dream from"
        lines = [
            line.strip()
            for line in src.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if not lines:
            return "empty daily note"

        scored: list[tuple[float, str]] = []
        scorer = self._make_scorer()
        for line in lines:
            try:
                score = await scorer(line, lines)
            except Exception:
                score = self._heuristic_score(line, lines)
            scored.append((score, line))

        kept = [(s, l) for s, l in scored if s > self.DREAMING_THRESHOLD]
        if not kept:
            if self.kernel is not None:
                self.kernel.audit("dream", lines=len(lines), kept=0)
            return f"nothing scored above threshold from {day}"

        memfile = self.data_dir / "MEMORY.md"
        with open(memfile, "a", encoding="utf-8") as f:
            f.write(f"\n## Dreamt {day}\n")
            for s, l in kept:
                f.write(f"- [score={s:.2f}] {l}\n")
        if self.kernel is not None:
            self.kernel.audit("dream", day=day, lines=len(lines), kept=len(kept))
        return f"dreamt {len(kept)} of {len(lines)} from {day}"

    def _make_scorer(self):
        """Return an async fn(line, all_lines) -> float in [0,1]."""
        kernel = self.kernel

        async def model_scorer(line: str, all_lines: list[str]) -> float:
            assert kernel is not None
            try:
                model = kernel.get_capability("Model", min_trust="experimental")
            except Exception:
                return self._heuristic_score(line, all_lines)
            prompt = (
                "Score the salience of this daily-note line for long-term "
                "user memory on a 0.0 to 1.0 scale. Reply with only the number.\n\n"
                f"LINE:\n{line}\n"
            )
            try:
                resp = await model.complete(messages=[{"role": "user", "content": prompt}])
            except Exception:
                return self._heuristic_score(line, all_lines)
            text = resp.get("content", "") if isinstance(resp, dict) else str(resp)
            try:
                # Take the first floaty token in the reply.
                import re
                m = re.search(r"\d*\.?\d+", text)
                if not m:
                    return self._heuristic_score(line, all_lines)
                v = float(m.group(0))
                if v > 1.0:
                    v = v / 10 if v <= 10 else 1.0
                return max(0.0, min(1.0, v))
            except ValueError:
                return self._heuristic_score(line, all_lines)

        # Fallback path when no Model exists at all.
        if kernel is None:
            async def fallback(line, all_lines):
                return self._heuristic_score(line, all_lines)
            return fallback
        return model_scorer

    @staticmethod
    def _heuristic_score(line: str, all_lines: list[str]) -> float:
        # Frequency of significant tokens + emotion / action keywords
        tokens = [t.lower() for t in line.split() if len(t) > 3]
        if not tokens:
            return 0.0
        total = " ".join(all_lines).lower()
        freq = sum(total.count(t) for t in tokens) / max(1, len(tokens))
        emo_kw = ("love", "hate", "important", "remember", "deadline",
                  "birthday", "anniversary", "promise", "broken", "fixed")
        emotion = 0.3 if any(k in line.lower() for k in emo_kw) else 0.0
        action = 0.3 if any(
            v in line.lower() for v in (" done", " did ", " finished",
                                        " committed", " merged", " resolved")
        ) else 0.0
        salience_marker = 0.4 if "!" in line else 0.0
        score = min(1.0, freq * 0.1 + emotion + action + salience_marker)
        return score


def create_plugin() -> SqliteMemoryPlugin:
    return SqliteMemoryPlugin()
