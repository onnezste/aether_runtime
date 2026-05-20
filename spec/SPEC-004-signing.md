# SPEC-004 · Signing & Trust Chain

## Scheme

Ed25519 (RFC 8032). Implementation provided by `PyNaCl` (libsodium).
Public keys are 32 bytes, encoded as hex with prefix `ed25519:`.

## Two-Layer Signature

```
plugin.yaml  →  SHA-256
                  ↓
        author private key
                  ↓
       signature.author.sig
                  ↓ (audit pipeline)
        Registry private key
                  ↓
       signature.registry.sig
```

The combined `signature.sig` file contains author + registry signatures
back-to-back (64 + 64 bytes).

## Hardcoded Public Key

The Registry's public key is **compiled into the kernel binary**, not read
from configuration. This is the project's most sensitive 32 bytes.

```python
# aether/kernel/security.py
REGISTRY_PUBLIC_KEY: bytes = bytes.fromhex(
    "<32-byte hex>"
)
```

Rotating this key requires a kernel release. Mirror Registries cannot
sign for the canonical key holder.

## Trust Levels

| Level | Audit | UX | Token |
|---|---|---|---|
| `official_verified` | Code review + sandbox replay + maintainer ID check | Auto-installable by agent | Gold badge |
| `community_signed` | Author signed + automated scan only | User confirms before install | Blue badge |
| `experimental` | Signature optional | Lab mode only, no auto-install | Gray badge |

Agents asked to "auto-install X" default to `official_verified` filter.

## Verification Order (L1)

For every discovered plugin:

1. Parse `plugin.yaml`. Reject on schema violation.
2. If `audit.level == "experimental"`: **skip** signature; proceed to load.
3. Else: read `signature.sig`. Verify against `REGISTRY_PUBLIC_KEY`.
4. On verify failure: log, set state to `unloaded`, do **not** import.
5. On success: continue to dependency resolution.

## Key Management

| Phase | Storage |
|---|---|
| `v0.x` | Offline laptop, GPG-encrypted file, manual signing CLI |
| `v1.0+` | YubiHSM2 or CloudHSM |
| `v2.0+` | k-of-n threshold (FROST or similar) |

## Compromise Response

If `REGISTRY_PRIVATE_KEY` is suspected compromised:

1. Stop all signing operations immediately.
2. Generate new keypair (out of band).
3. Kernel release with new `REGISTRY_PUBLIC_KEY` (breaking).
4. Re-sign every `official_verified` plugin under new key.
5. Old kernels installed in the wild remain pinned to old key — communicate
   urgent upgrade.

## Dev Keypair

For development the project ships with a single dev keypair generated
on first `aether-gen-dev-key` invocation. Its public key is hardcoded
in `security.py`. **Never trust a binary built with the dev key for
production deployments.**
