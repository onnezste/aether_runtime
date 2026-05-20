"""L2 CapabilityBus tests — version negotiation + trust filtering."""
from __future__ import annotations

import pytest

from aether.kernel.capability_bus import CapabilityBus, CapabilityNotFound, Provider
from aether.kernel.types import TrustLevel


class StubModel:
    def __init__(self, tag: str) -> None:
        self.tag = tag


def test_register_and_get_basic() -> None:
    bus = CapabilityBus()
    m = StubModel("v1")
    bus.register("Model", "1.0.0", m, provides=["complete"], trust_level="experimental")
    impl = bus.get("Model", min_trust="experimental")
    assert impl is m


def test_get_missing_raises() -> None:
    bus = CapabilityBus()
    with pytest.raises(CapabilityNotFound):
        bus.get("Nope")


def test_picks_highest_trust_then_highest_version() -> None:
    bus = CapabilityBus()
    bus.register("M", "1.0.0", StubModel("a"), trust_level="experimental")
    bus.register("M", "1.1.0", StubModel("b"), trust_level="experimental")
    bus.register("M", "1.2.0", StubModel("c"), trust_level="community_signed")
    bus.register("M", "0.9.0", StubModel("d"), trust_level="official_verified")

    # min_trust=experimental → still picks highest trust (official_verified wins)
    best = bus.get("M", min_trust="experimental")
    assert isinstance(best, StubModel) and best.tag == "d"

    # Restrict to community_signed only — official_verified still beats it
    # because it qualifies for community_signed min_trust as well.
    best2 = bus.get("M", min_trust="community_signed")
    assert best2.tag == "d"

    # If we restrict to official_verified only, "d" is the only candidate.
    best3 = bus.get("M", min_trust="official_verified")
    assert best3.tag == "d"


def test_version_spec_caret() -> None:
    bus = CapabilityBus()
    bus.register("M", "1.0.0", StubModel("a"), trust_level="experimental")
    bus.register("M", "1.9.0", StubModel("b"), trust_level="experimental")
    bus.register("M", "2.0.0", StubModel("c"), trust_level="experimental")
    impl = bus.get("M", version_spec="^1.0", min_trust="experimental")
    assert impl.tag == "b"  # highest within [1.0, 2.0)


def test_version_spec_range() -> None:
    bus = CapabilityBus()
    bus.register("M", "1.0.0", StubModel("a"), trust_level="experimental")
    bus.register("M", "2.0.0", StubModel("b"), trust_level="experimental")
    bus.register("M", "3.0.0", StubModel("c"), trust_level="experimental")
    impl = bus.get("M", version_spec=">=2.0,<3.0", min_trust="experimental")
    assert impl.tag == "b"


def test_min_trust_filters_out_low_trust() -> None:
    bus = CapabilityBus()
    bus.register("M", "1.0.0", StubModel("low"), trust_level="experimental")
    # min_trust=official_verified excludes the only candidate
    with pytest.raises(CapabilityNotFound):
        bus.get("M", min_trust="official_verified")
    bus.register("M", "2.0.0", StubModel("high"), trust_level="official_verified")
    impl = bus.get("M", min_trust="official_verified")
    assert impl.tag == "high"


def test_hot_replace_same_version() -> None:
    bus = CapabilityBus()
    bus.register("M", "1.0.0", StubModel("a"), trust_level="experimental")
    bus.register("M", "1.0.0", StubModel("b"), trust_level="experimental")
    impl = bus.get("M", min_trust="experimental")
    assert impl.tag == "b"


def test_unregister() -> None:
    bus = CapabilityBus()
    bus.register("M", "1.0.0", StubModel("a"), trust_level="experimental")
    bus.unregister("M")
    with pytest.raises(CapabilityNotFound):
        bus.get("M", min_trust="experimental")


def test_list_capabilities_pattern() -> None:
    bus = CapabilityBus()
    bus.register("Model", "1.0.0", StubModel("m"), trust_level="experimental")
    bus.register("Memory", "1.0.0", StubModel("mem"), trust_level="experimental")
    bus.register("MessageChannel", "1.0.0", StubModel("mc"), trust_level="experimental")
    out = bus.list_capabilities("M*")
    assert set(out) == {"Model", "Memory", "MessageChannel"}
    out2 = bus.list_capabilities("Mem*")
    assert out2 == ["Memory"]


def test_register_rejects_bad_version() -> None:
    bus = CapabilityBus()
    with pytest.raises(ValueError):
        bus.register("X", "not.a.version", StubModel("x"), trust_level="experimental")


def test_register_rejects_bad_trust_level() -> None:
    bus = CapabilityBus()
    with pytest.raises(ValueError):
        bus.register("X", "1.0.0", StubModel("x"), trust_level="god_mode")
