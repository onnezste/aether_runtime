"""KernelAPI - the 12-method surface exposed to in-process plugins.

SPEC-002 / CLAUDE.md §7 RED LINE:
    The public method count is FROZEN at 12. Adding a method requires
    a major version bump. This is enforced by tests/test_kernel_api.py.

Each plugin gets its OWN KernelAPI instance bound to its plugin name,
all sharing the same underlying Substrate / CapabilityBus / BudgetTracker
/ event subscription map / config dict. This lets `log` and `audit`
accurately attribute calls to the originating plugin without mutating
a shared `current_plugin` variable across async contexts.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, Awaitable, Callable

from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.policy_guard import BudgetTracker
from aether.kernel.substrate import Substrate
from aether.kernel.types import TrustLevel


EventHandler = Callable[..., Awaitable[None]]


class _KernelShared:
    """Shared state across all per-plugin KernelAPI views."""

    def __init__(
        self,
        substrate: Substrate,
        bus: CapabilityBus,
        budget: BudgetTracker,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.sub = substrate
        self.bus = bus
        self.budget = budget
        self.config: dict[str, Any] = dict(config or {})
        self.subs: dict[str, list[EventHandler]] = defaultdict(list)


class KernelAPI:
    """Per-plugin facade. Plugins receive one of these in their register()."""

    def __init__(
        self,
        substrate: Substrate,
        bus: CapabilityBus,
        budget: BudgetTracker,
        *,
        config: dict[str, Any] | None = None,
        shared: _KernelShared | None = None,
        plugin_name: str = "",
    ) -> None:
        self._shared = shared or _KernelShared(substrate, bus, budget, config)
        # The plugin name bound to this view. "" means "kernel-internal".
        self._current_plugin: str = plugin_name

    # Convenience accessors used elsewhere in the kernel.

    @property
    def _sub(self) -> Substrate:
        return self._shared.sub

    @property
    def _bus(self) -> CapabilityBus:
        return self._shared.bus

    @property
    def _budget(self) -> BudgetTracker:
        return self._shared.budget

    @property
    def _config(self) -> dict[str, Any]:
        return self._shared.config

    @property
    def _subs(self) -> dict[str, list[EventHandler]]:
        return self._shared.subs

    def _for_plugin(self, name: str) -> "KernelAPI":
        """Return a sibling view bound to a different plugin name.

        Underscored to preserve the 12-method public surface (SPEC-002).
        """
        return KernelAPI(
            self._shared.sub,
            self._shared.bus,
            self._shared.budget,
            shared=self._shared,
            plugin_name=name,
        )

    # internal helper used by L1 ----------------------------------------

    def _set_current_plugin(self, name: str) -> None:
        self._current_plugin = name

    # ------------------------------------------------------------------ #
    # 1-4  Capability registry
    # ------------------------------------------------------------------ #

    def register_capability(
        self,
        name: str,
        version: str,
        implementation: object,
        provides: list[str],
        *,
        trust_level: str = TrustLevel.EXPERIMENTAL.value,
    ) -> None:
        self._bus.register(
            name,
            version,
            implementation,
            provides=provides,
            trust_level=trust_level,
            plugin_name=self._current_plugin,
        )

    def get_capability(
        self,
        name: str,
        version_spec: str = "*",
        min_trust: str = TrustLevel.OFFICIAL_VERIFIED.value,
    ) -> object:
        return self._bus.get(name, version_spec=version_spec, min_trust=min_trust)

    def list_capabilities(self, pattern: str = "*") -> list[str]:
        return self._bus.list_capabilities(pattern)

    def unregister_capability(self, name: str) -> None:
        self._bus.unregister(name)

    # ------------------------------------------------------------------ #
    # 5-6  Events
    # ------------------------------------------------------------------ #

    async def emit(self, event_name: str, **payload: Any) -> None:
        handlers = list(self._subs.get(event_name, ()))
        if not handlers:
            return
        await asyncio.gather(
            *(h(**payload) for h in handlers),
            return_exceptions=True,
        )

    def on(self, event_name: str, handler: EventHandler) -> None:
        self._subs[event_name].append(handler)

    # ------------------------------------------------------------------ #
    # 7-9  Config & KV
    # ------------------------------------------------------------------ #

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._config.get(key, default)

    async def kv_get(self, key: str) -> bytes | None:
        return await self._sub.kv_get(self._scope(key))

    async def kv_set(self, key: str, value: bytes) -> None:
        await self._sub.kv_set(self._scope(key), value)

    # ------------------------------------------------------------------ #
    # 10-12  Observability + budget
    # ------------------------------------------------------------------ #

    def log(self, level: str, msg: str, **fields: Any) -> None:
        self._sub.log(level, msg, plugin=self._current_plugin, **fields)

    def audit(self, action: str, **fields: Any) -> None:
        # Fire-and-forget; substrate.audit is async but kernel API exposes a
        # sync convenience. We schedule it on the running loop so plugins
        # don't have to await every audit call from their hot path.
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._sub.audit(self._current_plugin, action, fields))
        except RuntimeError:
            # No running loop (e.g. unit tests doing dry init): run sync.
            asyncio.run(self._sub.audit(self._current_plugin, action, fields))

    def acquire_budget(self, kind: str, amount: float) -> bool:
        """Synchronous budget gate.

        Backed by a short-lived sqlite3 connection so it's safe to call
        from within a running asyncio loop.
        """
        return self._budget.acquire_sync(kind, amount)

    # ------------------------------------------------------------------ #
    # private helpers
    # ------------------------------------------------------------------ #

    def _scope(self, key: str) -> str:
        """KV keys are scoped per-plugin to keep namespaces clean."""
        plugin = self._current_plugin or "anonymous"
        return f"plugin:{plugin}:{key}"
