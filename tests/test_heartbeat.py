"""Heartbeat agent tests."""
from __future__ import annotations

import asyncio
import json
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
    shutil.copytree(PLUGINS / "cron-trigger", root / "cron-trigger")
    shutil.copytree(PLUGINS / "heartbeat-agent", root / "heartbeat-agent")
    return root


class _DecisionModel:
    """Returns a configurable JSON-shaped decision."""

    def __init__(self, decision: dict, raw: str | None = None) -> None:
        self.decision = decision
        self.raw = raw
        self.calls = 0

    async def complete(self, messages, tools=None, model=None):
        self.calls += 1
        content = self.raw if self.raw is not None else json.dumps(self.decision)
        return {"content": content}


class _StubChannel:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return "ok"


async def _kernel(substrate, plugins_root, *, config=None):
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config=config or {},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    return bus, api


async def test_heartbeat_registers_capability(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    assert "Heartbeat" in bus.list_capabilities()
    hb = bus.get("Heartbeat", min_trust="experimental")
    assert hasattr(hb, "tick")


async def test_tick_with_no_model_returns_no_act(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    hb = bus.get("Heartbeat", min_trust="experimental")
    result = await hb.tick(session_id="s1")
    assert result["acted"] is False
    assert "no Model" in result["reason"]


async def test_tick_model_says_no_results_in_no_action(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    model = _DecisionModel({"act": False, "reasoning": "user is sleeping"})
    bus.register("Model", "1.0.0", model, trust_level="experimental")

    hb = bus.get("Heartbeat", min_trust="experimental")
    result = await hb.tick(session_id="s1")
    assert result["acted"] is False
    assert "sleeping" in result["reason"]
    assert model.calls == 1


async def test_tick_model_says_act_writes_to_session(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    bus.register(
        "Model", "1.0.0",
        _DecisionModel({"act": True, "message": "hello from heartbeat",
                        "reasoning": "scheduled reminder"}),
        trust_level="experimental",
    )

    hb = bus.get("Heartbeat", min_trust="experimental")
    result = await hb.tick(session_id="hb-test")
    assert result["acted"] is True
    assert result["message"] == "hello from heartbeat"

    # Even without a Channel, the message was persisted in the session.
    msgs = await substrate.load_messages("hb-test")
    assert any(m["content"] == "hello from heartbeat" for m in msgs)


async def test_tick_with_channel_actually_sends(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    bus.register("Model", "1.0.0",
                 _DecisionModel({"act": True, "message": "ping",
                                 "reasoning": "demo"}),
                 trust_level="experimental")
    channel = _StubChannel()
    bus.register("MessageChannel", "1.0.0", channel, trust_level="experimental")

    hb = bus.get("Heartbeat", min_trust="experimental")
    result = await hb.tick(session_id="s1", channel_name="stub",
                           channel_chat_id=12345)
    assert result["acted"] is True
    assert result["via"] == "stub"
    assert channel.sent == [{"text": "ping", "chat_id": 12345}]


async def test_parses_messy_model_reply(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    # Real LLMs often wrap JSON in prose
    raw = "Sure, here's my decision: " + json.dumps({"act": False, "reasoning": "lol"}) + " hope this helps"
    bus.register("Model", "1.0.0", _DecisionModel({}, raw=raw),
                 trust_level="experimental")

    hb = bus.get("Heartbeat", min_trust="experimental")
    result = await hb.tick(session_id="s1")
    assert result["acted"] is False
    assert result["reason"] == "lol"


async def test_cron_tick_drives_heartbeat(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, api = await _kernel(substrate, plugins_root)
    model = _DecisionModel({"act": True, "message": "auto-ping",
                            "reasoning": "test"})
    bus.register("Model", "1.0.0", model, trust_level="experimental")

    hb = bus.get("Heartbeat", min_trust="experimental")
    res = hb.start(interval_seconds=0.05, session_id="auto",
                   channel_name=None)
    assert res == "scheduled"
    await asyncio.sleep(0.15)
    hb.stop()
    # At least one tick should have produced a message
    msgs = await substrate.load_messages("auto")
    assert any(m["content"] == "auto-ping" for m in msgs)


async def test_decision_with_no_message_does_not_send(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    bus.register("Model", "1.0.0",
                 _DecisionModel({"act": True, "message": "", "reasoning": "x"}),
                 trust_level="experimental")
    hb = bus.get("Heartbeat", min_trust="experimental")
    result = await hb.tick(session_id="s1")
    assert result["acted"] is False
    assert "empty message" in result["reason"]


async def test_garbage_model_reply_falls_back_to_no_act(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    bus.register("Model", "1.0.0",
                 _DecisionModel({}, raw="not json at all just words"),
                 trust_level="experimental")
    hb = bus.get("Heartbeat", min_trust="experimental")
    result = await hb.tick(session_id="s1")
    assert result["acted"] is False


async def test_heartbeat_audit_log(
    substrate: Substrate, plugins_root: Path
) -> None:
    bus, _ = await _kernel(substrate, plugins_root)
    bus.register("Model", "1.0.0",
                 _DecisionModel({"act": True, "message": "x", "reasoning": "y"}),
                 trust_level="experimental")
    hb = bus.get("Heartbeat", min_trust="experimental")
    await hb.tick(session_id="s1")
    await asyncio.sleep(0.05)  # let fire-and-forget audits flush
    rows = await substrate.audit_tail(n=20)
    plugins = {r["plugin"] for r in rows}
    assert "heartbeat-agent" in plugins
    actions = {r["action"] for r in rows}
    assert "heartbeat_tick" in actions or "heartbeat_acted" in actions
