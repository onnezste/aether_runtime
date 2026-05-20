"""Config file loading for the Aether kernel.

Lookup order (first found file is used, full file replaces earlier):

    1. `config` kwarg passed to Kernel()                      (highest, never reads disk)
    2. `config_path=...` kwarg / `--config` CLI flag          (explicit file)
    3. $AETHER_CONFIG                                          (env var → file)
    4. ./aether.yaml or ./aether.yml in CWD                    (project-local)
    5. ./.aether.yaml or ./.aether.yml in CWD                  (project-local, dotfile)
    6. ~/.aether/config.yaml                                   (per-user default)
    7. Built-in defaults                                       (lowest)

Project-local files always beat the home directory file, but a
`--config` flag or `$AETHER_CONFIG` beats project-local. Explicit
Python-side `config={...}` kwargs always win.

YAML is nested for readability; nested mappings are flattened to
dot-notation keys so plugins can call e.g.
`kernel.get_config("heartbeat.enabled")`:

    heartbeat:
      enabled: true
      interval_seconds: 60

becomes:

    {"heartbeat.enabled": True, "heartbeat.interval_seconds": 60}

Lists are kept intact (a list is a valid leaf — only dicts get flattened).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml


HOME_CONFIG_PATH = "~/.aether/config.yaml"
PROJECT_CONFIG_NAMES = (
    "aether.yaml", "aether.yml",
    ".aether.yaml", ".aether.yml",
)


def _flatten(d: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(_flatten(v, key))
        else:
            out[key] = v
    return out


def _resolve_path(explicit: Path | str | None) -> Path | None:
    """Walk the precedence list and return the first existing file (or None)."""
    if explicit is not None:
        p = Path(explicit).expanduser()
        return p if p.is_file() else None
    env = os.environ.get("AETHER_CONFIG")
    if env:
        p = Path(env).expanduser()
        if p.is_file():
            return p
    cwd = Path.cwd()
    for name in PROJECT_CONFIG_NAMES:
        candidate = cwd / name
        if candidate.is_file():
            return candidate
    home = Path(HOME_CONFIG_PATH).expanduser()
    if home.is_file():
        return home
    return None


def resolved_path(explicit: Path | str | None = None) -> Path | None:
    """Public alias so callers can show users *which* config file got picked."""
    return _resolve_path(explicit)


def load_config_file(path: Path | str | None = None) -> dict[str, Any]:
    """Resolve which file to read, parse it, return flattened dict.

    See module docstring for precedence.

    Missing file → {} (no error). Empty file → {}. Invalid YAML raises.
    """
    target = _resolve_path(path)
    if target is None:
        return {}

    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(
            f"{target}: top-level must be a mapping, got {type(raw).__name__}"
        )
    return _flatten(raw)


def merge_config(
    file_config: dict[str, Any],
    explicit: dict[str, Any] | None,
) -> dict[str, Any]:
    """Explicit kwargs override file values key-by-key."""
    merged = dict(file_config)
    if explicit:
        merged.update(explicit)
    return merged
