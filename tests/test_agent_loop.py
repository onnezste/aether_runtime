"""L4 AgentLoop tests with a stub Model capability."""
from __future__ import annotations

import pytest

from aether.kernel.agent_loop import AgentLoop
from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.policy_guard import ActionValidator
from aether.kernel.session_runtime import SessionRuntime
from aether.kernel.substrate import Substrate
from aether.kernel.types import Event


class StubModel:
    """A model that echoes the last user message back."""

    def __init__(self) -> None:
        self.calls: list[list[dict]] = []

    async def complete(self, messages, tools=None, model=None):
        self.calls.append(list(messages))
        last_user = next((m for m in reversed(messages) if m["role"] == "user"), None)
        text = last_user["content"] if last_user else ""
        return {"content": f"echo: {text}", "tool_calls": []}


class StubToolCallingModel:
    """A model that first calls a tool, then returns content."""

    def __init__(self, tool_name: str) -> None:
        self._called = False
        self._tool_name = tool_name

    async def complete(self, messages, tools=None, model=None):
        if not self._called:
            self._called = True
            return {
                "content": "",
                "tool_calls": [{"name": self._tool_name, "arguments": {}}],
            }
        return {"content": "done after tool", "tool_calls": []}


class StubMemory:
    def __init__(self) -> None:
        self.fetched = 0

    def fetch(self) -> str:
        self.fetched += 1
        return "memory-data"


async def test_basic_message_loop(substrate: Substrate) -> None:
    bus = CapabilityBus()
    model = StubModel()
    bus.register("Model", "1.0.0", model, trust_level="experimental")

    loop = AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    event = Event(type="msg", session_id="s1", payload={"text": "hello"})
    await loop.process("s1", event)

    msgs = await substrate.load_messages("s1")
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"] == "echo: hello"


async def test_tool_call_dispatch(substrate: Substrate) -> None:
    bus = CapabilityBus()
    memory = StubMemory()
    bus.register("Memory", "1.0.0", memory, provides=["fetch"], trust_level="experimental")

    model = StubToolCallingModel(tool_name="Memory.fetch")
    bus.register("Model", "1.0.0", model, trust_level="experimental")

    loop = AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    event = Event(type="msg", session_id="s1", payload={"text": "do tool"})
    await loop.process("s1", event)

    assert memory.fetched == 1
    msgs = await substrate.load_messages("s1")
    assert msgs[-1]["content"] == "done after tool"


async def test_blocked_tool_does_not_run(substrate: Substrate) -> None:
    bus = CapabilityBus()
    called = []

    class Dangerous:
        def delete(self, **kw) -> str:
            called.append(kw)
            return "ran"

    bus.register("FS", "1.0.0", Dangerous(), provides=["delete"], trust_level="experimental")
    model = StubToolCallingModel(tool_name="FS.delete")
    bus.register("Model", "1.0.0", model, trust_level="experimental")

    loop = AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    await loop.process("s1", Event(type="msg", session_id="s1", payload={"text": "x"}))
    # Validator should flag the dangerous keyword and the tool must not have run.
    assert called == []


async def test_agent_loop_integration_with_session_runtime(substrate: Substrate) -> None:
    bus = CapabilityBus()
    bus.register("Model", "1.0.0", StubModel(), trust_level="experimental")

    sr = SessionRuntime(substrate)
    sr.set_agent_loop(AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental"))
    await sr.submit("s1", "msg", {"text": "first"})
    await sr.submit("s1", "msg", {"text": "second"})
    await sr.wait_idle()

    msgs = await substrate.load_messages("s1")
    # 2 user + 2 assistant turns
    assert len(msgs) == 4
    assert msgs[1]["content"] == "echo: first"
    assert msgs[3]["content"] == "echo: second"


async def test_drops_unknown_event_type(substrate: Substrate) -> None:
    bus = CapabilityBus()
    bus.register("Model", "1.0.0", StubModel(), trust_level="experimental")

    loop = AgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    await loop.process("s1", Event(type="weird", session_id="s1", payload={"x": 1}))
    msgs = await substrate.load_messages("s1")
    assert msgs == []
