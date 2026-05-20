"""Signature verification tests.

Uses an inline ephemeral keypair to exercise the verify path without
depending on the dev key in ~/.aether (which may not exist in CI).
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from nacl.signing import SigningKey

from aether.kernel import security
from aether.kernel.manifest import load_manifest
from aether.kernel.security import SignatureError, verify_plugin


def _experimental_manifest() -> dict:
    return {
        "name": "exp-plugin",
        "version": "0.1.0",
        "schema_version": 1,
        "maintainer": {"name": "x", "public_key": "ed25519:00"},
        "license": "Apache-2.0",
        "plugin_type": "in-process",
        "capability_class": "memory",
        "intent": {"primary": "exp"},
        "keywords": ["exp"],
        "provides": ["Memory:1.0"],
        "platforms": {"supported": ["linux-x64"]},
        "audit": {"level": "experimental"},
    }


def _signed_manifest() -> dict:
    m = _experimental_manifest()
    m["name"] = "signed-plugin"
    m["audit"]["level"] = "community_signed"
    return m


def _write(plugin_dir: Path, manifest: dict) -> None:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    plugin_dir.joinpath("plugin.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8"
    )


def test_experimental_skips_verification(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "p"
    _write(plugin_dir, _experimental_manifest())
    m = load_manifest(plugin_dir)
    # No signature file present, but verify_plugin returns True for experimental.
    assert verify_plugin(plugin_dir, m) is True


def test_signed_requires_signature_file(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "p"
    _write(plugin_dir, _signed_manifest())
    m = load_manifest(plugin_dir)
    with pytest.raises(SignatureError, match="signature.sig missing"):
        verify_plugin(plugin_dir, m)


def test_signed_verifies_valid_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sk = SigningKey.generate()
    pk_bytes = bytes(sk.verify_key)
    monkeypatch.setattr(security, "REGISTRY_PUBLIC_KEY", pk_bytes)

    plugin_dir = tmp_path / "p"
    _write(plugin_dir, _signed_manifest())
    yaml_bytes = (plugin_dir / "plugin.yaml").read_bytes()
    sig = sk.sign(yaml_bytes).signature
    (plugin_dir / "signature.sig").write_bytes(sig)

    m = load_manifest(plugin_dir)
    assert verify_plugin(plugin_dir, m) is True


def test_signed_rejects_tampered_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sk = SigningKey.generate()
    pk_bytes = bytes(sk.verify_key)
    monkeypatch.setattr(security, "REGISTRY_PUBLIC_KEY", pk_bytes)

    plugin_dir = tmp_path / "p"
    _write(plugin_dir, _signed_manifest())
    yaml_bytes = (plugin_dir / "plugin.yaml").read_bytes()
    sig = sk.sign(yaml_bytes).signature
    (plugin_dir / "signature.sig").write_bytes(sig)

    # Tamper: append whitespace; signature should no longer verify.
    with open(plugin_dir / "plugin.yaml", "ab") as f:
        f.write(b"\n# tampered\n")

    m = load_manifest(plugin_dir)
    with pytest.raises(SignatureError, match="does not verify"):
        verify_plugin(plugin_dir, m)


def test_signed_with_placeholder_key_refuses(tmp_path: Path) -> None:
    """If REGISTRY_PUBLIC_KEY is the placeholder zero, signed plugins fail closed."""
    plugin_dir = tmp_path / "p"
    _write(plugin_dir, _signed_manifest())
    (plugin_dir / "signature.sig").write_bytes(b"\x00" * 64)
    m = load_manifest(plugin_dir)
    with pytest.raises(SignatureError, match="placeholder"):
        verify_plugin(plugin_dir, m)
