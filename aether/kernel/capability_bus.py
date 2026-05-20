"""L2 — Capability bus.

Service discovery + version negotiation + trust filtering.

Rules:
    1. Plugins MUST NOT import each other directly. Cross-plugin calls
       go through `get()`.
    2. Multiple providers can register the same capability name with
       different versions and trust levels. Resolution picks the highest
       trust then the highest semver-compatible version.
    3. `unregister()` is allowed; hot-replace by re-registering the same
       (name, version) pair.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Iterable

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from aether.kernel.types import TrustLevel, trust_at_least


class CapabilityNotFound(LookupError):
    """No registered provider satisfies the (name, version_spec, min_trust) tuple."""


@dataclass(slots=True)
class Provider:
    name: str
    version: str
    trust_level: str  # one of TrustLevel values (str form)
    implementation: object
    provides: tuple[str, ...] = field(default_factory=tuple)
    plugin_name: str = ""  # which plugin registered this (for audit)


class CapabilityBus:
    """In-process registry of providers keyed by capability name."""

    def __init__(self) -> None:
        # name -> list[Provider] (insertion order; selection happens per-query)
        self._providers: dict[str, list[Provider]] = {}

    # -- registration ------------------------------------------------------

    def register(
        self,
        name: str,
        version: str,
        implementation: object,
        provides: Iterable[str] = (),
        *,
        trust_level: str = TrustLevel.EXPERIMENTAL.value,
        plugin_name: str = "",
    ) -> None:
        # Validate trust + version
        _ = TrustLevel(trust_level)  # raises ValueError if invalid
        try:
            Version(version)
        except InvalidVersion as e:
            raise ValueError(f"invalid version {version!r}: {e}") from e

        prov = Provider(
            name=name,
            version=version,
            trust_level=trust_level,
            implementation=implementation,
            provides=tuple(provides),
            plugin_name=plugin_name,
        )
        # Replace if same (name, version) already registered (hot-replace).
        bucket = self._providers.setdefault(name, [])
        for i, existing in enumerate(bucket):
            if existing.version == version:
                bucket[i] = prov
                return
        bucket.append(prov)

    def unregister(self, name: str, version: str | None = None) -> None:
        if name not in self._providers:
            return
        if version is None:
            del self._providers[name]
            return
        self._providers[name] = [
            p for p in self._providers[name] if p.version != version
        ]
        if not self._providers[name]:
            del self._providers[name]

    # -- resolution --------------------------------------------------------

    def get(
        self,
        name: str,
        version_spec: str = "*",
        min_trust: str = TrustLevel.EXPERIMENTAL.value,
    ) -> object:
        candidates = self._candidates(name, version_spec, min_trust)
        if not candidates:
            raise CapabilityNotFound(
                f"No provider matches name={name!r} version_spec={version_spec!r} "
                f"min_trust={min_trust!r}"
            )
        return self._select_best(candidates).implementation

    def get_provider(
        self,
        name: str,
        version_spec: str = "*",
        min_trust: str = TrustLevel.EXPERIMENTAL.value,
    ) -> Provider:
        candidates = self._candidates(name, version_spec, min_trust)
        if not candidates:
            raise CapabilityNotFound(
                f"No provider matches name={name!r} version_spec={version_spec!r} "
                f"min_trust={min_trust!r}"
            )
        return self._select_best(candidates)

    def _candidates(
        self, name: str, version_spec: str, min_trust: str
    ) -> list[Provider]:
        providers = self._providers.get(name, [])
        if not providers:
            return []

        spec = _parse_spec(version_spec)
        out: list[Provider] = []
        for p in providers:
            if not trust_at_least(p.trust_level, min_trust):
                continue
            if spec is not None and Version(p.version) not in spec:
                continue
            out.append(p)
        return out

    @staticmethod
    def _select_best(candidates: list[Provider]) -> Provider:
        # Highest trust then highest semver.
        return max(
            candidates,
            key=lambda p: (
                {"experimental": 0, "community_signed": 1, "official_verified": 2}[
                    p.trust_level
                ],
                Version(p.version),
            ),
        )

    # -- introspection -----------------------------------------------------

    def list_capabilities(self, pattern: str = "*") -> list[str]:
        return sorted(n for n in self._providers if fnmatch.fnmatch(n, pattern))

    def all_providers(self) -> list[Provider]:
        out: list[Provider] = []
        for bucket in self._providers.values():
            out.extend(bucket)
        return out


def _parse_spec(spec: str) -> SpecifierSet | None:
    """Parse a version_spec into a PEP 440 SpecifierSet, or None for wildcard."""
    spec = spec.strip()
    if spec in ("", "*"):
        return None
    # Translate npm-style "^1.0" into PEP 440 ">=1.0,<2.0".
    if spec.startswith("^"):
        try:
            base = Version(spec[1:])
        except InvalidVersion as e:
            raise ValueError(f"invalid caret spec {spec!r}") from e
        upper = f"{base.major + 1}.0.0"
        return SpecifierSet(f">={base},<{upper}")
    try:
        return SpecifierSet(spec)
    except InvalidSpecifier:
        # Treat bare versions as exact match.
        return SpecifierSet(f"=={spec}")
