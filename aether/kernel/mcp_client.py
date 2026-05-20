"""Kernel-side MCP stdio client.

Talks to out-of-process plugins via JSON-RPC 2.0 over stdin/stdout.
Conforms to the Model Context Protocol — minimum subset:

    initialize / initialized
    tools/list   tools/call
    notifications/*  (server → client)

This is intentionally a small focused implementation; for richer MCP
features (sampling, resources, prompts) we delegate to the official SDK
which OOP plugins themselves run.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from aether.kernel.manifest import Manifest
from aether.kernel.sandbox import wrap_argv
from aether.kernel.substrate import Substrate


JSON_RPC_VERSION = "2.0"
MCP_PROTOCOL_VERSION = "2024-11-05"


@dataclass(slots=True)
class MCPTool:
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)


class MCPError(RuntimeError):
    pass


class MCPClient:
    """One stdio-attached MCP subprocess + its session state."""

    def __init__(self, proc: asyncio.subprocess.Process, plugin_name: str) -> None:
        self.proc = proc
        self.plugin_name = plugin_name
        self.tools: dict[str, MCPTool] = {}
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._notification_handlers: dict[str, list[Callable[..., Awaitable[None]]]] = {}
        self._reader_task: asyncio.Task | None = None

    # -- lifecycle ---------------------------------------------------------

    async def handshake(self, client_info: dict[str, Any] | None = None) -> None:
        self._reader_task = asyncio.create_task(self._reader())
        await self.call("initialize", {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {}, "sampling": {}, "roots": {"listChanged": False}},
            "clientInfo": client_info or {"name": "aether", "version": "0.1.0"},
        })
        await self.notify("notifications/initialized", {})
        # Discover tools immediately.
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

    # NOTE: no explicit close(). Crash-only: SIGKILL on parent kills child.

    # -- rpc ---------------------------------------------------------------

    async def call(self, method: str, params: dict[str, Any], timeout: float = 30.0) -> Any:
        self._next_id += 1
        rid = self._next_id
        future: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
        self._pending[rid] = future
        await self._send({"jsonrpc": JSON_RPC_VERSION, "id": rid, "method": method, "params": params})
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send({"jsonrpc": JSON_RPC_VERSION, "method": method, "params": params})

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> str:
        result = await self.call("tools/call", {"name": tool_name, "arguments": arguments})
        # MCP returns {"content": [{"type": "text", "text": "..."}, ...], "isError": bool}
        content = result.get("content", [])
        parts: list[str] = []
        for item in content:
            if item.get("type") == "text":
                parts.append(item.get("text", ""))
        return "\n".join(parts)

    def on_notification(self, method: str, handler: Callable[..., Awaitable[None]]) -> None:
        self._notification_handlers.setdefault(method, []).append(handler)

    # -- internals ---------------------------------------------------------

    async def _send(self, msg: dict[str, Any]) -> None:
        if self.proc.stdin is None or self.proc.stdin.is_closing():
            raise MCPError(f"{self.plugin_name}: stdin closed")
        line = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(line)
        await self.proc.stdin.drain()

    async def _reader(self) -> None:
        assert self.proc.stdout is not None
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break  # subprocess closed stdout
            try:
                msg = json.loads(line.decode("utf-8"))
            except json.JSONDecodeError:
                continue
            if "id" in msg and ("result" in msg or "error" in msg):
                # Response to a call we made
                rid = msg["id"]
                fut = self._pending.get(rid)
                if fut is None or fut.done():
                    continue
                if "error" in msg:
                    err = msg["error"]
                    fut.set_exception(MCPError(f"{err.get('code')}: {err.get('message')}"))
                else:
                    fut.set_result(msg.get("result"))
            elif "method" in msg:
                # Notification from server (no id) OR a request we ignore
                handlers = self._notification_handlers.get(msg["method"], [])
                params = msg.get("params", {}) or {}
                for h in handlers:
                    try:
                        await h(**params) if asyncio.iscoroutinefunction(h) else h(**params)
                    except Exception:
                        pass


# ---------------------------------------------------------------------------
# Runtime that owns spawning + tracks all clients
# ---------------------------------------------------------------------------


class MCPRuntime:
    def __init__(
        self,
        substrate: Substrate,
        *,
        sandbox: bool | None = None,
    ) -> None:
        self._sub = substrate
        # Sandboxing is OFF by default because the platform tools (nsjail,
        # sandbox-exec) ship with very different system access requirements
        # and the default profile we generate is intentionally tight. Set
        # AETHER_SANDBOX=1 in the environment or pass sandbox=True to opt
        # in. Production deployments should always opt in with a custom
        # profile vetted for the target host.
        if sandbox is None:
            sandbox = os.environ.get("AETHER_SANDBOX", "") == "1"
        self._sandbox = sandbox
        self.clients: dict[str, MCPClient] = {}

    async def spawn(self, plugin_dir: Path, manifest: Manifest) -> MCPClient:
        entry = manifest.entry or {}
        entry_type = entry.get("type", "stdio")

        # Remote plugins: dispatch to HTTP transport. We never spawn a
        # subprocess on the local host; the plugin already lives on a
        # remote `aether gateway`.
        if entry_type in ("http-mcp", "sse"):
            from aether.kernel.mcp_http_client import spawn_http_client
            client = await spawn_http_client(manifest)
            self.clients[manifest.name] = client
            return client

        cmd: list[str] = entry.get("command", [])
        if not cmd:
            raise MCPError(f"{manifest.name}: plugin.yaml.entry.command missing")

        env: dict[str, str] = {}
        for key in entry.get("env_required", []):
            val = os.environ.get(key)
            if val is None:
                raise MCPError(
                    f"{manifest.name}: required env var {key!r} not set"
                )
            env[key] = val

        # Resolve `${PLUGIN_DIR}` and substitute `python` with the kernel's
        # actual Python executable (the system PATH may not have a plain `python`).
        resolved_cmd = []
        for c in cmd:
            c = c.replace("${PLUGIN_DIR}", str(plugin_dir))
            if c == "python":
                c = sys.executable
            resolved_cmd.append(c)
        # If the command is python-based, make PYTHONPATH include the plugin's
        # src/ directory so its modules are importable.
        env["PYTHONPATH"] = (
            f"{plugin_dir}/src:{plugin_dir}:" + os.environ.get("PYTHONPATH", "")
        )

        # Wrap argv through the platform sandbox (nsjail / sandbox-exec).
        # When the host doesn't have those tools, wrap_argv returns argv
        # unchanged with a warning; the plugin still runs un-sandboxed.
        if self._sandbox:
            argv = wrap_argv(plugin_dir, manifest, resolved_cmd)
        else:
            argv = resolved_cmd

        proc = await self._sub.spawn(
            argv=argv,
            env=env,
            cwd=plugin_dir,
        )

        client = MCPClient(proc, manifest.name)
        await client.handshake({"name": "aether", "version": "0.1.0"})
        self.clients[manifest.name] = client
        return client

    def get(self, name: str) -> MCPClient | None:
        return self.clients.get(name)
