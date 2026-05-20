"""Shared dataclasses passed between layers.

Kept import-light so any layer can include it without dragging deps.
"""
from __future__ import annotations

import enum
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


# ---------- Plugin lifecycle ----------

class PluginState(str, enum.Enum):
    DISCOVERED = "discovered"
    VERIFIED = "verified"
    LOADED = "loaded"
    STARTED = "started"
    RUNNING = "running"
    DEGRADED = "degraded"
    STOPPED = "stopped"
    UNLOADED = "unloaded"


# ---------- Trust ----------

class TrustLevel(str, enum.Enum):
    EXPERIMENTAL = "experimental"
    COMMUNITY_SIGNED = "community_signed"
    OFFICIAL_VERIFIED = "official_verified"


_TRUST_ORDER = {
    TrustLevel.EXPERIMENTAL: 0,
    TrustLevel.COMMUNITY_SIGNED: 1,
    TrustLevel.OFFICIAL_VERIFIED: 2,
}


def trust_at_least(actual: str, minimum: str) -> bool:
    return _TRUST_ORDER[TrustLevel(actual)] >= _TRUST_ORDER[TrustLevel(minimum)]


# ---------- Events ----------

@dataclass(slots=True)
class Event:
    """Anything that arrives in a session lane."""

    type: str
    session_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "session_id": self.session_id,
            "payload": self.payload,
            "ts": self.ts,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Event":
        return cls(
            id=d.get("id", str(uuid.uuid4())),
            type=d["type"],
            session_id=d["session_id"],
            payload=d.get("payload", {}),
            ts=d.get("ts", time.time()),
        )


# ---------- Agent loop ----------

@dataclass(slots=True)
class Message:
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str
    tool_call_id: str | None = None
    name: str | None = None


@dataclass(slots=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]
    id: str = field(default_factory=lambda: str(uuid.uuid4()))


# ---------- Policy ----------

class Verdict(str, enum.Enum):
    SAFE = "safe"
    REQUIRES_CONFIRMATION = "requires_confirmation"
    BLOCKED = "blocked"


@dataclass(slots=True)
class PolicyResult:
    verdict: Verdict
    reason: str = ""
