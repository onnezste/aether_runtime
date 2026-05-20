"""GUI agent loop tests with stub capabilities + bundled GUI plugin smoke."""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.gui_agent_loop import GUIAgentLoop, GUIRunResult
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.plugin_substrate import PluginSubstrate
from aether.kernel.policy_guard import ActionValidator, BudgetTracker
from aether.kernel.substrate import Substrate


REPO = Path(__file__).resolve().parents[1]
PLUGINS = REPO / "plugins"


# ---- stub capabilities ----

class StubScreen:
    def capture(self) -> bytes:
        return b"fake-png"


class StubA11y:
    def __init__(self, tree=None) -> None:
        self._tree = tree or {
            "role": "root",
            "title": "main",
            "children": [
                {"role": "button", "title": "Click me", "x": 100, "y": 200},
                {"role": "input", "label": "Search", "x": 150, "y": 250},
            ],
        }

    def snapshot(self) -> dict:
        return self._tree


class StubInject:
    def __init__(self) -> None:
        self.clicks: list[tuple] = []

    def click(self, x: int = 0, y: int = 0, button: str = "left") -> str:
        self.clicks.append((x, y, button))
        return "ok"


# ---- tests ----

async def test_gui_loop_uses_a11y_first(substrate: Substrate) -> None:
    bus = CapabilityBus()
    bus.register("ScreenCapture", "1.0.0", StubScreen(), trust_level="experimental")
    a11y = StubA11y()
    bus.register("A11yTree", "1.0.0", a11y, trust_level="experimental")
    inj = StubInject()
    bus.register("InputInject", "1.0.0", inj, trust_level="experimental")

    loop = GUIAgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    # shadow=False so it actually clicks
    result = await loop.run("click me", shadow=False)
    # First step finds the "Click me" element, clicks at (100,200)
    assert (100, 200, "left") in inj.clicks


async def test_gui_loop_shadow_mode_does_not_inject(substrate: Substrate) -> None:
    bus = CapabilityBus()
    bus.register("ScreenCapture", "1.0.0", StubScreen(), trust_level="experimental")
    bus.register("A11yTree", "1.0.0", StubA11y(), trust_level="experimental")
    inj = StubInject()
    bus.register("InputInject", "1.0.0", inj, trust_level="experimental")

    loop = GUIAgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    result = await loop.run("click me", shadow=True)
    assert inj.clicks == []
    assert any("PENDING" in n for n in result.notes)


async def test_gui_loop_finishes_when_nothing_matches(substrate: Substrate) -> None:
    bus = CapabilityBus()
    bus.register("ScreenCapture", "1.0.0", StubScreen(), trust_level="experimental")
    bus.register("A11yTree", "1.0.0", StubA11y(), trust_level="experimental")
    bus.register("InputInject", "1.0.0", StubInject(), trust_level="experimental")
    loop = GUIAgentLoop(substrate, bus, ActionValidator(), min_trust="experimental")
    result = await loop.run("nonexistent-element-xyz", shadow=False)
    # No a11y match → planner returns done
    assert result.done


@pytest.fixture
def gui_plugins_root(tmp_path: Path) -> Path:
    root = tmp_path / "plugins"
    root.mkdir()
    for name in ("screen-capture", "a11y-tree", "input-injection", "local-vlm"):
        shutil.copytree(PLUGINS / name, root / name)
    return root


async def test_gui_plugins_load(
    substrate: Substrate, gui_plugins_root: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(gui_plugins_root)
    caps = bus.list_capabilities()
    assert "ScreenCapture" in caps
    assert "A11yTree" in caps
    assert "InputInject" in caps
    assert "VisionModel" in caps


async def test_screen_capture_stub_returns_bytes(
    substrate: Substrate, gui_plugins_root: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(gui_plugins_root)
    sc = bus.get("ScreenCapture", min_trust="experimental")
    out = sc.capture()
    # Either real PNG bytes (if mss installed and host has display) or empty
    assert isinstance(out, bytes)


async def test_input_injection_stub_safe(
    substrate: Substrate, gui_plugins_root: Path
) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    ps = PluginSubstrate(substrate, api)
    await ps.discover_and_load(gui_plugins_root)
    inj = bus.get("InputInject", min_trust="experimental")
    out = inj.click(x=0, y=0)
    # Either "ok" (pynput) or "stub: ..."
    assert isinstance(out, str)
    assert out in ("ok",) or out.startswith("stub")
