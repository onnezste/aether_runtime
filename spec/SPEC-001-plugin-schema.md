# SPEC-001 · Plugin Manifest Schema (plugin.yaml) v1.0

**Status**: Stable
**Schema version**: 1
**Authoritative JSON Schema**: [schemas/plugin.schema.json](schemas/plugin.schema.json)

Every Aether plugin (in-process, out-of-process, or data) MUST ship a
`plugin.yaml` at its root. This is the single contract between the kernel,
the Registry, and human/AI consumers.

## 1. File Location

```
<plugin-dir>/
├── plugin.yaml         # required
├── signature.sig       # required unless audit.level == "experimental"
├── src/                # source (in-process) OR module (out-of-process)
├── README.md           # optional but strongly recommended
└── ...
```

## 2. Required Top-Level Fields

| Field | Type | Notes |
|---|---|---|
| `name` | string (kebab-case) | globally unique, `^[a-z][a-z0-9-]{1,63}$` |
| `version` | string (semver) | `^\d+\.\d+\.\d+(?:-[\w.]+)?$` |
| `schema_version` | integer | currently `1` |
| `maintainer.name` | string | |
| `maintainer.public_key` | string | `ed25519:<hex>` |
| `license` | SPDX expr | e.g. `Apache-2.0`, `MIT` |
| `plugin_type` | enum | `in-process` \| `out-of-process` \| `data` |
| `capability_class` | enum | `model` \| `channel` \| `trigger` \| `mcp-server` \| `os-capability` \| `memory` \| `orchestration` \| `router` \| `skill` \| `client` |
| `intent.primary` | string | one-line natural-language description for AI consumers |
| `keywords` | array<string> | |
| `provides` | array<capability-spec> | format `Name:Major.Minor` |
| `audit.level` | enum | `official_verified` \| `community_signed` \| `experimental` |

## 3. Optional Top-Level Fields

| Field | Type | Default |
|---|---|---|
| `maintainer.email` | string | — |
| `intent.secondary` | array<string> | `[]` |
| `requires` | array<capability-spec> | `[]` |
| `side_effects.network.outbound` | array<host:port> | `[]` |
| `side_effects.network.inbound` | array<host:port> | `[]` |
| `side_effects.filesystem.read` | array<path-template> | `[]` |
| `side_effects.filesystem.write` | array<path-template> | `[]` |
| `side_effects.secrets.read` | array<secret-name> | `[]` |
| `side_effects.os.screen_read` | bool | `false` |
| `side_effects.os.input_injection` | bool | `false` |
| `side_effects.os.subprocess` | array<string> | `[]` |
| `resources.memory_mb_idle` | integer | — |
| `resources.memory_mb_active` | integer | — |
| `resources.cold_start_ms` | integer | — |
| `resources.cpu_cores_required` | number | — |
| `resources.storage_mb` | integer | — |
| `platforms.supported` | array<platform> | required |
| `platforms.unsupported` | array<platform> | `[]` |
| `entry.type` | enum | `stdio` \| `http-mcp` \| `sse` (OOP only) |
| `entry.command` | array<string> | OOP only |
| `entry.env_required` | array<env-name> | `[]` |
| `dependencies.python` | string (PEP 440) | — |
| `dependencies.python_packages` | array<string> | `[]` |

## 4. Capability Spec Format

`<PascalCaseName>:<MajorMinor>`, e.g. `Memory:1.0`, `MessageChannel:1.0`,
`Model:1.0`. The bus matches by name and uses semver compatibility
on the version.

## 5. Path Templates

The following placeholders MAY be used in `side_effects.filesystem.read|write`:

- `${PLUGIN_DIR}` — directory of the plugin
- `${DATA_DIR}` — `~/.aether/data/<plugin-name>/`
- `${HOME}` — user home

## 6. Platforms

Recognized identifiers: `linux-x64`, `linux-arm64`, `macos-x64`,
`macos-arm64`, `windows-x64`, `android`, `ios`, `browser`, `esp32`.

## 7. Audit Block

```yaml
audit:
  level: official_verified         # required
  audited_at: "2026-05-01T00:00:00Z"
  auditor_signature: "ed25519:..."
  review_url: "https://registry.aether.io/audits/..."
  community_score: 4.7              # 0-5
  install_count: 38421
  reported_incidents: 0
```

The audit block is filled in by the Registry. Authors submit with
`audit.level: experimental` and empty other fields.

## 8. Validation Process

1. Kernel L1 reads `plugin.yaml`
2. jsonschema validation against `plugin.schema.json`
3. Ed25519 signature verification against `signature.sig` using the
   hardcoded `REGISTRY_PUBLIC_KEY` (skipped when `audit.level == "experimental"`)
4. Platform support check vs current runtime
5. Dependency topological sort vs other discovered plugins
6. Load via `importlib` (in-process) or subprocess + MCP handshake (OOP)

## 9. Example (Out-of-Process Channel)

See `plugins/telegram-channel/plugin.yaml` for a complete real-world example.

## 10. Versioning of This Schema

Backward-incompatible changes require incrementing `schema_version`. The
kernel MUST be able to load `schema_version <= max_supported`. A 6-month
deprecation window is required for any field removal.
