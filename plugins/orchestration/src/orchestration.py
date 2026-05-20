"""Pluggable inference orchestration.

The agent loop calls `Orchestration:1.0.run(...)` instead of dispatching
tool calls itself. Different modes implement the inference loop's
control flow:

    sequential    one model call → one set of tool calls → final answer
    parallel      dispatch all tool calls in one model turn in parallel
    hierarchical  planner model → sub-task workers (single planner+executor pair)
    react         classic ReAct: think → act → observe → think ... until done

Each `run()` returns the final assistant text.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable


# Type aliases for clarity
ModelCall = Callable[..., Awaitable[dict[str, Any]]]
ToolDispatcher = Callable[[str, dict[str, Any]], Awaitable[str]]


MAX_REACT_HOPS = 8


class OrchestrationPlugin:
    name = "orchestration"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        kernel.register_capability(
            "Orchestration",
            "1.0.0",
            self,
            provides=["run", "modes"],
            trust_level="experimental",
        )
        kernel.log("info", "orchestration.registered")

    def modes(self) -> list[str]:
        return ["sequential", "parallel", "hierarchical", "react"]

    async def run(
        self,
        *,
        messages: list[dict[str, Any]],
        model_call: ModelCall,
        dispatch_tool: ToolDispatcher,
        tools: list[dict[str, Any]] | None = None,
        mode: str = "react",
        model: str | None = None,
        max_hops: int = MAX_REACT_HOPS,
    ) -> dict[str, Any]:
        if mode == "sequential":
            return await self._sequential(messages, model_call, dispatch_tool, tools, model)
        if mode == "parallel":
            return await self._parallel(messages, model_call, dispatch_tool, tools, model)
        if mode == "hierarchical":
            return await self._hierarchical(messages, model_call, dispatch_tool, tools, model)
        return await self._react(messages, model_call, dispatch_tool, tools, model, max_hops)

    # ------------------------------------------------------------------
    # modes
    # ------------------------------------------------------------------

    async def _sequential(
        self, messages, model_call, dispatch_tool, tools, model
    ) -> dict[str, Any]:
        """One model call + serial tool dispatch + one final model call."""
        reply = await model_call(messages=messages, tools=tools, model=model)
        tool_calls = (reply.get("tool_calls") or []) if isinstance(reply, dict) else []
        if not tool_calls:
            return {"content": _content_of(reply), "hops": 1, "mode": "sequential"}
        msgs = list(messages)
        msgs.append({"role": "assistant", "content": _content_of(reply)})
        for tc in tool_calls:
            out = await dispatch_tool(tc["name"], tc.get("arguments", {}))
            msgs.append({"role": "tool", "name": tc["name"], "content": out})
        final = await model_call(messages=msgs, tools=tools, model=model)
        return {"content": _content_of(final), "hops": 2, "mode": "sequential"}

    async def _parallel(
        self, messages, model_call, dispatch_tool, tools, model
    ) -> dict[str, Any]:
        """Same as sequential but tool calls run concurrently."""
        reply = await model_call(messages=messages, tools=tools, model=model)
        tool_calls = (reply.get("tool_calls") or []) if isinstance(reply, dict) else []
        if not tool_calls:
            return {"content": _content_of(reply), "hops": 1, "mode": "parallel"}
        msgs = list(messages)
        msgs.append({"role": "assistant", "content": _content_of(reply)})

        async def _one(tc):
            return tc["name"], await dispatch_tool(tc["name"], tc.get("arguments", {}))

        results = await asyncio.gather(*(_one(tc) for tc in tool_calls))
        for name, out in results:
            msgs.append({"role": "tool", "name": name, "content": out})
        final = await model_call(messages=msgs, tools=tools, model=model)
        return {"content": _content_of(final), "hops": 2, "mode": "parallel"}

    async def _hierarchical(
        self, messages, model_call, dispatch_tool, tools, model
    ) -> dict[str, Any]:
        """Two-stage: planner asks for a list of sub-tasks; executor handles each."""
        plan_msgs = list(messages) + [{
            "role": "system",
            "content": (
                "Plan: list the sub-tasks needed to answer, one per line, "
                "starting with `- `. Do not answer yet."
            ),
        }]
        plan = await model_call(messages=plan_msgs, tools=tools, model=model)
        plan_text = _content_of(plan)
        subtasks = [
            line[2:].strip()
            for line in plan_text.splitlines()
            if line.startswith("- ")
        ]
        if not subtasks:
            return {"content": plan_text, "hops": 1, "mode": "hierarchical"}

        # Workers run sequentially (each builds on prior).
        worker_msgs = list(messages)
        for st in subtasks[:4]:  # cap at 4 sub-tasks
            worker_msgs = worker_msgs + [{"role": "user", "content": st}]
            reply = await model_call(messages=worker_msgs, tools=tools, model=model)
            worker_msgs.append({"role": "assistant", "content": _content_of(reply)})

        synth_msgs = list(messages) + [{
            "role": "system",
            "content": "Combine the sub-task answers above into one final reply.",
        }] + worker_msgs[len(messages):]
        synth = await model_call(messages=synth_msgs, tools=tools, model=model)
        return {
            "content": _content_of(synth),
            "hops": 1 + len(subtasks) + 1,
            "mode": "hierarchical",
            "subtasks": subtasks,
        }

    async def _react(
        self, messages, model_call, dispatch_tool, tools, model, max_hops
    ) -> dict[str, Any]:
        """Think → act → observe loop until no more tool calls."""
        msgs = list(messages)
        hops = 0
        last_text = ""
        for _ in range(max_hops):
            hops += 1
            reply = await model_call(messages=msgs, tools=tools, model=model)
            last_text = _content_of(reply)
            tool_calls = (reply.get("tool_calls") or []) if isinstance(reply, dict) else []
            if not tool_calls:
                return {"content": last_text, "hops": hops, "mode": "react"}
            msgs.append({"role": "assistant", "content": last_text})
            for tc in tool_calls:
                out = await dispatch_tool(tc["name"], tc.get("arguments", {}))
                msgs.append({"role": "tool", "name": tc["name"], "content": out})
        return {"content": last_text or "(max hops exceeded)", "hops": hops, "mode": "react"}


def _content_of(reply: Any) -> str:
    if isinstance(reply, str):
        return reply
    if isinstance(reply, dict):
        return reply.get("content", "") or ""
    return str(reply)


def create_plugin() -> OrchestrationPlugin:
    return OrchestrationPlugin()
