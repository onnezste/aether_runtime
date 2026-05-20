"""Orchestration plugin tests."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.plugin_substrate import PluginSubstrate
from aether.kernel.policy_guard import BudgetTracker
from aether.kernel.substrate import Substrate


REPO = Path(__file__).resolve().parents[1]
PLUGINS = REPO / "plugins"


@pytest.fixture
def plugins_root(tmp_path: Path) -> Path:
    root = tmp_path / "plugins"
    root.mkdir()
    shutil.copytree(PLUGINS / "orchestration", root / "orchestration")
    return root


async def _orch(substrate: Substrate, plugins_root: Path):
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    return bus.get("Orchestration", min_trust="experimental")


class _StubModel:
    """Configurable model: returns tool calls then a final answer."""

    def __init__(self, plan: list[dict]) -> None:
        self._plan = list(plan)

    async def __call__(self, messages, tools=None, model=None):
        if self._plan:
            return self._plan.pop(0)
        return {"content": "default-final"}


async def _dummy_dispatch(name: str, args: dict) -> str:
    return f"ran {name} with {sorted(args.items())}"


async def test_modes_lists_all_four(
    substrate: Substrate, plugins_root: Path
) -> None:
    orch = await _orch(substrate, plugins_root)
    assert set(orch.modes()) == {"sequential", "parallel", "hierarchical", "react"}


async def test_sequential_no_tool_calls(
    substrate: Substrate, plugins_root: Path
) -> None:
    orch = await _orch(substrate, plugins_root)
    model = _StubModel(plan=[{"content": "just words", "tool_calls": []}])
    out = await orch.run(
        messages=[{"role": "user", "content": "hi"}],
        model_call=model, dispatch_tool=_dummy_dispatch,
        mode="sequential",
    )
    assert out["content"] == "just words"
    assert out["hops"] == 1


async def test_sequential_with_one_tool(
    substrate: Substrate, plugins_root: Path
) -> None:
    orch = await _orch(substrate, plugins_root)
    model = _StubModel(plan=[
        {"content": "", "tool_calls": [{"name": "Memory.fetch", "arguments": {"q": "x"}}]},
        {"content": "answer"},
    ])
    out = await orch.run(
        messages=[{"role": "user", "content": "find x"}],
        model_call=model, dispatch_tool=_dummy_dispatch,
        mode="sequential",
    )
    assert out["content"] == "answer"
    assert out["hops"] == 2


async def test_parallel_dispatches_concurrently(
    substrate: Substrate, plugins_root: Path
) -> None:
    orch = await _orch(substrate, plugins_root)
    model = _StubModel(plan=[
        {"content": "", "tool_calls": [
            {"name": "A.do", "arguments": {}},
            {"name": "B.do", "arguments": {}},
            {"name": "C.do", "arguments": {}},
        ]},
        {"content": "combined"},
    ])
    calls: list[str] = []

    async def dispatch(name: str, args: dict) -> str:
        calls.append(name)
        return name + ":done"

    out = await orch.run(
        messages=[{"role": "user", "content": "x"}],
        model_call=model, dispatch_tool=dispatch,
        mode="parallel",
    )
    assert out["mode"] == "parallel"
    assert set(calls) == {"A.do", "B.do", "C.do"}
    assert out["content"] == "combined"


async def test_react_runs_until_no_tool_calls(
    substrate: Substrate, plugins_root: Path
) -> None:
    orch = await _orch(substrate, plugins_root)
    model = _StubModel(plan=[
        {"content": "thinking", "tool_calls": [{"name": "T.x", "arguments": {}}]},
        {"content": "more thinking", "tool_calls": [{"name": "T.y", "arguments": {}}]},
        {"content": "final"},
    ])
    out = await orch.run(
        messages=[{"role": "user", "content": "go"}],
        model_call=model, dispatch_tool=_dummy_dispatch,
        mode="react",
    )
    assert out["content"] == "final"
    assert out["hops"] == 3


async def test_react_caps_hops(
    substrate: Substrate, plugins_root: Path
) -> None:
    orch = await _orch(substrate, plugins_root)
    # Always returns a tool call → would loop forever without cap
    class _Loopy:
        async def __call__(self, messages, tools=None, model=None):
            return {"content": "stuck", "tool_calls": [{"name": "T.x", "arguments": {}}]}

    out = await orch.run(
        messages=[{"role": "user", "content": "go"}],
        model_call=_Loopy(), dispatch_tool=_dummy_dispatch,
        mode="react", max_hops=3,
    )
    assert out["hops"] == 3


async def test_hierarchical_breaks_into_subtasks(
    substrate: Substrate, plugins_root: Path
) -> None:
    orch = await _orch(substrate, plugins_root)
    model = _StubModel(plan=[
        {"content": "- subtask one\n- subtask two\n"},   # plan
        {"content": "did one"},                            # worker 1
        {"content": "did two"},                            # worker 2
        {"content": "combined answer"},                    # synth
    ])
    out = await orch.run(
        messages=[{"role": "user", "content": "complex"}],
        model_call=model, dispatch_tool=_dummy_dispatch,
        mode="hierarchical",
    )
    assert out["content"] == "combined answer"
    assert out["subtasks"] == ["subtask one", "subtask two"]
