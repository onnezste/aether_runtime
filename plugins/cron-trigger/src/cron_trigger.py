"""Simple interval-based trigger plugin.

Schedule jobs by calling `schedule(name, interval_seconds, payload)`.
Each tick emits a kernel event of type "cron.tick" with the given payload.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class _Job:
    name: str
    interval: float
    payload: dict[str, Any]
    next_fire: float = 0.0
    task: asyncio.Task | None = field(default=None, repr=False)


class CronTriggerPlugin:
    name = "cron-trigger"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self.jobs: dict[str, _Job] = {}

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        kernel.register_capability(
            "EventTrigger",
            "1.0.0",
            self,
            provides=["schedule", "cancel", "list_jobs"],
            trust_level="experimental",
        )
        kernel.log("info", "cron_trigger.registered")

    def schedule(
        self,
        name: str,
        interval_seconds: float,
        payload: dict[str, Any] | None = None,
    ) -> str:
        if name in self.jobs:
            self.cancel(name=name)
        job = _Job(
            name=name,
            interval=float(interval_seconds),
            payload=payload or {},
            next_fire=time.time() + float(interval_seconds),
        )
        job.task = asyncio.create_task(self._tick(job))
        self.jobs[name] = job
        if self.kernel is not None:
            self.kernel.audit("schedule", name=name, interval=interval_seconds)
        return "scheduled"

    def cancel(self, name: str) -> str:
        job = self.jobs.pop(name, None)
        if job is None:
            return "not found"
        if job.task is not None:
            job.task.cancel()
        if self.kernel is not None:
            self.kernel.audit("cancel", name=name)
        return "cancelled"

    def list_jobs(self) -> list[dict[str, Any]]:
        return [
            {"name": j.name, "interval": j.interval, "next_fire": j.next_fire}
            for j in self.jobs.values()
        ]

    async def _tick(self, job: _Job) -> None:
        try:
            while True:
                await asyncio.sleep(max(0.0, job.next_fire - time.time()))
                if self.kernel is not None:
                    await self.kernel.emit(
                        "cron.tick",
                        name=job.name,
                        payload=job.payload,
                    )
                job.next_fire = time.time() + job.interval
        except asyncio.CancelledError:
            pass


def create_plugin() -> CronTriggerPlugin:
    return CronTriggerPlugin()
