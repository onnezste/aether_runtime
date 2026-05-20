"""KernelAPI tests — frozen 12-method surface + policy guard interplay."""
from __future__ import annotations

import inspect
import pytest

from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.policy_guard import BudgetTracker
from aether.kernel.substrate import Substrate


EXPECTED_METHODS: set[str] = {
    "register_capability",
    "get_capability",
    "list_capabilities",
    "unregister_capability",
    "emit",
    "on",
    "get_config",
    "kv_get",
    "kv_set",
    "log",
    "audit",
    "acquire_budget",
}


def test_exactly_twelve_public_methods() -> None:
    """SPEC-002 RED LINE: KernelAPI exposes exactly 12 public methods."""
    public = {
        name
        for name, val in inspect.getmembers(KernelAPI, predicate=inspect.isfunction)
        if not name.startswith("_")
    }
    assert public == EXPECTED_METHODS, (
        f"KernelAPI public surface drifted from SPEC-002. "
        f"Extra: {public - EXPECTED_METHODS}. "
        f"Missing: {EXPECTED_METHODS - public}."
    )
    assert len(public) == 12


async def test_register_and_get_via_api(substrate: Substrate) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    impl = object()
    api._set_current_plugin("p1")
    api.register_capability("Foo", "1.0.0", impl, ["x"], trust_level="experimental")
    got = api.get_capability("Foo", min_trust="experimental")
    assert got is impl


async def test_list_capabilities(substrate: Substrate) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    api._set_current_plugin("p")
    api.register_capability("Memory", "1.0.0", object(), [], trust_level="experimental")
    api.register_capability("Model", "1.0.0", object(), [], trust_level="experimental")
    listed = api.list_capabilities()
    assert set(listed) == {"Memory", "Model"}


async def test_events_emit_and_on(substrate: Substrate) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    received: list[dict] = []

    async def handler(**payload):
        received.append(payload)

    api.on("test.event", handler)
    await api.emit("test.event", x=1, y="hi")
    assert received == [{"x": 1, "y": "hi"}]


async def test_get_config(substrate: Substrate) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate), config={"timeout": 30})
    assert api.get_config("timeout") == 30
    assert api.get_config("missing", default="d") == "d"


async def test_kv_scoping(substrate: Substrate) -> None:
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    api._set_current_plugin("plug-a")
    await api.kv_set("k", b"a")
    api._set_current_plugin("plug-b")
    await api.kv_set("k", b"b")

    api._set_current_plugin("plug-a")
    assert await api.kv_get("k") == b"a"
    api._set_current_plugin("plug-b")
    assert await api.kv_get("k") == b"b"


async def test_audit_writes_via_api(substrate: Substrate) -> None:
    import asyncio
    bus = CapabilityBus()
    api = KernelAPI(substrate, bus, BudgetTracker(substrate))
    api._set_current_plugin("auditor")
    api.audit("send_message", to="abc")
    # audit is fire-and-forget; let the loop run a tick
    await asyncio.sleep(0.01)
    rows = await substrate.audit_tail()
    assert any(r["action"] == "send_message" and r["plugin"] == "auditor" for r in rows)


async def test_acquire_budget_within_cap(substrate: Substrate) -> None:
    bus = CapabilityBus()
    budget = BudgetTracker(substrate, caps={"usd_cloud_model": 1.0})
    api = KernelAPI(substrate, bus, budget)
    assert api.acquire_budget("usd_cloud_model", 0.3) is True
    assert api.acquire_budget("usd_cloud_model", 0.3) is True
    assert api.acquire_budget("usd_cloud_model", 0.5) is False  # 0.3+0.3+0.5 > 1.0
