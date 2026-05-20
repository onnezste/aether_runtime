"""Heartbeat agent — autonomous "should I message the user?" loop.

Each tick:
  1. Load recent session history (so the model has context)
  2. Ask the registered Model:1.0 whether to act
  3. Parse a small JSON response {act, message, reasoning}
  4. If act=true and a MessageChannel is configured, send the message
  5. Audit everything

Config keys (read from KernelAPI.get_config):
    heartbeat.enabled              - if true, auto-schedule on register (default False)
    heartbeat.interval_seconds     - default 3600
    heartbeat.session_id           - default "heartbeat"
    heartbeat.channel_name         - default None (no auto-send)
    heartbeat.channel_chat_id      - target chat id (e.g. Telegram chat_id)
    heartbeat.system_prompt        - override the self-assessment prompt
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any


DEFAULT_PROMPT = """\
You are a proactive AI agent deciding whether NOW is a good time to reach out
to the user. Consider:

  * What the user was working on recently (from message history below)
  * Time of day / day of week
  * Whether there's something genuinely useful, time-sensitive, or
    promised that warrants interrupting the user
  * Default to NOT messaging unless there is a clear reason

Reply with JSON ONLY in this exact format - no prose before or after:

  {"act": true, "message": "<what to say>", "reasoning": "<one line why>"}
  or
  {"act": false, "reasoning": "<one line why not>"}
"""


CRON_JOB_NAME = "heartbeat:auto"


class HeartbeatAgent:
    name = "heartbeat-agent"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self.session_id: str = "heartbeat"
        self.channel_name: str | None = None
        self.channel_chat_id: Any = None
        self.system_prompt: str = DEFAULT_PROMPT
        self.interval_seconds: float = 3600.0
        self.enabled: bool = False

    # --- lifecycle ----------------------------------------------------

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        self.enabled = bool(kernel.get_config("heartbeat.enabled", False))
        self.interval_seconds = float(kernel.get_config("heartbeat.interval_seconds", 3600))
        self.session_id = str(kernel.get_config("heartbeat.session_id", "heartbeat"))
        self.channel_name = kernel.get_config("heartbeat.channel_name", None)
        self.channel_chat_id = kernel.get_config("heartbeat.channel_chat_id", None)
        self.system_prompt = str(
            kernel.get_config("heartbeat.system_prompt", DEFAULT_PROMPT)
        )

        kernel.register_capability(
            "Heartbeat",
            "1.0.0",
            self,
            provides=["start", "stop", "tick"],
            trust_level="experimental",
        )
        kernel.on("cron.tick", self._on_cron_tick)
        kernel.log(
            "info",
            "heartbeat.registered",
            enabled=self.enabled,
            interval=self.interval_seconds,
            session=self.session_id,
            channel=self.channel_name,
        )

        if self.enabled:
            # We can't call cron here yet because cron-trigger may not have
            # registered when we did (it's also IP and order is by topo sort
            # but not deterministic). Defer to first event-loop iteration.
            asyncio.get_event_loop().call_soon(
                lambda: asyncio.create_task(self._auto_start())
            )

    async def _auto_start(self) -> None:
        try:
            self.start()
        except Exception as e:
            if self.kernel is not None:
                self.kernel.log("warning", "heartbeat.auto_start_failed", error=str(e))

    # --- capability surface ------------------------------------------

    def start(
        self,
        interval_seconds: float | None = None,
        session_id: str | None = None,
        channel_name: str | None = None,
        channel_chat_id: Any | None = None,
    ) -> str:
        if self.kernel is None:
            return "not registered"
        # Optional per-call overrides
        if interval_seconds is not None:
            self.interval_seconds = float(interval_seconds)
        if session_id is not None:
            self.session_id = session_id
        if channel_name is not None:
            self.channel_name = channel_name
        if channel_chat_id is not None:
            self.channel_chat_id = channel_chat_id

        try:
            cron = self.kernel.get_capability("EventTrigger", min_trust="experimental")
        except Exception:
            return "EventTrigger:1.0 not registered (need cron-trigger plugin)"

        cron.schedule(
            CRON_JOB_NAME,
            interval_seconds=self.interval_seconds,
            payload={"heartbeat": True, "session": self.session_id},
        )
        self.kernel.audit(
            "heartbeat_started",
            interval=self.interval_seconds,
            session=self.session_id,
        )
        return "scheduled"

    def stop(self) -> str:
        if self.kernel is None:
            return "not registered"
        try:
            cron = self.kernel.get_capability("EventTrigger", min_trust="experimental")
        except Exception:
            return "EventTrigger not available"
        cron.cancel(CRON_JOB_NAME)
        self.kernel.audit("heartbeat_stopped")
        return "stopped"

    async def tick(
        self,
        session_id: str | None = None,
        channel_name: str | None = None,
        channel_chat_id: Any | None = None,
    ) -> dict[str, Any]:
        """Run one self-assessment cycle. Returns the decision dict."""
        sid = session_id or self.session_id
        ch_name = channel_name or self.channel_name
        ch_id = channel_chat_id if channel_chat_id is not None else self.channel_chat_id

        if self.kernel is None:
            return {"acted": False, "reason": "not registered"}

        try:
            model = self.kernel.get_capability("Model", min_trust="experimental")
        except Exception:
            return {"acted": False, "reason": "no Model:1.0"}

        # Build context: recent transcript + clock
        history = await self._recent_history(sid, limit=20)
        history_text = "\n".join(
            f"- [{m['role']}] {m['content'][:200]}" for m in history
        ) or "(no prior turns)"
        clock = time.strftime("%Y-%m-%d %H:%M %Z", time.localtime())

        prompt_messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": (
                f"Current local time: {clock}\n"
                f"Session id: {sid}\n"
                f"Recent history:\n{history_text}\n\n"
                "Decide whether to act now."
            )},
        ]

        try:
            reply = await model.complete(messages=prompt_messages)
        except Exception as e:
            self.kernel.audit("heartbeat_model_failed", error=str(e), result="error")
            return {"acted": False, "reason": f"model: {e}"}

        text = reply.get("content", "") if isinstance(reply, dict) else str(reply)
        decision = self._parse_decision(text)
        self.kernel.audit("heartbeat_tick", decision=decision, session=sid)

        if not decision.get("act"):
            return {"acted": False, "reason": decision.get("reasoning", "no act")}

        message = (decision.get("message") or "").strip()
        if not message:
            return {"acted": False, "reason": "empty message in decision"}

        # Send via channel if configured. Falls back to writing into
        # the session's message log so subsequent reactive flows can pick it up.
        sent_via = "session-log"
        if ch_name:
            sent_via = await self._send_via_channel(ch_name, ch_id, message)
        # Always persist to the session so future ticks see context.
        sub = self.kernel._shared.sub
        await sub.append_message(sid, "assistant", message)
        await sub.audit("heartbeat-agent", "heartbeat_acted",
                        {"session": sid, "via": sent_via, "chars": len(message)})
        return {"acted": True, "message": message, "via": sent_via,
                "reasoning": decision.get("reasoning", "")}

    # --- internals ----------------------------------------------------

    async def _on_cron_tick(self, name: str = "", payload: dict | None = None) -> None:
        if name != CRON_JOB_NAME:
            return
        await self.tick(session_id=(payload or {}).get("session"))

    async def _recent_history(self, session_id: str, limit: int = 20) -> list[dict]:
        sub = self.kernel._shared.sub
        return await sub.load_messages(session_id, limit=limit)

    @staticmethod
    def _parse_decision(text: str) -> dict[str, Any]:
        """Extract the JSON decision object from the model reply."""
        if not text:
            return {"act": False, "reasoning": "empty reply"}
        # Be forgiving: pull the first {...} block out
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            return {"act": False, "reasoning": "no JSON found"}
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            return {"act": False, "reasoning": "JSON parse failed"}
        if not isinstance(obj, dict):
            return {"act": False, "reasoning": "decision not a dict"}
        return obj

    async def _send_via_channel(
        self, channel_name: str, chat_id: Any, message: str
    ) -> str:
        """Best-effort delivery via a registered MessageChannel."""
        try:
            ch = self.kernel.get_capability("MessageChannel", min_trust="experimental")
        except Exception:
            return "no MessageChannel"
        # The channel might be an _MCPToolsAdapter (OOP) or a plain object.
        send_attrs = ("send", "send_message")
        for attr in send_attrs:
            fn = getattr(ch, attr, None)
            if fn is None:
                continue
            try:
                kwargs: dict[str, Any] = {"text": message}
                if chat_id is not None:
                    kwargs["chat_id"] = chat_id
                res = fn(**kwargs)
                if asyncio.iscoroutine(res):
                    await res
                return channel_name
            except TypeError:
                # Try positional
                try:
                    res = fn(chat_id, message) if chat_id is not None else fn(message)
                    if asyncio.iscoroutine(res):
                        await res
                    return channel_name
                except Exception:
                    continue
        return "channel-incompatible"


def create_plugin() -> HeartbeatAgent:
    return HeartbeatAgent()
