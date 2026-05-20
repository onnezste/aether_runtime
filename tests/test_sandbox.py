"""Sandbox tests.

We can't reliably verify nsjail/sandbox-exec actually contain the
process across CI environments, so the tests focus on:

    1. wrap_argv returns the original argv when no sandbox is available
    2. wrap_argv prepends the sandbox tool when available
    3. mcp_client.spawn passes argv through wrap_argv (integration test
       by injecting a wrap_argv override)
    4. sandbox flag can be disabled at MCPRuntime construction time
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from aether.kernel import sandbox as sandbox_mod
from aether.kernel.manifest import Manifest, load_manifest
from aether.kernel.mcp_client import MCPRuntime
from aether.kernel.substrate import Substrate


REPO = Path(__file__).resolve().parents[1]
FS_PLUGIN_DIR = REPO / "plugins" / "filesystem-mcp"


def test_wrap_argv_returns_original_when_no_sandbox_tool(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """If neither nsjail nor sandbox-exec is on PATH, wrap_argv is identity."""
    monkeypatch.setattr(shutil, "which", lambda _: None)
    fake_manifest = Manifest(
        name="fake", version="0.0.1", schema_version=1,
        plugin_type="out-of-process", capability_class="mcp-server",
        intent_primary="x", keywords=(), provides=(), requires=(),
        audit_level="experimental",
        platforms_supported=("linux-x64",),
        side_effects={}, resources={}, entry={},
        dependencies={}, maintainer={}, license="MIT", raw={},
    )
    original = ["python", "-m", "thing"]
    wrapped = sandbox_mod.wrap_argv(Path("/tmp/nothing"), fake_manifest, original)
    assert wrapped == original


def test_wrap_argv_prefixes_when_tool_available_on_linux(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When sys.platform=='linux' and nsjail exists, wrap prepends it."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda c: f"/fake/{c}" if c == "nsjail" else None)
    manifest = Manifest(
        name="fake", version="0.0.1", schema_version=1,
        plugin_type="out-of-process", capability_class="mcp-server",
        intent_primary="x", keywords=(), provides=(), requires=(),
        audit_level="experimental",
        platforms_supported=("linux-x64",),
        side_effects={}, resources={}, entry={},
        dependencies={}, maintainer={}, license="MIT", raw={},
    )
    original = ["python", "-m", "thing"]
    wrapped = sandbox_mod.wrap_argv(tmp_path, manifest, original)
    assert wrapped[0] == "/fake/nsjail"
    assert "--config" in wrapped
    assert wrapped[-3:] == ["--", "python", "-m", "thing"][-3:]


async def test_mcp_runtime_routes_through_wrap_argv(
    substrate: Substrate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """spawn() calls wrap_argv on the resolved argv when sandbox is opted in."""
    seen: dict[str, list[str]] = {}

    def fake_wrap(plugin_dir, manifest, argv):
        seen["argv"] = argv
        return argv  # identity (no real sandbox)

    monkeypatch.setattr(
        "aether.kernel.mcp_client.wrap_argv",
        fake_wrap,
    )
    runtime = MCPRuntime(substrate, sandbox=True)
    manifest = load_manifest(FS_PLUGIN_DIR)
    client = await runtime.spawn(FS_PLUGIN_DIR, manifest)
    try:
        assert "argv" in seen
        # First element should be the resolved python path, not the literal "python"
        assert seen["argv"][0] != "python"
        assert any("filesystem_mcp_server" in arg for arg in seen["argv"])
    finally:
        client.proc.terminate()
        await client.proc.wait()


async def test_mcp_runtime_disable_sandbox_flag(
    substrate: Substrate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With sandbox=False the wrap is skipped entirely."""
    called = {"n": 0}

    def fake_wrap(plugin_dir, manifest, argv):
        called["n"] += 1
        return argv

    monkeypatch.setattr(
        "aether.kernel.mcp_client.wrap_argv",
        fake_wrap,
    )
    runtime = MCPRuntime(substrate, sandbox=False)
    manifest = load_manifest(FS_PLUGIN_DIR)
    client = await runtime.spawn(FS_PLUGIN_DIR, manifest)
    try:
        assert called["n"] == 0
    finally:
        client.proc.terminate()
        await client.proc.wait()


def test_mcp_runtime_default_sandbox_off_unless_env(
    substrate: Substrate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AETHER_SANDBOX", raising=False)
    rt = MCPRuntime(substrate)
    assert rt._sandbox is False
    monkeypatch.setenv("AETHER_SANDBOX", "1")
    rt2 = MCPRuntime(substrate)
    assert rt2._sandbox is True
