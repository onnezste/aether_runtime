#!/usr/bin/env python3
"""Sign a plugin's plugin.yaml with the dev private key.

Usage: python scripts/sign_plugin.py <plugin_dir>

Writes <plugin_dir>/signature.sig as raw 64-byte Ed25519 signature.
"""
from __future__ import annotations

import sys
from pathlib import Path

from nacl.signing import SigningKey


def main(plugin_dir: Path) -> int:
    yaml_path = plugin_dir / "plugin.yaml"
    if not yaml_path.is_file():
        print(f"plugin.yaml not found in {plugin_dir}", file=sys.stderr)
        return 1
    priv_path = Path.home() / ".aether" / "dev_keys" / "private.key"
    if not priv_path.is_file():
        print(
            "Dev private key not found. Run scripts/gen_dev_key.py first.",
            file=sys.stderr,
        )
        return 1
    sk = SigningKey(priv_path.read_bytes())
    sig = sk.sign(yaml_path.read_bytes()).signature
    (plugin_dir / "signature.sig").write_bytes(sig)
    print(f"Signed {yaml_path} -> {plugin_dir / 'signature.sig'} ({len(sig)} bytes)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(Path(sys.argv[1]).resolve()))
