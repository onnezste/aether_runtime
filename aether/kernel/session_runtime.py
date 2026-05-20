"""L3 — Session runtime.

One asyncio.Queue per session_id (the "lane"). Same-session events run
strictly serially; different sessions run in parallel.

Crash-only design (CLAUDE.md §3.5):
    * No graceful shutdown. Process death is the only exit path.
    * Every event is durably enqueued in `event_queue` BEFORE being
      handed to the agent loop.
    * After the agent finishes processing an event, a checkpoint row is
      written and the event is marked processed.
    * On restart, `restore_from_checkpoint()` reads unprocessed events
      back into their lanes.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Protocol

from aether.kernel.substrate import Substrate
from aether.kernel.types import Event


class AgentLoopLike(Protocol):
    async def process(self, session_id: str, event: Event) -> None: ...


@dataclass(slots=True)
class SessionLane:
    session_id: str
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    running: bool = False
    last_event_id: int = 0


class SessionRuntime:
    def __init__(self, substrate: Substrate) -> None:
        self._sub = substrate
        self.lanes: dict[str, SessionLane] = {}
        self.agent_loop: AgentLoopLike | None = None
        self._drain_tasks: dict[str, asyncio.Task] = {}

    # -- wiring ------------------------------------------------------------

    def set_agent_loop(self, loop: AgentLoopLike) -> None:
        self.agent_loop = loop

    # -- submit ------------------------------------------------------------

    async def submit(
        self,
        session_id: str,
        event_type: str,
        payload: dict[str, Any] | None = None,
    ) -> int:
        """Durably enqueue an event for the lane of `session_id`."""
        event = Event(type=event_type, session_id=session_id, payload=payload or {})
        eid = await self._sub.enqueue_event(session_id, event.to_dict())

        lane = self.lanes.setdefault(session_id, SessionLane(session_id=session_id))
        await lane.queue.put((eid, event))
        if not lane.running:
            self._drain_tasks[session_id] = asyncio.create_task(self._drain(lane))
        return eid

    # -- drain (per-lane worker) -------------------------------------------

    async def _drain(self, lane: SessionLane) -> None:
        lane.running = True
        try:
            while True:
                try:
                    eid, event = lane.queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    if self.agent_loop is not None:
                        await self.agent_loop.process(lane.session_id, event)
                    await self._checkpoint(lane.session_id, eid)
                except Exception as exc:
                    # Crash-only: don't exit the lane. Log, audit, continue.
                    self._sub.log(
                        "error",
                        "session_runtime.process_failed",
                        session=lane.session_id,
                        event_id=eid,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    await self._sub.audit(
                        "session_runtime",
                        "process_failed",
                        {
                            "session": lane.session_id,
                            "event_id": eid,
                            "error": str(exc),
                        },
                        result="error",
                    )
                    # Still mark this event processed; otherwise we'd loop
                    # on it forever. Crash-only does not mean retry-forever.
                    await self._sub.mark_event_processed(eid)
                finally:
                    lane.last_event_id = max(lane.last_event_id, eid)
        finally:
            lane.running = False

    # -- checkpoint --------------------------------------------------------

    async def _checkpoint(self, session_id: str, event_id: int) -> None:
        await self._sub.mark_event_processed(event_id)
        await self._sub.save_checkpoint(session_id, last_event=event_id)

    # -- restore -----------------------------------------------------------

    async def restore_from_checkpoint(self) -> int:
        """On startup, re-enqueue all unprocessed events into their lanes."""
        events = await self._sub.unprocessed_events()
        for row in events:
            sid = row["session_id"]
            payload = row["payload"]
            event = Event.from_dict(payload)
            lane = self.lanes.setdefault(sid, SessionLane(session_id=sid))
            await lane.queue.put((row["id"], event))
            if not lane.running:
                self._drain_tasks[sid] = asyncio.create_task(self._drain(lane))
        return len(events)

    # -- introspection -----------------------------------------------------

    async def wait_idle(self, timeout: float = 5.0) -> None:
        """Wait until every lane has emptied its queue. Test helper."""
        end = self._sub.monotonic() + timeout
        while self._sub.monotonic() < end:
            if all(lane.queue.empty() and not lane.running for lane in self.lanes.values()):
                # Allow any final tasks to settle
                await asyncio.sleep(0)
                if all(lane.queue.empty() and not lane.running for lane in self.lanes.values()):
                    return
            await asyncio.sleep(0.01)
        raise TimeoutError("lanes did not drain within timeout")
