"""Plugin manifest parser and validator (plugin.yaml).

Loads the canonical JSON Schema from `spec/schemas/plugin.schema.json` and
validates every plugin's manifest. Surfaces structured errors so the L1
plugin substrate can refuse to load a malformed plugin without exploding.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError


def _project_root() -> Path:
    # aether/kernel/manifest.py -> aether/kernel -> aether -> repo root
    return Path(__file__).resolve().parents[2]


_SCHEMA_PATH = _project_root() / "spec" / "schemas" / "plugin.schema.json"
_SCHEMA: dict[str, Any] | None = None


def _load_schema() -> dict[str, Any]:
    global _SCHEMA
    if _SCHEMA is None:
        with open(_SCHEMA_PATH, "r", encoding="utf-8") as f:
            _SCHEMA = json.load(f)
    return _SCHEMA


class ManifestError(ValueError):
    """plugin.yaml failed schema validation or could not be parsed."""


@dataclass(frozen=True, slots=True)
class Manifest:
    """In-memory representation of a validated plugin.yaml."""

    name: str
    version: str
    schema_version: int
    plugin_type: str  # in-process | out-of-process | data
    capability_class: str
    intent_primary: str
    keywords: tuple[str, ...]
    provides: tuple[str, ...]
    requires: tuple[str, ...]
    audit_level: str  # official_verified | community_signed | experimental
    platforms_supported: tuple[str, ...]
    side_effects: dict[str, Any]
    resources: dict[str, Any]
    entry: dict[str, Any]
    dependencies: dict[str, Any]
    maintainer: dict[str, Any]
    license: str
    raw: dict[str, Any] = field(repr=False)

    @property
    def is_in_process(self) -> bool:
        return self.plugin_type == "in-process"

    @property
    def is_out_of_process(self) -> bool:
        return self.plugin_type == "out-of-process"

    @property
    def requires_signature_check(self) -> bool:
        return self.audit_level != "experimental"


def load_manifest(plugin_dir: Path) -> Manifest:
    """Read and validate <plugin_dir>/plugin.yaml.

    Raises ManifestError on any failure.
    """
    yaml_path = plugin_dir / "plugin.yaml"
    if not yaml_path.is_file():
        raise ManifestError(f"plugin.yaml not found in {plugin_dir}")

    try:
        raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ManifestError(f"YAML parse error in {yaml_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ManifestError(f"{yaml_path} must contain a mapping at top level")

    validator = Draft202012Validator(_load_schema())
    errors = sorted(validator.iter_errors(raw), key=lambda e: e.path)
    if errors:
        bullet = "\n  - ".join(_format_err(e) for e in errors)
        raise ManifestError(
            f"plugin.yaml schema violations in {plugin_dir.name}:\n  - {bullet}"
        )

    return Manifest(
        name=raw["name"],
        version=raw["version"],
        schema_version=raw["schema_version"],
        plugin_type=raw["plugin_type"],
        capability_class=raw["capability_class"],
        intent_primary=raw["intent"]["primary"],
        keywords=tuple(raw["keywords"]),
        provides=tuple(raw["provides"]),
        requires=tuple(raw.get("requires", [])),
        audit_level=raw["audit"]["level"],
        platforms_supported=tuple(raw["platforms"]["supported"]),
        side_effects=raw.get("side_effects", {}),
        resources=raw.get("resources", {}),
        entry=raw.get("entry", {}),
        dependencies=raw.get("dependencies", {}),
        maintainer=raw["maintainer"],
        license=raw["license"],
        raw=raw,
    )


def _format_err(e: ValidationError) -> str:
    path = ".".join(str(p) for p in e.path) or "<root>"
    return f"{path}: {e.message}"
