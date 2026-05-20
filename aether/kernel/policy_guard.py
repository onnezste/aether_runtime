"""Cross-cutting policy guard.

Enforces hardcoded safety rules that plugins cannot bypass:

    1. New plugin install requires explicit user confirmation (caller side).
    2. Trust-level changes require operator CLI confirmation (caller side).
    3. Agents cannot modify routing-rules.yaml hardcoded sections.
    4. Agents cannot modify their own core code or config files.
    5. All outbound network requests go through audit_log (transparency).
    6. Credentials (API keys, tokens) never written to transcript.
    7. One-shot high-risk actions (delete, transfer, send) require
       second confirmation even with auto-approve.
    8. With focus on a password field, input-injection is forced off.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from aether.kernel.substrate import Substrate
from aether.kernel.types import PolicyResult, Verdict


# Heuristic keyword list (lowercase). Conservative on purpose.
DANGEROUS_KEYWORDS: tuple[str, ...] = (
    "purchase", "payment", "transfer", "delete", "uninstall",
    "format", "destroy", "remove", "drop ", "wipe", "kill",
)

# Page-type hints from upstream (set by browser-control / GUI loop).
SENSITIVE_PAGE_TYPES: frozenset[str] = frozenset({
    "banking", "payment", "email_settings", "password_reset",
})

# Credential regex patterns we never want in transcripts.
_CRED_PATTERNS = [
    re.compile(r"\b(sk|pk)-[A-Za-z0-9]{20,}\b"),                    # API keys
    re.compile(r"\b\d{16}\b"),                                       # bare CC number
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),                            # SSN
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}", re.IGNORECASE),     # bearer tokens
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),                           # Google API key
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),                    # Slack
]


@dataclass(slots=True)
class ActionContext:
    """Caller-provided context about the action."""

    app: str | None = None
    page_type: str | None = None
    focus_field_is_password: bool = False
    allowed_apps: tuple[str, ...] = field(default_factory=tuple)
    first_time: bool = False  # shadow-mode trigger for new GUI tasks


class ActionValidator:
    """The synchronous policy decision function.

    Returns a PolicyResult. Callers are responsible for asking the user
    when verdict == REQUIRES_CONFIRMATION; this object never blocks.
    """

    def check(self, action: dict[str, Any], context: ActionContext) -> PolicyResult:
        # 1. GUI: input on password field → BLOCKED
        if action.get("type") == "input" and context.focus_field_is_password:
            return PolicyResult(
                Verdict.BLOCKED,
                "password field focus: input-injection forbidden",
            )

        # 2. Dangerous keyword sniff
        flat = json.dumps(action, ensure_ascii=False).lower()
        for kw in DANGEROUS_KEYWORDS:
            if kw in flat:
                return PolicyResult(
                    Verdict.REQUIRES_CONFIRMATION,
                    f"dangerous keyword: {kw!r}",
                )

        # 3. Sensitive page type
        if context.page_type in SENSITIVE_PAGE_TYPES:
            return PolicyResult(
                Verdict.REQUIRES_CONFIRMATION,
                f"sensitive page type: {context.page_type}",
            )

        # 4. Per-app whitelist when whitelist is non-empty
        if (
            context.allowed_apps
            and context.app is not None
            and context.app not in context.allowed_apps
        ):
            return PolicyResult(
                Verdict.BLOCKED,
                f"app {context.app!r} not in allowed_apps",
            )

        # 5. Shadow mode for first-time tasks
        if context.first_time:
            return PolicyResult(
                Verdict.REQUIRES_CONFIRMATION,
                "first execution in shadow mode",
            )

        return PolicyResult(Verdict.SAFE)


class BudgetTracker:
    """Daily budget gate.

    Exposes both an async API (`acquire`) and a sync API (`acquire_sync`).
    The sync path uses a short-lived sqlite3 connection so it can be
    called from inside a running asyncio loop without re-entrancy issues.
    """

    DEFAULTS: dict[str, float] = {
        "usd_cloud_model": 5.0,        # $5/day cloud model spend
        "tokens_session": 1_000_000,   # 1M tokens per session
        "screen_captures": 5000,        # max screenshots/day
        "network_requests": 100_000,    # max outbound requests/day
    }

    def __init__(self, substrate: Substrate, caps: dict[str, float] | None = None) -> None:
        self._sub = substrate
        self._caps = {**self.DEFAULTS, **(caps or {})}

    def cap(self, kind: str) -> float:
        return self._caps.get(kind, float("inf"))

    async def acquire(self, kind: str, amount: float) -> bool:
        cap = self.cap(kind)
        if cap == float("inf"):
            return True
        return await self._sub.acquire_budget(kind, amount, cap)

    def acquire_sync(self, kind: str, amount: float) -> bool:
        """Synchronous variant, callable from within a running loop."""
        import sqlite3
        import time

        cap = self.cap(kind)
        if cap == float("inf"):
            return True
        day = time.strftime("%Y-%m-%d", time.gmtime())
        with sqlite3.connect(self._sub.db_path, isolation_level=None, timeout=5.0) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT consumed FROM budget_usage WHERE kind = ? AND day = ?",
                    (kind, day),
                ).fetchone()
                consumed = row[0] if row else 0.0
                if consumed + amount > cap:
                    conn.execute("ROLLBACK")
                    return False
                conn.execute(
                    "INSERT INTO budget_usage (kind, day, consumed) VALUES (?, ?, ?) "
                    "ON CONFLICT(kind, day) DO UPDATE SET consumed = consumed + ?",
                    (kind, day, amount, amount),
                )
                conn.execute("COMMIT")
                return True
            except Exception:
                conn.execute("ROLLBACK")
                raise


def scrub_credentials(text: str) -> str:
    """Replace any credential-looking substring with [REDACTED]."""
    for pat in _CRED_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text
