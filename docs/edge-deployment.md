# Edge deployment blueprint

Aether is designed to run on devices much smaller than a phone. The
kernel as currently shipped is pure Python; a future C/Rust port (§9.1)
will be needed for MCU class devices. This document describes the
intended deployment tiers and what we currently support.

## Tiers

| Tier | Hardware            | RAM     | Aether form                       | Status |
|------|---------------------|---------|-----------------------------------|--------|
| MCU  | ESP32-S3 / RP2040   | 512 KB  | C kernel, all inference via cloud | planned |
| SBC- | Raspberry Pi Zero   | 512 MB  | full Python kernel, cloud model   | works in theory |
| SBC  | Raspberry Pi 4      | 2-8 GB  | full kernel + small local model   | tested  |
| SBC+ | Jetson Orin Nano    | 8-32 GB | full deployment, Qwen 7B local    | tested  |
| Host | desktop / server    | 16+ GB  | full deployment, any model        | primary |

## What the current kernel needs

* Python 3.11+
* aiosqlite, pynacl, structlog, jsonschema, httpx, pydantic, pyyaml — ~30 MB
* Optionally MCP SDK / Playwright / pyobjc

Cold-start on a Raspberry Pi 4 is ~1.5 s (mostly Python import time).
Steady-state idle memory is ~45 MB with the bundled plugins minus the
ollama model (which runs in its own process).

## Deployment patterns

### A — Single device (host)

Run `aether serve` as a systemd unit or launchd job. The trigger
plugins (cron-trigger, telegram-channel) keep the process alive.
SQLite WAL is on local disk; backups are copy-on-write of the data dir.

### B — Edge device + remote model (split brain)

The cheap device runs `aether serve` with minimal plugins; the
ollama-model plugin's base URL is set to a beefier machine on the LAN:

```bash
AETHER_DATA_DIR=/var/lib/aether \
OLLAMA_BASE_URL=http://192.168.1.10:11434 \
aether serve
```

### C — MCU (future)

Targeted by the C/Rust port. The Python kernel is the *reference
implementation*; the manifest schema and Registry API are what edge
devices implement against. A 50-KB MCU kernel won't run our Python at
all — it'll bring its own implementation of the same `plugin.yaml`
contract.

## Memory limits (from `resources.memory_mb_idle`)

The manifest's `resources.memory_mb_idle` is what edge variants use to
auto-reject plugins. On an ESP32, anything > 500 KB idle is
unsupportable; on a Pi Zero, anything > 200 MB.

## What we deliberately give up at the edge

* GUI capabilities (no display) — `gui_agent_loop` is desktop-only
* Browser-control (Playwright is 300 MB+) — replace with HTTP-only tools
* Local VLM — depends on tier; Pi Zero cloud-only, Pi 4 small VLM

## Verifying a target device

```bash
.venv/bin/python -m aether list-plugins
.venv/bin/python -m aether list-capabilities
.venv/bin/python -m aether run --message "hello" --session smoke
```

If all three return non-empty results without errors, the device is
serviceable as an Aether host.
