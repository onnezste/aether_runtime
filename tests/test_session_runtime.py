"""L3 SessionRuntime tests."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from pathlib import Path

import pytest

from aether.kernel.session_runtime import SessionRuntime
from aether.kernel.substrate import Substrate
from aether.kernel.types import Event


class StubAgent:
    """Recording agent that just appends to a per-session list."""

    def __init__(self, fail_on: set[str] | None = None) -> None:
        self.calls: dict[str, list[str]] = defaultdict(list)
        self.fail_on = fail_on or set()

    async def process(self, session_id: str, event: Event) -> None:
        if event.payload.get("text") in self.fail_on:
            raise RuntimeError("simulated failure")
        # Yield to ensure two events on different sessions can interleave
        await asyncio.sleep(0)
        self.calls[session_id].append(event.payload.get("text", ""))


async def test_single_session_strict_order(substrate: Substrate) -> None:
    sr = SessionRuntime(substrate)
    agent = StubAgent()
    sr.set_agent_loop(agent)

    for i in range(20):
        await sr.submit("s1", "msg", {"text": str(i)})
    await sr.wait_idle()

    assert agent.calls["s1"] == [str(i) for i in range(20)]


async def test_multi_session_parallel(substrate: Substrate) -> None:
    sr = SessionRuntime(substrate)
    agent = StubAgent()
    sr.set_agent_loop(agent)

    for sid in range(5):
        for i in range(10):
            await sr.submit(f"s{sid}", "msg", {"text": str(i)})
    await sr.wait_idle()

    for sid in range(5):
        assert agent.calls[f"s{sid}"] == [str(i) for i in range(10)], (
            f"order broken in s{sid}"
        )


async def test_failure_does_not_exit_lane(substrate: Substrate) -> None:
    sr = SessionRuntime(substrate)
    agent = StubAgent(fail_on={"BAD"})
    sr.set_agent_loop(agent)

    await sr.submit("s1", "msg", {"text": "ok1"})
    await sr.submit("s1", "msg", {"text": "BAD"})
    await sr.submit("s1", "msg", {"text": "ok2"})
    await sr.wait_idle()

    # ok2 still gets processed even though BAD raised
    assert agent.calls["s1"] == ["ok1", "ok2"]
    # audit log records the failure
    rows = await substrate.audit_tail()
    assert any(r["action"] == "process_failed" for r in rows)


async def test_crash_recovery_via_restore(tmp_path: Path) -> None:
    """Simulate crash: enqueue events, kill SessionRuntime mid-way,
    restart, verify pending events resume."""
    # Phase 1: enqueue + process one, then "crash"
    sub1 = Substrate(tmp_path / "data")
    await sub1.startup()
    sr1 = SessionRuntime(sub1)
    agent1 = StubAgent()
    sr1.set_agent_loop(agent1)
    await sr1.submit("s1", "msg", {"text": "first"})
    await sr1.wait_idle()
    # Enqueue 3 more but never drain them
    for t in ("second", "third", "fourth"):
        eid = await sub1.enqueue_event("s1", Event(type="msg", session_id="s1",
                                                   payload={"text": t}).to_dict())
        # NOT delivered to lane → simulating crash before drain
        _ = eid
    # Crash
    assert sub1._db is not None
    await sub1._db.close()

    # Phase 2: restart
    sub2 = Substrate(tmp_path / "data")
    await sub2.startup()
    sr2 = SessionRuntime(sub2)
    agent2 = StubAgent()
    sr2.set_agent_loop(agent2)
    restored = await sr2.restore_from_checkpoint()
    assert restored == 3
    await sr2.wait_idle()

    assert agent2.calls["s1"] == ["second", "third", "fourth"]


async def test_high_concurrency(substrate: Substrate) -> None:
    """100 sessions × 10 events each, all order-preserved."""
    sr = SessionRuntime(substrate)
    agent = StubAgent()
    sr.set_agent_loop(agent)

    submissions = []
    for sid in range(100):
        for i in range(10):
            submissions.append(sr.submit(f"s{sid:03d}", "msg", {"text": str(i)}))
    await asyncio.gather(*submissions)
    await sr.wait_idle(timeout=30)

    for sid in range(100):
        key = f"s{sid:03d}"
        assert agent.calls[key] == [str(i) for i in range(10)], f"order broken in {key}"


def test_session_runtime_has_no_shutdown() -> None:
    """Crash-only: SessionRuntime must not expose graceful shutdown."""
    assert not hasattr(SessionRuntime, "shutdown")
    assert not hasattr(SessionRuntime, "close")
    assert not hasattr(SessionRuntime, "stop")
