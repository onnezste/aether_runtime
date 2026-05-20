"""Config file loading tests."""
from __future__ import annotations

from pathlib import Path

import pytest

from aether.config_loader import _flatten, load_config_file, merge_config, resolved_path


def test_flatten_basic() -> None:
    assert _flatten({"a": 1, "b": {"c": 2}}) == {"a": 1, "b.c": 2}


def test_flatten_deep() -> None:
    nested = {"a": {"b": {"c": {"d": 42}}}}
    assert _flatten(nested) == {"a.b.c.d": 42}


def test_flatten_lists_kept_intact() -> None:
    assert _flatten({"x": [1, 2, 3]}) == {"x": [1, 2, 3]}


def test_flatten_mixed_keys() -> None:
    nested = {
        "heartbeat": {"enabled": True, "interval_seconds": 60},
        "ollama": {"default_model": "qwen3:8b"},
    }
    flat = _flatten(nested)
    assert flat == {
        "heartbeat.enabled": True,
        "heartbeat.interval_seconds": 60,
        "ollama.default_model": "qwen3:8b",
    }


def test_load_missing_file_returns_empty(tmp_path: Path) -> None:
    assert load_config_file(tmp_path / "nope.yaml") == {}


def test_load_empty_file_returns_empty(tmp_path: Path) -> None:
    p = tmp_path / "empty.yaml"
    p.write_text("", encoding="utf-8")
    assert load_config_file(p) == {}


def test_load_basic_yaml(tmp_path: Path) -> None:
    p = tmp_path / "cfg.yaml"
    p.write_text(
        "heartbeat:\n"
        "  enabled: true\n"
        "  interval_seconds: 60\n"
        "ollama:\n"
        "  default_model: qwen3:8b\n",
        encoding="utf-8",
    )
    cfg = load_config_file(p)
    assert cfg["heartbeat.enabled"] is True
    assert cfg["heartbeat.interval_seconds"] == 60
    assert cfg["ollama.default_model"] == "qwen3:8b"


def test_load_rejects_non_mapping_top_level(tmp_path: Path) -> None:
    p = tmp_path / "bad.yaml"
    p.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="top-level must be a mapping"):
        load_config_file(p)


def test_aether_config_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = tmp_path / "from-env.yaml"
    p.write_text("foo: bar\n", encoding="utf-8")
    monkeypatch.setenv("AETHER_CONFIG", str(p))
    cfg = load_config_file()
    assert cfg == {"foo": "bar"}


def test_explicit_path_overrides_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "env.yaml"
    env_file.write_text("from_env: 1\n", encoding="utf-8")
    explicit_file = tmp_path / "explicit.yaml"
    explicit_file.write_text("from_explicit: 1\n", encoding="utf-8")
    monkeypatch.setenv("AETHER_CONFIG", str(env_file))
    cfg = load_config_file(explicit_file)
    assert cfg == {"from_explicit": 1}


def test_merge_explicit_beats_file() -> None:
    file_cfg = {"a": 1, "b": 2}
    explicit = {"b": 99, "c": 3}
    merged = merge_config(file_cfg, explicit)
    assert merged == {"a": 1, "b": 99, "c": 3}


def test_merge_handles_none_explicit() -> None:
    file_cfg = {"a": 1}
    assert merge_config(file_cfg, None) == {"a": 1}


async def test_kernel_picks_up_config(tmp_path: Path) -> None:
    """Integration: Kernel constructor reads the config file."""
    from aether.__main__ import Kernel

    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        "heartbeat:\n"
        "  enabled: true\n"
        "  interval_seconds: 42\n",
        encoding="utf-8",
    )
    # Use a throwaway data_dir / plugins_dir so we don't boot the full kernel
    kernel = Kernel(
        data_dir=tmp_path / "data",
        plugins_dir=tmp_path / "plugins",
        config_path=cfg_path,
    )
    assert kernel.config["heartbeat.enabled"] is True
    assert kernel.config["heartbeat.interval_seconds"] == 42


async def test_kernel_explicit_config_overrides_file(tmp_path: Path) -> None:
    from aether.__main__ import Kernel

    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text("heartbeat:\n  interval_seconds: 60\n", encoding="utf-8")
    kernel = Kernel(
        data_dir=tmp_path / "data",
        plugins_dir=tmp_path / "plugins",
        config_path=cfg_path,
        config={"heartbeat.interval_seconds": 999},
    )
    assert kernel.config["heartbeat.interval_seconds"] == 999


# ---- Project-local config discovery ----


def test_project_local_aether_yaml_picked_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "aether.yaml").write_text("origin: project\n", encoding="utf-8")
    monkeypatch.chdir(proj)
    monkeypatch.delenv("AETHER_CONFIG", raising=False)
    # Hide home config so it doesn't accidentally take priority
    monkeypatch.setenv("HOME", str(tmp_path / "fake-home"))
    cfg = load_config_file()
    assert cfg == {"origin": "project"}


def test_dot_aether_yaml_also_picked_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".aether.yaml").write_text("origin: dotfile\n", encoding="utf-8")
    monkeypatch.chdir(proj)
    monkeypatch.delenv("AETHER_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "fake-home"))
    cfg = load_config_file()
    assert cfg == {"origin": "dotfile"}


def test_env_beats_project_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "aether.yaml").write_text("origin: project\n", encoding="utf-8")
    env_file = tmp_path / "env.yaml"
    env_file.write_text("origin: env\n", encoding="utf-8")
    monkeypatch.chdir(proj)
    monkeypatch.setenv("AETHER_CONFIG", str(env_file))
    cfg = load_config_file()
    assert cfg == {"origin": "env"}


def test_resolved_path_returns_actual_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    target = proj / "aether.yaml"
    target.write_text("a: 1\n", encoding="utf-8")
    monkeypatch.chdir(proj)
    monkeypatch.delenv("AETHER_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "fake-home"))
    assert resolved_path() == target


def test_resolved_path_none_when_nothing_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AETHER_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "fake-home"))
    assert resolved_path() is None
