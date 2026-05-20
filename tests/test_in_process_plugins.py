"""Smoke tests for the bundled in-process plugins (memory, cron)."""
from __future__ import annotations

import asyncio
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
    shutil.copytree(PLUGINS / "sqlite-memory", root / "sqlite-memory")
    shutil.copytree(PLUGINS / "cron-trigger", root / "cron-trigger")
    return root


async def test_sqlite_memory_loads(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"memory.data_dir": str(tmp_path / "mem")},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    mem = bus.get("Memory", min_trust="experimental")
    mem.store_turn("s1", "user", "hello there")
    mem.store_turn("s1", "assistant", "hi back")
    recent = mem.load_recent("s1")
    assert [m["role"] for m in recent] == ["user", "assistant"]


async def test_sqlite_memory_remember_recall(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"memory.data_dir": str(tmp_path / "mem")},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    mem = bus.get("Memory", min_trust="experimental")
    mem.remember("user prefers concise replies", score=0.9)
    mem.remember("trivia: pluto is a dwarf planet", score=0.3)  # below threshold
    text = mem.recall("concise")
    assert "concise" in text
    text2 = mem.recall("pluto")
    assert text2 == ""


async def test_cron_trigger_fires(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    cron = bus.get("EventTrigger", min_trust="experimental")

    ticks: list[dict] = []
    async def handler(**payload):
        ticks.append(payload)
    api.on("cron.tick", handler)

    cron.schedule("test", interval_seconds=0.05, payload={"x": 1})
    await asyncio.sleep(0.18)
    cron.cancel("test")
    assert len(ticks) >= 2
    assert all(t["payload"] == {"x": 1} for t in ticks)
