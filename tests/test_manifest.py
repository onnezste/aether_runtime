"""plugin.yaml schema validation tests."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from aether.kernel.manifest import Manifest, ManifestError, load_manifest


def _write_yaml(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _good_manifest() -> dict:
    return {
        "name": "demo-plugin",
        "version": "1.0.0",
        "schema_version": 1,
        "maintainer": {
            "name": "Tester",
            "public_key": "ed25519:0011aabb",
        },
        "license": "Apache-2.0",
        "plugin_type": "in-process",
        "capability_class": "model",
        "intent": {"primary": "Demo plugin used in tests"},
        "keywords": ["demo"],
        "provides": ["Model:1.0"],
        "platforms": {"supported": ["macos-arm64", "linux-x64"]},
        "audit": {"level": "experimental"},
    }


def test_loads_valid_manifest(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "demo"
    _write_yaml(plugin_dir / "plugin.yaml", _good_manifest())
    m = load_manifest(plugin_dir)
    assert isinstance(m, Manifest)
    assert m.name == "demo-plugin"
    assert m.is_in_process
    assert not m.requires_signature_check  # experimental skips


def test_rejects_missing_required_field(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "demo"
    data = _good_manifest()
    del data["audit"]
    _write_yaml(plugin_dir / "plugin.yaml", data)
    with pytest.raises(ManifestError, match="audit"):
        load_manifest(plugin_dir)


def test_rejects_bad_version_format(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "demo"
    data = _good_manifest()
    data["version"] = "not-a-version"
    _write_yaml(plugin_dir / "plugin.yaml", data)
    with pytest.raises(ManifestError):
        load_manifest(plugin_dir)


def test_rejects_bad_capability_class(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "demo"
    data = _good_manifest()
    data["capability_class"] = "not-a-real-class"
    _write_yaml(plugin_dir / "plugin.yaml", data)
    with pytest.raises(ManifestError):
        load_manifest(plugin_dir)


def test_rejects_bad_capability_spec(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "demo"
    data = _good_manifest()
    data["provides"] = ["lowercase:1.0"]  # must be PascalCase
    _write_yaml(plugin_dir / "plugin.yaml", data)
    with pytest.raises(ManifestError):
        load_manifest(plugin_dir)


def test_missing_plugin_yaml(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="not found"):
        load_manifest(tmp_path / "nope")


def test_signed_audit_levels_require_signature(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "demo"
    data = _good_manifest()
    data["audit"]["level"] = "community_signed"
    _write_yaml(plugin_dir / "plugin.yaml", data)
    m = load_manifest(plugin_dir)
    assert m.requires_signature_check
