#!/usr/bin/env python3
"""Generate a development Ed25519 keypair.

Writes:
  - <repo>/aether/kernel/security.py            (public key patched in)
  - ~/.aether/dev_keys/private.key              (private key, 0o600)
  - ~/.aether/dev_keys/public.key.hex           (public key as hex, 0o644)

The private key is for signing plugin manifests during development.
Production kernels replace `REGISTRY_PUBLIC_KEY` via the release pipeline.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from nacl.signing import SigningKey


def main() -> int:
    home = Path.home() / ".aether" / "dev_keys"
    home.mkdir(parents=True, exist_ok=True)

    sk = SigningKey.generate()
    pk = sk.verify_key

    priv_path = home / "private.key"
    priv_path.write_bytes(bytes(sk))
    os.chmod(priv_path, 0o600)

    pub_hex = bytes(pk).hex()
    (home / "public.key.hex").write_text(pub_hex + "\n")

    repo = Path(__file__).resolve().parents[1]
    sec_path = repo / "aether" / "kernel" / "security.py"
    txt = sec_path.read_text()
    new_txt, n = re.subn(
        r'REGISTRY_PUBLIC_KEY: bytes = bytes\.fromhex\(\n    "[0-9a-f]+"\n\)',
        f'REGISTRY_PUBLIC_KEY: bytes = bytes.fromhex(\n    "{pub_hex}"\n)',
        txt,
        count=1,
    )
    if n != 1:
        print(
            "ERROR: could not patch REGISTRY_PUBLIC_KEY in security.py",
            file=sys.stderr,
        )
        return 2
    sec_path.write_text(new_txt)

    print(f"Generated dev keypair.\n  public key: {pub_hex}\n  private key: {priv_path}")
    print("REGISTRY_PUBLIC_KEY patched into aether/kernel/security.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
