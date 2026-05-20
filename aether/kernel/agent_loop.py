"""L4 — Text agent loop (one inference iteration).

Stages (calculated separately to keep failure modes explicit):

    intake → context_assembly → inference
              ↳ (tool_call → policy_guard → execute → re-inference)*
              → streaming → persisting → audit
              → done

Crash-only: each stage either succeeds or logs the failure and lets the
session lane decide what to do next.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from aether.kernel.capability_bus import CapabilityBus, CapabilityNotFound
from aether.kernel.policy_guard import ActionContext, ActionValidator, scrub_credentials
from aether.kernel.substrate import Substrate
from aether.kernel.types import Event, Message, ToolCall, Verdict


MAX_TOOL_HOPS = 6  # safety: cap recursive tool calling


class AgentLoop:
    """One agent-loop instance shared across sessions.

    Stateless between calls. State lives in substrate / capability_bus.
    """

    def __init__(
        self,
        substrate: Substrate,
        bus: CapabilityBus,
        validator: ActionValidator | None = None,
        *,
        default_model: str = "Model",
        default_model_version: str = "*",
        min_trust: str = "experimental",
        system_prompt: str = "You are Aether, a helpful local-first AI assistant.",
        orchestration_mode: str = "react",
    ) -> None:
        self._sub = substrate
        self._bus = bus
        self._validator = validator or ActionValidator()
        self._default_model = default_model
        self._default_model_version = default_model_version
        self._min_trust = min_trust
        self._system_prompt = system_prompt
        self._orchestration_mode = orchestration_mode

    # ------------------------------------------------------------------ #
    # Public entry called by SessionRuntime
    # ------------------------------------------------------------------ #

    async def process(self, session_id: str, event: Event) -> None:
        """Process a single event through the full loop."""
        # === intake ===
        user_text = self._intake(event)
        if user_text is None:
            return
        await self._sub.append_message(session_id, "user", user_text)
        await self._sub.audit(
            "agent_loop", "intake", {"session": session_id, "len": len(user_text)}
        )

        # === context_assembly ===
        history = await self._sub.load_messages(session_id, limit=50)
        messages = self._build_messages(history)

        # === inference (+ optional tool calls) ===
        try:
            final_text = await self._inference_with_tools(session_id, messages)
        except CapabilityNotFound as e:
            await self._sub.audit(
                "agent_loop", "no_model", {"session": session_id, "error": str(e)},
                result="error",
            )
            raise
        except Exception as e:
            await self._sub.audit(
                "agent_loop", "inference_failed",
                {"session": session_id, "error": str(e)},
                result="error",
            )
            raise

        # === persisting ===
        cleaned = scrub_credentials(final_text)
        await self._sub.append_message(session_id, "assistant", cleaned)
        await self._sub.audit(
            "agent_loop", "respond", {"session": session_id, "len": len(cleaned)}
        )

        # === streaming (emit assistant message back so channels can pick up) ===
        try:
            channel = self._bus.get(
                "MessageChannel", version_spec="*", min_trust=self._min_trust
            )
            if hasattr(channel, "send"):
                # The chat_id (or equivalent routing key) comes from the
                # event payload that drove this turn — usually populated by
                # an OOP channel's incoming_message notification.
                chat_id = event.payload.get("chat_id")
                await self._call_maybe_async(
                    channel.send,
                    text=cleaned,
                    chat_id=chat_id,
                    session_id=session_id,
                    payload=event.payload,
                )
        except CapabilityNotFound:
            pass  # no channel - that's fine for CLI demos

    # ------------------------------------------------------------------ #
    # Stages
    # ------------------------------------------------------------------ #

    def _intake(self, event: Event) -> str | None:
        if event.type in ("msg", "user_message", "incoming_message"):
            text = event.payload.get("text") or event.payload.get("message") or ""
            return str(text).strip() or None
        # Unknown event type: silently drop
        return None

    def _build_messages(self, history: list[dict[str, Any]]) -> list[dict[str, str]]:
        system_parts: list[str] = [self._system_prompt]
        # If a Skill:1.0 provider is registered, append all skill bodies to
        # the system prompt. (MVP — match-based selection is on the
        # Skill capability itself if callers want narrower scoping.)
        try:
            skill_impl = self._bus.get("Skill", min_trust=self._min_trust)
            block = skill_impl.compose_prompt(always=True) if hasattr(skill_impl, "compose_prompt") else ""
            if block:
                system_parts.append(block)
        except CapabilityNotFound:
            pass

        msgs: list[dict[str, str]] = [
            {"role": "system", "content": "\n\n".join(system_parts)}
        ]
        for row in history:
            msgs.append({"role": row["role"], "content": row["content"]})
        return msgs

    async def _inference_with_tools(
        self, session_id: str, messages: list[dict[str, str]]
    ) -> str:
        """Delegate to Orchestration if present, otherwise inline ReAct."""
        tools_offered = self._discover_tools()
        model_impl = self._bus.get(
            self._default_model,
            version_spec=self._default_model_version,
            min_trust=self._min_trust,
        )

        # Router (optional) picks the model identifier to pass to Model.complete.
        chosen_model_name: str | None = None
        try:
            router = self._bus.get("Router", min_trust=self._min_trust)
            decision = router.route(messages=messages, hints={"session_id": session_id})
            chosen_model_name = decision.get("model")
        except CapabilityNotFound:
            pass

        async def model_call(messages, tools=None, model=None):
            return await model_impl.complete(
                messages=messages,
                tools=tools or tools_offered,
                model=model or chosen_model_name,
            )

        async def dispatch(name: str, args: dict[str, Any]) -> str:
            tc = ToolCall(name=name, arguments=args)
            return await self._dispatch_tool(session_id, tc)

        # If Orchestration:1.0 is registered, delegate the inference loop to it.
        try:
            orch = self._bus.get("Orchestration", min_trust=self._min_trust)
            out = await orch.run(
                messages=messages,
                model_call=model_call,
                dispatch_tool=dispatch,
                tools=tools_offered,
                mode=self._orchestration_mode,
                max_hops=MAX_TOOL_HOPS,
            )
            return out.get("content", "") if isinstance(out, dict) else str(out)
        except CapabilityNotFound:
            pass

        # Inline ReAct (used when no Orchestration plugin is registered).
        for hop in range(MAX_TOOL_HOPS):
            reply = await model_call(messages=messages, tools=tools_offered)
            if isinstance(reply, str):
                return reply
            if not isinstance(reply, dict):
                return str(reply)
            tool_calls_raw = reply.get("tool_calls") or []
            if not tool_calls_raw:
                return reply.get("content", "")
            messages.append({"role": "assistant", "content": reply.get("content", "")})
            for tc in tool_calls_raw:
                tc_obj = ToolCall(
                    name=tc["name"],
                    arguments=tc.get("arguments", {}),
                    id=tc.get("id", ""),
                )
                tool_result = await self._dispatch_tool(session_id, tc_obj)
                messages.append({
                    "role": "tool",
                    "name": tc_obj.name,
                    "content": tool_result,
                })
        return "(max tool hops exceeded)"

    def _discover_tools(self) -> list[dict[str, Any]]:
        """Translate registered capabilities into the OpenAI-style tools list."""
        tools = []
        for cap_name in self._bus.list_capabilities():
            if cap_name in {"Model", "MessageChannel"}:
                continue
            try:
                provider = self._bus.get_provider(cap_name, min_trust=self._min_trust)
            except CapabilityNotFound:
                continue
            for op in provider.provides:
                tools.append({
                    "type": "function",
                    "function": {
                        "name": f"{cap_name}.{op}",
                        "description": f"Operation {op} on capability {cap_name}",
                        "parameters": {"type": "object", "additionalProperties": True},
                    },
                })
        return tools

    async def _dispatch_tool(self, session_id: str, call: ToolCall) -> str:
        """Run a tool call through policy guard, capability bus, and audit."""
        verdict = self._validator.check(
            {"type": "tool_call", "name": call.name, "arguments": call.arguments},
            ActionContext(),
        )
        if verdict.verdict == Verdict.BLOCKED:
            await self._sub.audit(
                "agent_loop", "tool_blocked",
                {"name": call.name, "reason": verdict.reason},
                result="blocked",
            )
            return f"BLOCKED: {verdict.reason}"
        if verdict.verdict == Verdict.REQUIRES_CONFIRMATION:
            await self._sub.audit(
                "agent_loop", "tool_needs_confirmation",
                {"name": call.name, "reason": verdict.reason},
                result="pending",
            )
            return f"PENDING USER CONFIRMATION: {verdict.reason}"

        # Capability.op format: "Memory.store"
        if "." not in call.name:
            return f"ERROR: bad tool name {call.name!r}"
        cap_name, op = call.name.split(".", 1)
        try:
            impl = self._bus.get(cap_name, min_trust=self._min_trust)
        except CapabilityNotFound:
            return f"ERROR: capability {cap_name!r} not registered"
        fn = getattr(impl, op, None)
        if fn is None:
            return f"ERROR: {cap_name!r} does not expose op {op!r}"

        try:
            result = await self._call_maybe_async(fn, **call.arguments)
        except Exception as e:
            await self._sub.audit(
                "agent_loop", "tool_exception",
                {"name": call.name, "error": str(e)},
                result="error",
            )
            return f"ERROR: {type(e).__name__}: {e}"

        await self._sub.audit(
            "agent_loop", "tool_call",
            {"name": call.name, "args": call.arguments},
        )
        return _stringify(result)

    @staticmethod
    async def _call_maybe_async(fn, **kwargs):
        result = fn(**kwargs)
        if asyncio.iscoroutine(result):
            return await result
        return result


def _stringify(x: Any) -> str:
    if isinstance(x, str):
        return x
    try:
        return json.dumps(x, ensure_ascii=False, default=str)
    except TypeError:
        return str(x)
