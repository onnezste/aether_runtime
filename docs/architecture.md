# Aether — 6-layer microkernel architecture

```
┌───────────────────────────────────────────────────────────────┐
│ L4  agent_loop.py  /  gui_agent_loop.py                       │
│       intake → context → inference → tool_call →              │
│       streaming → persisting → audit                          │
├───────────────────────────────────────────────────────────────┤
│ L3  session_runtime.py                                        │
│       one asyncio.Queue per session_id (strict serial),       │
│       crash-recoverable via session_checkpoints                │
├───────────────────────────────────────────────────────────────┤
│ L2  capability_bus.py                                         │
│       name → [Provider(version, trust, impl, …)]              │
│       semver negotiation + trust ranking                       │
├───────────────────────────────────────────────────────────────┤
│ L1  plugin_substrate.py                                       │
│       discover plugin.yaml → jsonschema → Ed25519 verify →    │
│       platform filter → dep topo → sys.modules isolated load   │
│       (in-process) OR subprocess + MCP handshake (OOP)         │
├───────────────────────────────────────────────────────────────┤
│ L0  substrate.py                                              │
│       aiosqlite WAL  •  HTTP  •  subprocess  •  Ed25519       │
│       structlog  •  monotonic clock                             │
└───────────────────────────────────────────────────────────────┘

Crosscut: policy_guard.py  (ActionValidator + BudgetTracker + audit hooks)
Crosscut: kernel_api.py     (the 12-method plugin-facing API)
```

## Call direction rule

Upper layers may only call lower ones. **A lower layer never calls upward.**
Plugins call into the kernel only through the 12 `KernelAPI` methods.
Cross-plugin calls go through `get_capability(…)` on the bus.

## Crash-only design (§3.5)

* No graceful `shutdown()` methods anywhere.
* Every durable state mutation is committed via `aiosqlite` (WAL +
  `synchronous=NORMAL` per-statement fsync).
* On restart, `SessionRuntime.restore_from_checkpoint()` re-enqueues
  unprocessed events into their lanes. The recovery path is the same
  as the normal startup path — exercising it on every boot prevents
  it from rotting.
* The CLI uses `os._exit(code)` after `asyncio.run` so non-daemon
  worker threads (e.g. aiosqlite's) don't block process exit.

## In-process vs out-of-process (§4.3)

| Plugin           | Type | Reason |
|------------------|------|--------|
| ollama-model     | IP   | hot path inference, trusted core |
| sqlite-memory    | IP   | every turn touches it |
| cron-trigger     | IP   | event emitter; needs the kernel loop |
| filesystem-mcp   | OOP  | third-party-ish, gets to dispatch fs writes |
| telegram-channel | OOP  | third-party-ish, polls remote service |
| screen-capture   | IP   | needs OS APIs; latency-sensitive |
| a11y-tree        | IP   | needs OS APIs; latency-sensitive |
| input-injection  | IP   | needs OS APIs; sub-100 ms responsiveness |
| browser-control  | IP   | Playwright is heavy but needs OS access |
| local-vlm        | IP   | calls local Ollama; same trust as ollama-model |

## Plugin lifecycle

```
discovered → verified (manifest + signature)
           → loaded (importlib OR subprocess)
           → started (registered capabilities)
           → running ↔ degraded
           → stopped (crash) → unloaded
```

The `degraded` state is reserved for OOP plugins whose subprocess died
but where the kernel has a watchdog to re-spawn.

## Audit trail

Every side-effectful operation must call `kernel.audit(action, **fields)`.
Calls are written to `audit_log` (SQLite) with the originating plugin
name (auto-attributed via per-plugin `KernelAPI` views). The CLI
`aether audit-tail -n N` dumps the last N events.

## Frozen surfaces

| Surface | Where | Version |
|---|---|---|
| `KernelAPI` (12 methods) | aether/kernel/kernel_api.py | locked at 1.0 (test enforces method count) |
| `plugin.yaml` schema | spec/schemas/plugin.schema.json | `schema_version: 1` |
| MCP stdio JSON-RPC | aether/kernel/mcp_client.py | `protocolVersion: 2024-11-05` |
| Registry REST API | spec/SPEC-003-registry-api.md | `/v1/*` |
