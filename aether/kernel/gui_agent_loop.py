"""L4 — GUI agent loop (perceive → plan → validate → execute → settle).

Implements the §8.5.2 strategy: a11y tree first (free, structured), then
local VL model, finally cloud VL model. The loop is bounded by step count
and respects Policy Guard's GUI-specific rules.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from aether.kernel.capability_bus import CapabilityBus, CapabilityNotFound
from aether.kernel.policy_guard import ActionContext, ActionValidator
from aether.kernel.substrate import Substrate
from aether.kernel.types import Verdict


MAX_STEPS = 50
SETTLE_MS_MIN = 300
SETTLE_MS_MAX = 800


@dataclass(slots=True)
class GUIRunResult:
    task: str
    steps: int
    done: bool
    notes: list[str] = field(default_factory=list)
    cost_estimate_usd: float = 0.0


class GUIAgentLoop:
    def __init__(
        self,
        substrate: Substrate,
        bus: CapabilityBus,
        validator: ActionValidator | None = None,
        *,
        min_trust: str = "experimental",
    ) -> None:
        self._sub = substrate
        self._bus = bus
        self._validator = validator or ActionValidator()
        self._min_trust = min_trust

    async def run(
        self,
        task: str,
        *,
        allowed_apps: tuple[str, ...] = (),
        shadow: bool = True,
    ) -> GUIRunResult:
        """Run the perceive-act loop until the task is done or step cap is hit."""
        await self._sub.audit("gui_agent_loop", "start", {"task": task})
        result = GUIRunResult(task=task, steps=0, done=False)
        screen = self._safe_get("ScreenCapture", op="capture")
        a11y = self._safe_get("A11yTree", op="snapshot")
        injector = self._safe_get("InputInject", op="click")
        planner = self._safe_get("Planner", op="plan")

        for step in range(MAX_STEPS):
            result.steps = step + 1
            img = await self._maybe_call(screen, "capture") if screen else None
            tree = await self._maybe_call(a11y, "snapshot") if a11y else None
            ctx = ActionContext(
                allowed_apps=allowed_apps,
                first_time=shadow and step == 0,
            )
            plan = await self._plan(planner, task, img, tree)
            if not plan:
                result.notes.append("planner returned no action; stopping")
                break

            action = plan.get("action", {})
            verdict = self._validator.check(action, ctx)
            if verdict.verdict == Verdict.BLOCKED:
                await self._sub.audit(
                    "gui_agent_loop", "action_blocked",
                    {"step": step, "reason": verdict.reason}, result="blocked",
                )
                result.notes.append(f"BLOCKED step {step}: {verdict.reason}")
                break
            if verdict.verdict == Verdict.REQUIRES_CONFIRMATION:
                await self._sub.audit(
                    "gui_agent_loop", "needs_confirmation",
                    {"step": step, "reason": verdict.reason}, result="pending",
                )
                result.notes.append(f"PENDING step {step}: {verdict.reason}")
                if shadow:
                    # In shadow mode, do not execute. Stop after first plan.
                    break

            if action.get("type") == "done":
                result.done = True
                break

            if injector and action.get("type") in {"click", "input", "key"}:
                await self._maybe_call(injector, action["type"], **action.get("args", {}))

            # Settle wait so the UI can repaint.
            await asyncio.sleep(SETTLE_MS_MIN / 1000)

        await self._sub.audit(
            "gui_agent_loop", "finish",
            {"task": task, "steps": result.steps, "done": result.done},
        )
        return result

    # -- helpers -----------------------------------------------------------

    def _safe_get(self, name: str, *, op: str = "") -> object | None:
        try:
            impl = self._bus.get(name, min_trust=self._min_trust)
        except CapabilityNotFound:
            return None
        if op and not hasattr(impl, op):
            return None
        return impl

    async def _plan(
        self,
        planner: object | None,
        task: str,
        screen_img: bytes | None,
        a11y_tree: dict | None,
    ) -> dict[str, Any]:
        """Try a11y-tree native planning; fall back to model-based planning."""
        if a11y_tree and isinstance(a11y_tree, dict):
            target = self._find_in_tree(a11y_tree, task)
            if target:
                return {
                    "action": {
                        "type": "click",
                        "args": {
                            "x": target.get("x", 0),
                            "y": target.get("y", 0),
                        },
                    },
                    "explanation": f"matched a11y element {target.get('role')}",
                }
        if planner and hasattr(planner, "plan"):
            return await self._maybe_call(
                planner, "plan", task=task,
                screen=screen_img is not None,
                a11y=a11y_tree is not None,
            ) or {}
        return {"action": {"type": "done"}, "explanation": "no planner"}

    @staticmethod
    def _find_in_tree(tree: dict, query: str) -> dict | None:
        """Naive depth-first search for an a11y node whose label/title contains the query."""
        q = query.lower()
        stack = [tree]
        while stack:
            node = stack.pop()
            for key in ("title", "label", "name", "value"):
                v = node.get(key)
                if isinstance(v, str) and q in v.lower():
                    return node
            for child in node.get("children", []) or []:
                if isinstance(child, dict):
                    stack.append(child)
        return None

    @staticmethod
    async def _maybe_call(impl: object | None, op: str, **kwargs: Any) -> Any:
        if impl is None:
            return None
        fn = getattr(impl, op, None)
        if fn is None:
            return None
        out = fn(**kwargs)
        if asyncio.iscoroutine(out):
            return await out
        return out
