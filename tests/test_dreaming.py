"""sqlite-memory dreaming tests."""
from __future__ import annotations

import shutil
import time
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
    return root


async def _setup_memory(substrate, plugins_root, mem_dir, model_impl=None):
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"memory.data_dir": str(mem_dir)},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    if model_impl is not None:
        bus.register("Model", "1.0.0", model_impl, trust_level="experimental")
    return bus.get("Memory", min_trust="experimental")


class _ScoringModel:
    """Always returns a fixed score for `complete`."""

    def __init__(self, score: float) -> None:
        self.score = score
        self.calls = 0

    async def complete(self, messages, tools=None, model=None):
        self.calls += 1
        return {"content": f"{self.score}"}


async def test_dream_with_model_promotes_high_scoring_lines(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    mem_dir = tmp_path / "mem"
    mem_dir.mkdir()
    day = "2026-04-30"
    (mem_dir / f"daily-{day}.md").write_text(
        "- [09:00 s1 user] mundane chatter\n"
        "- [10:00 s1 user] I love the new approach\n"
        "- [11:00 s1 assistant] sure\n",
        encoding="utf-8",
    )
    model = _ScoringModel(score=0.85)
    mem = await _setup_memory(substrate, plugins_root, mem_dir, model)
    out = await mem.dream(target_day=day)
    assert "dreamt 3" in out  # all three above 0.6
    assert model.calls == 3
    memfile = (mem_dir / "MEMORY.md").read_text()
    assert "love the new approach" in memfile


async def test_dream_filters_low_score_lines(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    mem_dir = tmp_path / "mem"
    mem_dir.mkdir()
    day = "2026-04-30"
    (mem_dir / f"daily-{day}.md").write_text(
        "- mundane\n- another\n- yet another\n",
        encoding="utf-8",
    )
    model = _ScoringModel(score=0.2)
    mem = await _setup_memory(substrate, plugins_root, mem_dir, model)
    out = await mem.dream(target_day=day)
    assert "nothing scored above threshold" in out
    assert not (mem_dir / "MEMORY.md").is_file()


async def test_dream_falls_back_to_heuristic_when_no_model(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    mem_dir = tmp_path / "mem"
    mem_dir.mkdir()
    day = "2026-04-30"
    (mem_dir / f"daily-{day}.md").write_text(
        "- This is important! deadline tomorrow!\n"
        "- random chatter\n",
        encoding="utf-8",
    )
    mem = await _setup_memory(substrate, plugins_root, mem_dir, model_impl=None)
    out = await mem.dream(target_day=day)
    # First line has both '!' (0.4) and emotion 'important' / 'deadline' (0.3) → ~0.7
    assert "dreamt" in out


async def test_dream_no_daily_note(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    mem_dir = tmp_path / "mem"
    mem_dir.mkdir()
    mem = await _setup_memory(substrate, plugins_root, mem_dir, None)
    out = await mem.dream(target_day="2099-12-31")
    assert "no daily note" in out


async def test_dream_handles_model_error_gracefully(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    mem_dir = tmp_path / "mem"
    mem_dir.mkdir()
    day = "2026-04-30"
    (mem_dir / f"daily-{day}.md").write_text(
        "- important! deadline\n", encoding="utf-8"
    )

    class _BoomModel:
        async def complete(self, messages, tools=None, model=None):
            raise RuntimeError("offline")

    mem = await _setup_memory(substrate, plugins_root, mem_dir, _BoomModel())
    out = await mem.dream(target_day=day)
    # Falls back to heuristic, which scores the line above threshold
    assert "dreamt" in out
