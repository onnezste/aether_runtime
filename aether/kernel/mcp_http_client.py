"""HTTP transport for MCP plugins.

Lets a plugin run on a remote `aether gateway` and be consumed by a
local kernel via JSON-RPC 2.0 over HTTP POST. Each request is a single
RPC; notifications from the server can optionally be streamed via SSE
on a sibling URL (`<url>/events`).

This complements `mcp_client.MCPClient` (which is stdio-only).
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

from aether.kernel.manifest import Manifest
from aether.kernel.mcp_client import MCPClient, MCPError, MCPTool, MCP_PROTOCOL_VERSION


@dataclass
class _FakeProc:
    """Stand-in for asyncio.subprocess.Process — keeps the MCPClient interface stable."""

    pid: int = -1
    returncode: int | None = None

    def terminate(self) -> None:
        pass

    async def wait(self) -> int:
        return 0


class HTTPMCPClient(MCPClient):
    """MCP client whose `call` and `notify` go over HTTP instead of stdio.

    Subclasses MCPClient so the rest of the kernel (plugin substrate,
    Tools adapter, etc.) sees the same interface.
    """

    def __init__(self, url: str, plugin_name: str, *, token: str | None = None) -> None:
        # Don't call super().__init__ — it expects a subprocess. We rebuild
        # the bits we need manually.
        self.url = url.rstrip("/")
        self.token = token
        self.proc = _FakeProc()  # type: ignore[assignment]
        self.plugin_name = plugin_name
        self.tools: dict[str, MCPTool] = {}
        self._next_id = 0
        # No stdio reader; HTTP is request/response only.
        self._notification_handlers = {}
        self._reader_task = None

    async def handshake(self, client_info: dict[str, Any] | None = None) -> None:
        await self.call("initialize", {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {}, "sampling": {}},
            "clientInfo": client_info or {"name": "aether", "version": "0.1.0"},
        })
        # No persistent connection → "initialized" notification is implicit.
        try:
            tools_resp = await self.call("tools/list", {})
            for t in tools_resp.get("tools", []):
                self.tools[t["name"]] = MCPTool(
                    name=t["name"],
                    description=t.get("description", ""),
                    input_schema=t.get("inputSchema", {}),
                )
        except MCPError:
            pass

    async def call(self, method: str, params: dict[str, Any], timeout: float = 60.0) -> Any:
        self._next_id += 1
        rid = self._next_id
        req = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        async with httpx.AsyncClient(timeout=timeout) as c:
            resp = await c.post(self.url, json=req, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        if "error" in data:
            err = data["error"]
            raise MCPError(f"{err.get('code')}: {err.get('message')}")
        return data.get("result")

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        # Notifications are fire-and-forget POSTs without an id.
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        async with httpx.AsyncClient(timeout=10.0) as c:
            await c.post(
                self.url,
                json={"jsonrpc": "2.0", "method": method, "params": params},
                headers=headers,
            )


async def spawn_http_client(manifest: Manifest) -> HTTPMCPClient:
    """Connect to an http-mcp endpoint declared in plugin.yaml."""
    entry = manifest.entry or {}
    url = entry.get("url")
    if not url:
        raise MCPError(
            f"{manifest.name}: http-mcp plugin requires entry.url in plugin.yaml"
        )
    token = entry.get("token") or None
    client = HTTPMCPClient(url, manifest.name, token=token)
    await client.handshake()
    return client
