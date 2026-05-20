"""L1 PluginSubstrate end-to-end tests (Day 3.5 critical milestone)."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.plugin_substrate import (
    PluginSubstrate,
    current_platform_id,
)
from aether.kernel.policy_guard import BudgetTracker
from aether.kernel.substrate import Substrate
from aether.kernel.types import PluginState


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def plugins_dir(tmp_path: Path) -> Path:
    root = tmp_path / "plugins"
    root.mkdir()
    shutil.copytree(FIXTURES / "dummy_plugin", root / "dummy-plugin")
    return root


async def test_discover_and_load_dummy(
    substrate: Substrate, plugins_dir: Path
) -> None:
    """Day 3.5 critical milestone: empty plugin loads end-to-end."""
    bus = CapabilityBus()
    budget = BudgetTracker(substrate)
    api = KernelAPI(substrate, bus, budget)
    sub = PluginSubstrate(substrate, api)

    loaded = await sub.discover_and_load(plugins_dir)
    assert len(loaded) == 1
    plugin = loaded[0]
    assert plugin.manifest.name == "dummy-plugin"
    assert plugin.state == PluginState.RUNNING
    assert plugin.error == ""

    # Capability was registered via KernelAPI.
    assert "Memory" in bus.list_capabilities()
    impl = bus.get("Memory", min_trust="experimental")
    assert impl is plugin.in_process_instance

    # Plugin received a KernelAPI view bound to its own name.
    from aether.kernel.kernel_api import KernelAPI as _KAPI
    assert isinstance(impl.registered_with, _KAPI)
    assert impl.registered_with._current_plugin == "dummy-plugin"
    # And it shares state with the root api (registering a capability
    # on the view shows up on the root bus).
    assert impl.registered_with._shared is api._shared


async def test_module_namespace_isolation(
    substrate: Substrate, plugins_dir: Path
) -> None:
    """sys.modules must use the aether_plugin.* prefix to avoid pollution."""
    bus = CapabilityBus()
    budget = BudgetTracker(substrate)
    api = KernelAPI(substrate, bus, budget)
    sub = PluginSubstrate(substrate, api)
    await sub.discover_and_load(plugins_dir)

    assert "aether_plugin.dummy_plugin" in sys.modules
    # Plain "dummy_plugin" must NOT be in sys.modules at top level
    assert "dummy_plugin" not in sys.modules


async def test_skips_unsupported_platform(
    substrate: Substrate, tmp_path: Path
) -> None:
    """A plugin whose `platforms.supported` excludes the host is not loaded."""
    plugin_dir = tmp_path / "plugins" / "elsewhere"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.yaml").write_text(
        "name: elsewhere\n"
        "version: 0.1.0\n"
        "schema_version: 1\n"
        "maintainer:\n"
        "  name: t\n"
        "  public_key: 'ed25519:00'\n"
        "license: Apache-2.0\n"
        "plugin_type: in-process\n"
        "capability_class: memory\n"
        "intent:\n"
        "  primary: x\n"
        "keywords: [x]\n"
        "provides: ['Memory:1.0']\n"
        "platforms:\n"
        "  supported: ['esp32']\n"
        "audit:\n"
        "  level: experimental\n"
    )

    bus = CapabilityBus()
    budget = BudgetTracker(substrate)
    api = KernelAPI(substrate, bus, budget)
    sub = PluginSubstrate(substrate, api)

    result = await sub.discover_and_load(plugin_dir.parent)
    assert len(result) == 1
    assert result[0].state == PluginState.DISCOVERED  # never advanced
    assert "platform" in result[0].error


async def test_signature_failure_keeps_plugin_unloaded(
    substrate: Substrate, tmp_path: Path
) -> None:
    plugin_dir = tmp_path / "plugins" / "needs-sig"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.yaml").write_text(
        "name: needs-sig\n"
        "version: 0.1.0\n"
        "schema_version: 1\n"
        "maintainer:\n"
        "  name: t\n"
        "  public_key: 'ed25519:00'\n"
        "license: Apache-2.0\n"
        "plugin_type: in-process\n"
        "capability_class: memory\n"
        "intent:\n"
        "  primary: x\n"
        "keywords: [x]\n"
        "provides: ['Memory:1.0']\n"
        f"platforms:\n  supported: ['{current_platform_id()}']\n"
        "audit:\n"
        "  level: community_signed\n"  # requires sig, no file present
    )

    bus = CapabilityBus()
    budget = BudgetTracker(substrate)
    api = KernelAPI(substrate, bus, budget)
    sub = PluginSubstrate(substrate, api)

    result = await sub.discover_and_load(plugin_dir.parent)
    assert len(result) == 1
    assert result[0].state == PluginState.DISCOVERED
    assert "signature" in result[0].error.lower()


def test_current_platform_id_is_known() -> None:
    pid = current_platform_id()
    assert any(pid.startswith(p) for p in ("macos", "linux", "windows"))
