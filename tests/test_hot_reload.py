"""Hot reload tests: install / uninstall / upgrade / rollback at runtime."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.plugin_substrate import PluginSubstrate
from aether.kernel.policy_guard import BudgetTracker
from aether.kernel.substrate import Substrate
from aether.kernel.types import PluginState


REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures"


@pytest.fixture
def empty_plugins_root(tmp_path: Path) -> Path:
    root = tmp_path / "plugins"
    root.mkdir()
    return root


def _read_yaml(p: Path) -> dict:
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def _write_yaml(p: Path, data: dict) -> None:
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


async def _new_substrate_kernel(substrate: Substrate, plugins_root: Path):
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(plugins_root)
    return bus, ps


async def test_install_plugin_loads_at_runtime(
    substrate: Substrate, empty_plugins_root: Path, tmp_path: Path
) -> None:
    bus, ps = await _new_substrate_kernel(substrate, empty_plugins_root)
    assert "Memory" not in bus.list_capabilities()

    rec = await ps.install_plugin(FIXTURES / "dummy_plugin", empty_plugins_root)
    assert rec.state == PluginState.RUNNING
    assert "Memory" in bus.list_capabilities()


async def test_uninstall_removes_capability(
    substrate: Substrate, empty_plugins_root: Path
) -> None:
    bus, ps = await _new_substrate_kernel(substrate, empty_plugins_root)
    await ps.install_plugin(FIXTURES / "dummy_plugin", empty_plugins_root)
    assert "Memory" in bus.list_capabilities()
    ok = await ps.uninstall_plugin("dummy-plugin")
    assert ok
    assert "Memory" not in bus.list_capabilities()


async def test_upgrade_swaps_in_new_version(
    substrate: Substrate, empty_plugins_root: Path, tmp_path: Path
) -> None:
    bus, ps = await _new_substrate_kernel(substrate, empty_plugins_root)
    await ps.install_plugin(FIXTURES / "dummy_plugin", empty_plugins_root)
    assert ps.get("dummy-plugin").manifest.version == "0.1.0"

    # Prepare a v0.2.0 in a sibling dir
    upgrade_src = tmp_path / "dummy-v2"
    shutil.copytree(FIXTURES / "dummy_plugin", upgrade_src)
    manifest_path = upgrade_src / "plugin.yaml"
    meta = _read_yaml(manifest_path)
    meta["version"] = "0.2.0"
    _write_yaml(manifest_path, meta)

    rec = await ps.upgrade_plugin(upgrade_src, empty_plugins_root)
    assert rec.manifest.version == "0.2.0"
    assert rec.state == PluginState.RUNNING

    # Old version moved to .trash/
    trash = empty_plugins_root / ".trash"
    assert any(p.name.startswith("dummy-plugin-") for p in trash.iterdir())


async def test_rollback_restores_previous_version(
    substrate: Substrate, empty_plugins_root: Path, tmp_path: Path
) -> None:
    bus, ps = await _new_substrate_kernel(substrate, empty_plugins_root)
    await ps.install_plugin(FIXTURES / "dummy_plugin", empty_plugins_root)

    # Upgrade to 0.2.0
    upgrade_src = tmp_path / "dummy-v2"
    shutil.copytree(FIXTURES / "dummy_plugin", upgrade_src)
    manifest_path = upgrade_src / "plugin.yaml"
    meta = _read_yaml(manifest_path)
    meta["version"] = "0.2.0"
    _write_yaml(manifest_path, meta)
    await ps.upgrade_plugin(upgrade_src, empty_plugins_root)
    assert ps.get("dummy-plugin").manifest.version == "0.2.0"

    # Rollback
    rec = await ps.rollback_plugin("dummy-plugin", empty_plugins_root)
    assert rec is not None
    assert rec.manifest.version == "0.1.0"


async def test_install_duplicate_raises(
    substrate: Substrate, empty_plugins_root: Path
) -> None:
    bus, ps = await _new_substrate_kernel(substrate, empty_plugins_root)
    await ps.install_plugin(FIXTURES / "dummy_plugin", empty_plugins_root)
    with pytest.raises(ValueError, match="already loaded"):
        await ps.install_plugin(FIXTURES / "dummy_plugin", empty_plugins_root)


async def test_uninstall_unknown_plugin_returns_false(
    substrate: Substrate, empty_plugins_root: Path
) -> None:
    bus, ps = await _new_substrate_kernel(substrate, empty_plugins_root)
    assert await ps.uninstall_plugin("nope") is False
