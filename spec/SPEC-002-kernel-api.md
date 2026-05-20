# SPEC-002 · KernelAPI v1.0 (frozen)

**Status**: Frozen at v1.0
**Methods**: exactly 12 — no more, no fewer until major version bump.

Plugins running in-process see the kernel exclusively through `KernelAPI`.
This is the only stable surface area. Cross-plugin calls MUST go through
`get_capability()`; direct `import` of other plugin modules is forbidden.

## Method Signatures

```python
class KernelAPI:
    # === Capability registry (4) ===
    def register_capability(
        self,
        name: str,
        version: str,
        implementation: object,
        provides: list[str],
        *,
        trust_level: str = "experimental",
    ) -> None: ...

    def get_capability(
        self,
        name: str,
        version_spec: str = "*",
        min_trust: str = "official_verified",
    ) -> object: ...

    def list_capabilities(self, pattern: str = "*") -> list[str]: ...

    def unregister_capability(self, name: str) -> None: ...

    # === Events (2) ===
    async def emit(self, event_name: str, **payload) -> None: ...

    def on(self, event_name: str, handler: "Callable[..., Awaitable[None]]") -> None: ...

    # === Config & KV (3) ===
    def get_config(self, key: str, default: object = None) -> object: ...

    async def kv_get(self, key: str) -> bytes | None: ...

    async def kv_set(self, key: str, value: bytes) -> None: ...

    # === Observability (3) ===
    def log(self, level: str, msg: str, **fields) -> None: ...

    def audit(self, action: str, **fields) -> None: ...

    def acquire_budget(self, kind: str, amount: float) -> bool: ...
```

## Contracts

### `register_capability`
- `name` is the capability class (e.g. `Memory`, `Model`, `MessageChannel`).
- `version` is the semver of the implementation.
- `provides` lists the operation names the implementation honors.
- Multiple providers per name are allowed; resolution picks the highest
  trust-level then highest semver-compatible version.

### `get_capability`
- Returns the resolved implementation object.
- Raises `CapabilityNotFound` if no provider passes `version_spec` and `min_trust`.
- `version_spec` accepts PEP 440 / semver-style expressions: `*`, `^1.0`, `>=1.0,<2.0`.
- Trust ranking: `official_verified > community_signed > experimental`.

### `audit`
- MUST be called by every plugin before any side-effectful operation
  (network egress, filesystem write, subprocess spawn, message send).
- Writes to the `audit_log` SQLite table with WAL fsync.
- Failure to call `audit` MAY be flagged by static analysis in CI.

### `acquire_budget`
- Returns `True` if `amount` of `kind` (e.g. `usd_today`, `tokens_session`)
  is available; otherwise `False`. Atomic.

## Forbidden Patterns

- `from <other_plugin> import ...` — **prohibited**.
- Mutating `KernelAPI` attributes from plugin code — **prohibited**.
- Adding methods via inheritance / monkey-patching — **prohibited**.
- Calling `register_capability` after a plugin's `register()` lifecycle
  call has returned — **prohibited**.

## Method Surface Test

The L2 test suite asserts:
```python
public_methods = [
    m for m in dir(KernelAPI)
    if callable(getattr(KernelAPI, m)) and not m.startswith("_")
]
assert len(public_methods) == 12, f"KernelAPI must expose exactly 12, found {len(public_methods)}"
```
