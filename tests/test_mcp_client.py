"""MCP stdio client + filesystem-mcp end-to-end tests."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from aether.kernel.manifest import Manifest, load_manifest
from aether.kernel.mcp_client import MCPClient, MCPRuntime
from aether.kernel.substrate import Substrate


REPO = Path(__file__).resolve().parents[1]
FS_PLUGIN_DIR = REPO / "plugins" / "filesystem-mcp"


async def test_filesystem_mcp_handshake_and_tools(substrate: Substrate) -> None:
    runtime = MCPRuntime(substrate)
    manifest = load_manifest(FS_PLUGIN_DIR)
    client = await runtime.spawn(FS_PLUGIN_DIR, manifest)
    try:
        # Tools were discovered during handshake.
        assert "read_file" in client.tools
        assert "write_file" in client.tools
        assert "list_dir" in client.tools
    finally:
        client.proc.terminate()
        await client.proc.wait()


async def test_filesystem_mcp_write_then_read(
    substrate: Substrate, tmp_path: Path
) -> None:
    runtime = MCPRuntime(substrate)
    manifest = load_manifest(FS_PLUGIN_DIR)
    client = await runtime.spawn(FS_PLUGIN_DIR, manifest)
    try:
        target = tmp_path / "hello.txt"
        out = await client.call_tool("write_file", {
            "path": str(target),
            "content": "hello world",
        })
        assert "wrote" in out
        back = await client.call_tool("read_file", {"path": str(target)})
        assert back == "hello world"
    finally:
        client.proc.terminate()
        await client.proc.wait()


async def test_filesystem_mcp_list_dir(
    substrate: Substrate, tmp_path: Path
) -> None:
    runtime = MCPRuntime(substrate)
    manifest = load_manifest(FS_PLUGIN_DIR)
    client = await runtime.spawn(FS_PLUGIN_DIR, manifest)
    try:
        (tmp_path / "a.txt").write_text("a")
        (tmp_path / "b.txt").write_text("b")
        result = await client.call_tool("list_dir", {"path": str(tmp_path)})
        import json
        entries = json.loads(result)
        assert "a.txt" in entries
        assert "b.txt" in entries
    finally:
        client.proc.terminate()
        await client.proc.wait()


async def test_unknown_tool_returns_error(substrate: Substrate) -> None:
    runtime = MCPRuntime(substrate)
    manifest = load_manifest(FS_PLUGIN_DIR)
    client = await runtime.spawn(FS_PLUGIN_DIR, manifest)
    try:
        result = await client.call_tool("does_not_exist", {})
        assert "unknown tool" in result.lower()
    finally:
        client.proc.terminate()
        await client.proc.wait()
