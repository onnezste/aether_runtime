# SPEC-003 · Registry HTTP API v1.0

**Base URL**: `https://registry.aether.io/v1` (production)
**Local development**: `http://localhost:8000/v1`

The Registry serves three jobs: distribute audited plugins, sign release
manifests, and expose machine-readable capability metadata for AI consumers.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/plugins` | List plugins (filterable) |
| GET | `/v1/plugins/{name}` | Plugin metadata (latest) |
| GET | `/v1/plugins/{name}/{version}` | Specific version metadata |
| GET | `/v1/plugins/{name}/{version}/download` | Download signed archive |
| POST | `/v1/query` | AI natural-language query |
| POST | `/v1/incidents` | Report a problem |
| GET | `/v1/audits/{name}/{version}` | Full review log |
| POST | `/v1/maintainers/submit` | Submit new plugin |

## `GET /v1/plugins`

Query parameters:
- `trust_level=official_verified|community_signed|experimental`
- `platform=linux-arm64`
- `capability_class=model|channel|...`
- `page`, `page_size`

Response:
```json
{
  "items": [{ "name": "telegram-channel", "version": "1.2.0", ... }],
  "total": 42,
  "page": 1
}
```

## `POST /v1/query`

```json
{
  "intent": "send a Telegram message from my agent",
  "context": {
    "platform": "linux-arm64",
    "available_memory_mb": 512,
    "trust_threshold": "official_verified"
  }
}
```

Response:
```json
{
  "matches": [{
    "name": "telegram-channel",
    "version": "1.2.0",
    "relevance_score": 0.95,
    "explanation": "Direct match: MessageChannel for Telegram",
    "manifest": { ... full plugin.yaml ... },
    "install_command": "aether install telegram-channel"
  }]
}
```

Matching is done by embedding `intent` and the `plugin.yaml > intent`
fields with a local model, then re-ranking by trust, platform, and
resource fit.

## `POST /v1/incidents`

```json
{
  "plugin": "some-plugin",
  "version": "1.0.0",
  "category": "malicious_behavior|crash|excess_resource|other",
  "description": "...",
  "reporter_signature": "ed25519:..."
}
```

Triggers an automatic review and may lower trust level pending audit.

## `POST /v1/maintainers/submit`

Multipart upload:
- `manifest`: plugin.yaml (UTF-8)
- `signature`: signature.sig (binary)
- `tarball`: source archive

Returns submission ID. Audit pipeline runs asynchronously.

## Sign-and-fetch Flow

1. Client `GET /v1/plugins/{name}/{version}/download` → receives tarball + detached `signature.sig`
2. Local kernel L1 verifies signature against hardcoded `REGISTRY_PUBLIC_KEY`
3. Untar into `~/.aether/plugins/<type>/<name>/`
4. Discovery on next kernel start (or hot reload via `aether install`)

## Mirror & Self-Hosting

The API is fully open. Anyone can mirror by polling `GET /v1/plugins?page=*`
and storing tarballs. Self-hosted Registries can use a different
`REGISTRY_PUBLIC_KEY` (requires kernel rebuild).
