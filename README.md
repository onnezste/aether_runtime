# Project Aether

> Microkernel AI Agent platform. Local-first, Plugin-everything, audited
> capability registry. Reference implementation in Python.

This is the working tree for the Aether kernel, the first batch of
plugins, the registry stub, and the SPEC documents that the whole
ecosystem is supposed to align against. See
`Project_Aether_项目开发计划书_v2.pdf` for the 49-page design book and
`CLAUDE.md` for the implementation-time red lines.

## Status (2026-05-20)

| Phase | Goal | Done? |
|---|---|---|
| 0  | SPEC-001~004 + plugin.schema.json | ✅ |
| 1  | 6-layer kernel MVP + ollama + Telegram channel | ✅ |
| 2  | GUI agent loop + 5 GUI plugins + registry stub | ✅ |
| 3  | Registry MVP audit pipeline + 50 official plugins | — pending |
| 4  | Community + governance | — pending |
| 5  | v1.0 API stability commitment | — pending |

The kernel is 2,200 lines of Python across the six layers; 85 tests
green. Phase 0+1+2 deliverables ship in this tree.

## Layout

```
aether/                      # the 6-layer kernel (~2,200 lines)
└── kernel/
    ├── substrate.py         # L0  asyncio + aiosqlite WAL + crypto
    ├── plugin_substrate.py  # L1  discovery + verify + load + lifecycle
    ├── capability_bus.py    # L2  semver + trust resolution
    ├── session_runtime.py   # L3  per-session lanes + crash recovery
    ├── agent_loop.py        # L4  text agent loop
    ├── gui_agent_loop.py    # L4  GUI variant (perceive-act loop)
    ├── policy_guard.py      # cross-cut: ActionValidator + budget + audit
    ├── kernel_api.py        # cross-cut: the 12-method plugin API
    ├── mcp_client.py        # stdio JSON-RPC client for OOP plugins
    ├── sandbox.py           # nsjail / sandbox-exec wrappers
    ├── security.py          # hardcoded REGISTRY_PUBLIC_KEY + Ed25519
    └── manifest.py          # plugin.yaml jsonschema validator

plugins/                     # 11 bundled plugins, all experimental
├── ollama-model/            # IP  - local LLM via Ollama HTTP
├── sqlite-memory/           # IP  - 3-tier memory (working/daily/MEMORY.md)
├── cron-trigger/            # IP  - interval scheduler
├── skill-loader/            # IP  - discover SKILL.md + inject into prompts
├── filesystem-mcp/          # OOP - file ops over MCP
├── telegram-channel/        # OOP - Telegram bot polling + sendMessage
├── screen-capture/          # IP  - mss-backed screenshot
├── a11y-tree/               # IP  - macOS AXUIElement / Windows UIA
├── input-injection/         # IP  - pynput mouse + keyboard
├── browser-control/         # IP  - Playwright DOM automation
└── local-vlm/               # IP  - Qwen2.5-VL via Ollama

examples/
└── skills/                  # ready-to-use SKILL.md files
    ├── concise-replies/
    ├── code-review/
    └── safe-shell/

registry/                    # Registry MVP stub (FastAPI + index.json)
├── api/main.py
├── data/index.json
└── audit_cli.py             # `aether-audit` style static checks

spec/                        # Frozen interfaces
├── SPEC-001-plugin-schema.md
├── SPEC-002-kernel-api.md
├── SPEC-003-registry-api.md
├── SPEC-004-signing.md
└── schemas/plugin.schema.json

docs/                        # architecture / gui-agent / edge-deployment
examples/                    # local-qa / telegram-demo / gui-gmail
tests/                       # 85 tests, ~16 s
```

## Quickstart

```bash
uv sync
uv pip install pytest pytest-asyncio   # for tests

# Run the test suite
.venv/bin/pytest tests/

# Boot the kernel and ask a question (requires Ollama running)
.venv/bin/python -m aether run --message "Hello" --session demo

# List what's loaded
.venv/bin/python -m aether list-plugins
.venv/bin/python -m aether list-capabilities

# Tail the audit log
.venv/bin/python -m aether audit-tail -n 20

# Boot the Registry API stub
.venv/bin/uvicorn registry.api.main:app --port 8000

# Expose Aether as an MCP server (so Claude Desktop / Cursor can connect)
.venv/bin/python -m aether mcp-server
```

## Connecting Claude Desktop (or any MCP client)

```jsonc
// claude_desktop_config.json
{
  "mcpServers": {
    "aether": {
      "command": "/abs/path/aether_runtime_skeleton/.venv/bin/python",
      "args": ["-m", "aether", "mcp-server"],
      "env": {"AETHER_DATA_DIR": "/abs/path/aether_runtime_skeleton/.aether-state"}
    }
  }
}
```

Tools the external client will see: `chat`, `list_capabilities`,
`list_plugins`, `list_skills`, `run_skill`, `recall`, `audit_tail`.

## Extras

```bash
.venv/bin/uv pip install '.[gui]'        # mss + pynput + playwright + pyobjc
.venv/bin/uv pip install '.[telegram]'   # python-telegram-bot (optional;
                                         # the bundled telegram-channel uses
                                         # urllib instead)
```

## Why this design

* **Microkernel** — kernel is <2,500 lines; every capability is a plugin.
* **Crash-only** — no graceful shutdown anywhere. All durable state in
  SQLite WAL. Crash recovery is the normal startup path.
* **Capability bus** — plugins never import each other. They resolve
  named capabilities through the bus and get whichever provider has the
  highest trust + semver match.
* **Audited Registry** — Ed25519 signatures pinned to a compile-time
  public key. Experimental plugins skip the check (development mode);
  production builds re-key.
* **MCP for out-of-process** — speak the protocol Anthropic already
  shipped; instantly compatible with 3,000+ MCP servers in the wild.

For the full rationale read the PDF and `CLAUDE.md`.

## Red lines (never relax)

1. No graceful shutdown methods (crash-only)
2. No cross-plugin `import` (use `get_capability`)
3. `KernelAPI` stays at exactly 12 methods until a major bump
4. `REGISTRY_PUBLIC_KEY` stays hardcoded in `security.py`
5. Kernel total LoC stays under 5,000

## License

Code: Apache-2.0. Specifications: CC BY 4.0.
