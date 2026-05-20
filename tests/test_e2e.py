"""End-to-end smoke test: full 6-layer kernel boot + cron-triggered event.

Uses stub Model to avoid requiring a running Ollama. Exercises:
    - L0 substrate startup
    - L1 plugin discovery + loading (only in-process IP plugins for speed)
    - L2 capability bus resolves Memory + Model + EventTrigger
    - L3 session runtime processes a submitted event
    - L4 agent loop intake/inference/persist/audit
"""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from aether.kernel.agent_loop import AgentLoop
from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.plugin_substrate import PluginSubstrate
from aether.kernel.policy_guard import ActionValidator, BudgetTracker
from aether.kernel.session_runtime import SessionRuntime
from aether.kernel.substrate import Substrate


REPO = Path(__file__).resolve().parents[1]
PLUGINS = REPO / "plugins"


class StubModel:
    name = "stub-model"
    version = "1.0.0"

    async def complete(self, messages, tools=None, model=None):
        last = next((m for m in reversed(messages) if m["role"] == "user"), None)
        return {"content": f"echo: {last['content'] if last else ''}", "tool_calls": []}


@pytest.fixture
def plugins_root(tmp_path: Path) -> Path:
    root = tmp_path / "plugins"
    root.mkdir()
    # Lightweight IP plugins only: cron + memory. Skip ollama (it'd register
    # an unreachable Model) and the OOP plugins (require subprocess spawning).
    shutil.copytree(PLUGINS / "sqlite-memory", root / "sqlite-memory")
    shutil.copytree(PLUGINS / "cron-trigger", root / "cron-trigger")
    return root


async def test_full_kernel_e2e(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = CapabilityBus()
    budget = BudgetTracker(substrate)
    api = KernelAPI(
        substrate, bus, budget,
        config={"memory.data_dir": str(tmp_path / "mem")},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)

    # Hand-register a stub Model so the agent loop has something to call.
    bus.register("Model", "1.0.0", StubModel(), trust_level="experimental")

    sr = SessionRuntime(substrate)
    agent = AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    sr.set_agent_loop(agent)

    # All caps are discoverable
    caps = bus.list_capabilities()
    assert {"Model", "Memory", "EventTrigger"} <= set(caps)

    # Submit a message; agent processes it; response is persisted
    await sr.submit("s1", "msg", {"text": "hello"})
    await sr.wait_idle(timeout=5)
    msgs = await substrate.load_messages("s1")
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"] == "echo: hello"

    # Audit log captured the full path with correct plugin attribution.
    audit = await substrate.audit_tail()
    by_plugin = {r["plugin"] for r in audit}
    assert "agent_loop" in by_plugin
    actions = {r["action"] for r in audit}
    assert "intake" in actions
    assert "respond" in actions


async def test_cron_trigger_emits_into_session(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"memory.data_dir": str(tmp_path / "mem")},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    bus.register("Model", "1.0.0", StubModel(), trust_level="experimental")

    sr = SessionRuntime(substrate)
    sr.set_agent_loop(AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental"))

    received: list[dict] = []
    async def on_tick(**payload):
        received.append(payload)
        # Forward to a session
        await sr.submit("cron-session", "msg", {"text": "tick"})

    api.on("cron.tick", on_tick)

    cron = bus.get("EventTrigger", min_trust="experimental")
    cron.schedule("e2e", interval_seconds=0.05)
    await asyncio.sleep(0.12)
    cron.cancel("e2e")
    await sr.wait_idle(timeout=2)

    assert len(received) >= 1
    msgs = await substrate.load_messages("cron-session")
    assert msgs  # at least one turn was processed
