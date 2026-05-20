"""rule-router tests."""
from __future__ import annotations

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
    shutil.copytree(PLUGINS / "rule-router", root / "rule-router")
    return root


async def _bus(substrate: Substrate, plugins_root: Path, tmp_path: Path):
    bus = CapabilityBus()
    api = KernelAPI(
        substrate, bus, BudgetTracker(substrate),
        config={"router.data_dir": str(tmp_path / "router")},
    )
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    return bus


async def test_short_greeting_routes_to_tiny(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = await _bus(substrate, plugins_root, tmp_path)
    r = bus.get("Router", min_trust="experimental")
    choice = r.route([{"role": "user", "content": "hi"}])
    assert choice["rule"] == "tiny"
    assert choice["tier"] == 1


async def test_code_pattern_routes_to_code_model(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = await _bus(substrate, plugins_root, tmp_path)
    r = bus.get("Router", min_trust="experimental")
    choice = r.route([{"role": "user", "content": "```python\ndef foo(): pass\n```"}])
    assert choice["rule"] == "code"


async def test_long_message_routes_to_long_model(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = await _bus(substrate, plugins_root, tmp_path)
    r = bus.get("Router", min_trust="experimental")
    text = "x " * 400  # >600 chars
    choice = r.route([{"role": "user", "content": text}])
    assert choice["rule"] == "long"


async def test_user_pref_overrides_rules(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = await _bus(substrate, plugins_root, tmp_path)
    r = bus.get("Router", min_trust="experimental")
    r.set_user_pref(user_id="u1", model="custom-mix")
    choice = r.route(
        [{"role": "user", "content": "hi"}],
        hints={"user_id": "u1"},
    )
    assert choice["tier"] == 2
    assert choice["model"] == "custom-mix"


async def test_classifier_tier_for_question(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = await _bus(substrate, plugins_root, tmp_path)
    r = bus.get("Router", min_trust="experimental")
    choice = r.route([{"role": "user", "content": "explain how diffusion models work"}])
    assert choice["tier"] in (1, 3)  # may match "long"/"code" or fall through to classifier


async def test_state_persists_across_load(
    substrate: Substrate, plugins_root: Path, tmp_path: Path
) -> None:
    bus = await _bus(substrate, plugins_root, tmp_path)
    r = bus.get("Router", min_trust="experimental")
    r.set_user_pref("u2", "fancy-model")
    r.report_outcome("tiny", success=True)
    r.report_outcome("tiny", success=True)
    snap = r.stats_snapshot()
    assert snap["tiny"]["fires"] >= 1

    # Reload as a fresh kernel: same data_dir, prefs should survive
    bus2 = await _bus(substrate, plugins_root, tmp_path)
    r2 = bus2.get("Router", min_trust="experimental")
    choice = r2.route([{"role": "user", "content": "anything"}],
                      hints={"user_id": "u2"})
    assert choice["model"] == "fancy-model"
