"""Reactive Telegram-style loop:

    1. OOP plugin emits notifications/incoming_message
    2. Plugin substrate forwards to kernel.emit("incoming_message", ...)
    3. Kernel bridge submits to session_runtime
    4. Agent loop processes, replies via Model
    5. Streaming step asks MessageChannel.send to deliver back to chat_id
    6. Adapter routes that to the OOP plugin's send_message tool

This uses a stub MCPClient (no real subprocess) so we can drive the
incoming notification path deterministically.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from aether.kernel.agent_loop import AgentLoop
from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.manifest import Manifest
from aether.kernel.mcp_client import MCPClient, MCPTool
from aether.kernel.plugin_substrate import (
    PluginSubstrate,
    _MCPChannelAdapter,
    _MCPToolsAdapter,
)
from aether.kernel.policy_guard import ActionValidator, BudgetTracker
from aether.kernel.session_runtime import SessionRuntime
from aether.kernel.substrate import Substrate


# ---------------------------------------------------------------------- #
# Stub MCP client (no subprocess)
# ---------------------------------------------------------------------- #


class _StubMCPClient:
    """Mimics MCPClient enough for the adapters + plugin substrate."""

    def __init__(self, plugin_name: str, tool_names: list[str]) -> None:
        self.plugin_name = plugin_name
        self.tools: dict[str, MCPTool] = {
            n: MCPTool(name=n, description="", input_schema={}) for n in tool_names
        }
        self._handlers: dict[str, list] = {}
        self.calls: list[tuple[str, dict]] = []

    def on_notification(self, method, handler):
        self._handlers.setdefault(method, []).append(handler)

    async def call_tool(self, name: str, args: dict) -> str:
        self.calls.append((name, args))
        return f"sent {name}({args!r})"

    async def emit_incoming(self, **payload):
        """Simulate the OOP plugin emitting notifications/incoming_message."""
        for h in self._handlers.get("notifications/incoming_message", []):
            await h(**payload)


# ---------------------------------------------------------------------- #
# Tests of the adapters in isolation
# ---------------------------------------------------------------------- #


async def test_channel_adapter_picks_send_message(substrate: Substrate) -> None:
    client = _StubMCPClient("telegram", ["send_message", "send_photo"])
    adapter = _MCPChannelAdapter(client, "telegram")  # type: ignore[arg-type]
    out = await adapter.send(text="hi", chat_id=42)
    assert "send_message" in out
    assert client.calls == [("send_message", {"text": "hi", "chat_id": 42})]


async def test_channel_adapter_falls_back_to_send_tool(substrate: Substrate) -> None:
    client = _StubMCPClient("irc", ["send"])  # no send_message
    adapter = _MCPChannelAdapter(client, "irc")  # type: ignore[arg-type]
    out = await adapter.send(text="hi", chat_id="#aether")
    assert client.calls == [("send", {"text": "hi", "chat_id": "#aether"})]


async def test_channel_adapter_no_send_tool_returns_message(substrate: Substrate) -> None:
    client = _StubMCPClient("weird", ["unrelated_tool"])
    adapter = _MCPChannelAdapter(client, "weird")  # type: ignore[arg-type]
    out = await adapter.send(text="hi", chat_id=42)
    assert "no send tool" in out


async def test_channel_adapter_strips_internal_kwargs(substrate: Substrate) -> None:
    """session_id / payload are kernel context — must NOT go to the wire."""
    client = _StubMCPClient("telegram", ["send_message"])
    adapter = _MCPChannelAdapter(client, "telegram")  # type: ignore[arg-type]
    await adapter.send(text="hi", chat_id=42, session_id="s1", payload={"x": 1})
    name, args = client.calls[0]
    assert "session_id" not in args
    assert "payload" not in args
    assert args == {"text": "hi", "chat_id": 42}


# ---------------------------------------------------------------------- #
# Tests of the substrate registration honoring `provides`
# ---------------------------------------------------------------------- #


def _stub_manifest(name: str, provides: list[str]) -> Manifest:
    return Manifest(
        name=name, version="1.0.0", schema_version=1,
        plugin_type="out-of-process", capability_class="channel",
        intent_primary="x", keywords=(), provides=tuple(provides),
        requires=(), audit_level="experimental",
        platforms_supported=("linux-x64", "macos-arm64", "macos-x64",
                             "linux-arm64", "windows-x64"),
        side_effects={}, resources={},
        entry={"type": "stdio", "command": ["python", "-m", name]},
        dependencies={}, maintainer={}, license="Apache-2.0", raw={},
    )


async def test_substrate_registers_messagechannel_capability(
    substrate: Substrate,
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    client = _StubMCPClient("telegram-channel", ["send_message", "send_photo"])
    manifest = _stub_manifest("telegram-channel", ["MessageChannel:1.0"])
    ps._register_oop_capabilities(client, manifest)  # type: ignore[arg-type]

    assert "MessageChannel" in bus.list_capabilities()
    impl = bus.get("MessageChannel", min_trust="experimental")
    assert isinstance(impl, _MCPChannelAdapter)


async def test_substrate_registers_multiple_provides(
    substrate: Substrate,
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    client = _StubMCPClient("multi", ["send_message", "watch_event"])
    manifest = _stub_manifest("multi", ["MessageChannel:1.0", "EventTrigger:1.0"])
    ps._register_oop_capabilities(client, manifest)  # type: ignore[arg-type]

    assert "MessageChannel" in bus.list_capabilities()
    assert "EventTrigger" in bus.list_capabilities()
    # MessageChannel gets the channel adapter; others get the generic adapter.
    mc = bus.get("MessageChannel", min_trust="experimental")
    assert isinstance(mc, _MCPChannelAdapter)
    et = bus.get("EventTrigger", min_trust="experimental")
    assert isinstance(et, _MCPToolsAdapter)
    assert not isinstance(et, _MCPChannelAdapter)


# ---------------------------------------------------------------------- #
# Full reactive flow: incoming → session → agent → channel → send_message
# ---------------------------------------------------------------------- #


class _EchoModel:
    async def complete(self, messages, tools=None, model=None):
        last = next((m for m in reversed(messages) if m["role"] == "user"), None)
        return {"content": f"echo: {last['content'] if last else ''}", "tool_calls": []}


async def test_incoming_message_flows_through_to_send_message(
    substrate: Substrate,
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)

    # Wire a stub OOP "telegram" client + manifest
    client = _StubMCPClient("telegram-channel", ["send_message"])
    manifest = _stub_manifest("telegram-channel", ["MessageChannel:1.0"])
    ps._register_oop_capabilities(client, manifest)  # type: ignore[arg-type]
    ps._wire_oop_notifications(client, manifest)  # type: ignore[arg-type]

    # Wire the kernel-side bridge (boot() normally does this)
    sr = SessionRuntime(substrate)
    sr.set_agent_loop(
        AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    )
    bus.register("Model", "1.0.0", _EchoModel(), trust_level="experimental")

    bridge = api._for_plugin("kernel-bridge")
    async def _on_incoming(**payload):
        chan = payload.get("source") or payload.get("channel") or "incoming"
        chat = payload.get("chat_id", "default")
        await sr.submit(f"{chan}:{chat}", "incoming_message", payload)
    bridge.on("incoming_message", _on_incoming)

    # Simulate a Telegram user message
    await client.emit_incoming(
        channel="telegram", chat_id=12345, user_id=7, user_name="Liu",
        text="hello bot", ts=1.0,
    )
    # Give the lane a tick to process
    await sr.wait_idle(timeout=5)

    # The agent reply should have been sent back via send_message
    assert client.calls, "no tool call dispatched to OOP channel"
    name, args = client.calls[-1]
    assert name == "send_message"
    assert args["chat_id"] == 12345
    assert args["text"] == "echo: hello bot"

    # And persisted in the right session
    msgs = await substrate.load_messages("telegram-channel:12345")
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "hello bot"
    assert msgs[1]["content"] == "echo: hello bot"


async def test_incoming_with_no_chat_id_uses_default_session(
    substrate: Substrate,
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    client = _StubMCPClient("webhook", ["send_message"])
    manifest = _stub_manifest("webhook", ["MessageChannel:1.0"])
    ps._register_oop_capabilities(client, manifest)  # type: ignore[arg-type]
    ps._wire_oop_notifications(client, manifest)  # type: ignore[arg-type]

    sr = SessionRuntime(substrate)
    sr.set_agent_loop(
        AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    )
    bus.register("Model", "1.0.0", _EchoModel(), trust_level="experimental")

    bridge = api._for_plugin("kernel-bridge")
    async def _on_incoming(**payload):
        chan = payload.get("source") or payload.get("channel") or "incoming"
        chat = payload.get("chat_id", "default")
        await sr.submit(f"{chan}:{chat}", "incoming_message", payload)
    bridge.on("incoming_message", _on_incoming)

    await client.emit_incoming(channel="webhook", text="hi no chat id")
    await sr.wait_idle(timeout=5)

    msgs = await substrate.load_messages("webhook:default")
    assert msgs and msgs[0]["content"] == "hi no chat id"
