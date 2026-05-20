"""Aether-as-MCP-server tests.

The full server is hard to unit-test (stdio protocol). We test the
adapter (AetherMCPServer) against a kernel built with a stub Model
and the bundled in-process plugins.
"""
from __future__ import annotations

import json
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
from aether.mcp_server import AetherMCPServer, TOOLS


REPO = Path(__file__).resolve().parents[1]
PLUGINS = REPO / "plugins"
SKILLS = REPO / "examples" / "skills"


class _StubModel:
    async def complete(self, messages, tools=None, model=None):
        last = next((m for m in reversed(messages) if m["role"] == "user"), None)
        return {"content": f"echo: {last['content'] if last else ''}", "tool_calls": []}


class _StubKernel:
    """Hand-rolled minimal Kernel container for the MCP adapter tests."""

    def __init__(self, substrate, bus, plugin_substrate, session_runtime) -> None:
        self.substrate = substrate
        self.bus = bus
        self.plugin_substrate = plugin_substrate
        self.session_runtime = session_runtime


@pytest.fixture
def kernel(substrate: Substrate, tmp_path: Path):
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    shutil.copytree(PLUGINS / "sqlite-memory", plugins_root / "sqlite-memory")
    shutil.copytree(PLUGINS / "skill-loader", plugins_root / "skill-loader")
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    shutil.copytree(SKILLS / "concise-replies", skills_dir / "concise-replies")
    shutil.copytree(SKILLS / "code-review", skills_dir / "code-review")

    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={
            "memory.data_dir": str(tmp_path / "mem"),
            "skill.dirs": [str(skills_dir)],
        },
    )
    return bus, api, plugins_root, tmp_path


async def test_tools_list_is_well_formed() -> None:
    """All 7 tools have inputSchema + description."""
    names = {t["name"] for t in TOOLS}
    assert {
        "chat", "list_capabilities", "list_plugins",
        "list_skills", "run_skill", "recall", "audit_tail",
    } <= names
    for t in TOOLS:
        assert "description" in t and t["description"]
        assert t["inputSchema"]["type"] == "object"


async def test_chat_through_mcp_adapter(
    substrate: Substrate, kernel, tmp_path: Path
) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    bus.register("Model", "1.0.0", _StubModel(), trust_level="experimental")

    sr = SessionRuntime(substrate)
    sr.set_agent_loop(
        AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    )
    k = _StubKernel(substrate, bus, ps, sr)
    server = AetherMCPServer(k)

    result = await server.chat(message="hello", session_id="mcp-test")
    assert result["content"][0]["text"] == "echo: hello"
    assert not result["isError"]


async def test_list_capabilities_via_adapter(
    substrate: Substrate, kernel
) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    server = AetherMCPServer(_StubKernel(substrate, bus, ps, None))
    res = await server.list_capabilities()
    caps = json.loads(res["content"][0]["text"])
    assert "Memory" in caps
    assert "Skill" in caps


async def test_list_skills_via_adapter(substrate: Substrate, kernel) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    server = AetherMCPServer(_StubKernel(substrate, bus, ps, None))
    res = await server.list_skills()
    skills = json.loads(res["content"][0]["text"])
    names = {s["name"] for s in skills}
    assert {"concise-replies", "code-review"} <= names


async def test_run_skill_returns_body(substrate: Substrate, kernel) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    server = AetherMCPServer(_StubKernel(substrate, bus, ps, None))
    res = await server.run_skill(name="concise-replies")
    assert not res["isError"]
    assert "two sentences" in res["content"][0]["text"].lower()


async def test_run_unknown_skill_errors(substrate: Substrate, kernel) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    server = AetherMCPServer(_StubKernel(substrate, bus, ps, None))
    res = await server.run_skill(name="does-not-exist")
    assert res["isError"]


async def test_recall_after_remember(substrate: Substrate, kernel) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    mem = bus.get("Memory", min_trust="experimental")
    mem.remember("user uses metric units", score=0.9)
    server = AetherMCPServer(_StubKernel(substrate, bus, ps, None))
    res = await server.recall(query="metric")
    assert "metric" in res["content"][0]["text"].lower()


async def test_audit_tail_via_adapter(substrate: Substrate, kernel) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    await substrate.audit("test", "an_action", {"x": 1})
    server = AetherMCPServer(_StubKernel(substrate, bus, ps, None))
    res = await server.audit_tail(n=5)
    rows = json.loads(res["content"][0]["text"])
    assert any(r["action"] == "an_action" for r in rows)


async def test_dispatch_unknown_tool(substrate: Substrate, kernel) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    server = AetherMCPServer(_StubKernel(substrate, bus, ps, None))
    res = await server.dispatch_tool("nope", {})
    assert res["isError"]


async def test_dispatch_bad_args(substrate: Substrate, kernel) -> None:
    bus, api, plugins_root, _ = kernel
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    server = AetherMCPServer(_StubKernel(substrate, bus, ps, None))
    res = await server.dispatch_tool("run_skill", {"wrong_arg": "x"})
    assert res["isError"]
