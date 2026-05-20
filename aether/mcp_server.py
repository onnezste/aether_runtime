"""Aether as an MCP server.

Exposes the running kernel's agent loop, memory, and audit log as MCP
tools so external MCP-aware clients (Claude Desktop, Cursor, Cline,
etc.) can talk to Aether the way they talk to any other MCP server.

Run via the CLI:

    aether mcp-server

Or in an external client's config:

    {
      "mcpServers": {
        "aether": {
          "command": "<path>/.venv/bin/aether",
          "args": ["mcp-server"]
        }
      }
    }

Tools exposed:
    chat               — submit a user message, return the assistant reply
    list_capabilities  — show what plugins are registered
    list_skills        — show installed SKILL.md skills
    recall             — search long-term memory
    audit_tail         — last N audit entries
    run_skill          — return the full body of a named skill
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any


JSON_RPC = "2.0"
MCP_PROTO = "2024-11-05"


# --- tool schemas ----------------------------------------------------------


TOOLS = [
    {
        "name": "chat",
        "description": "Send a user message through the Aether agent loop and return the assistant reply.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string"},
                "session_id": {"type": "string", "default": "external"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "list_capabilities",
        "description": "List all capabilities currently registered on the Aether bus.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_plugins",
        "description": "List loaded plugins and their state.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_skills",
        "description": "List SKILL.md skills available to the Aether agent.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_skill",
        "description": "Return the full body of a named skill so the caller can inject it.",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "recall",
        "description": "Search Aether's long-term memory for lines matching the query.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string", "default": ""}},
        },
    },
    {
        "name": "audit_tail",
        "description": "Return the last N entries from the audit log.",
        "inputSchema": {
            "type": "object",
            "properties": {"n": {"type": "integer", "default": 20}},
        },
    },
]


# --- helpers --------------------------------------------------------------


def _text(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


# --- the kernel adapter ---------------------------------------------------


class AetherMCPServer:
    """Pairs an Aether Kernel with the stdio MCP wire protocol."""

    def __init__(self, kernel: Any) -> None:  # Kernel from aether.__main__
        self.kernel = kernel

    async def chat(self, message: str, session_id: str = "external") -> dict[str, Any]:
        sub = self.kernel.session_runtime
        await sub.submit(session_id, "msg", {"text": message})
        await sub.wait_idle(timeout=120)
        msgs = await self.kernel.substrate.load_messages(session_id, limit=20)
        last = next((m for m in reversed(msgs) if m["role"] == "assistant"), None)
        return _text(last["content"] if last else "(no response)")

    async def list_capabilities(self) -> dict[str, Any]:
        caps = self.kernel.bus.list_capabilities()
        return _text(json.dumps(caps, ensure_ascii=False))

    async def list_plugins(self) -> dict[str, Any]:
        plugs = []
        for p in self.kernel.plugin_substrate._plugins.values():
            plugs.append({
                "name": p.manifest.name,
                "version": p.manifest.version,
                "state": p.state.value,
                "error": p.error,
            })
        return _text(json.dumps(plugs, ensure_ascii=False, indent=2))

    async def list_skills(self) -> dict[str, Any]:
        try:
            impl = self.kernel.bus.get("Skill", min_trust="experimental")
        except Exception:
            return _text("(no Skill capability registered)")
        return _text(json.dumps(impl.list_skills(), ensure_ascii=False, indent=2))

    async def run_skill(self, name: str) -> dict[str, Any]:
        try:
            impl = self.kernel.bus.get("Skill", min_trust="experimental")
        except Exception:
            return _text("(no Skill capability registered)", is_error=True)
        skill = impl.get_skill(name)
        if skill is None:
            return _text(f"unknown skill: {name}", is_error=True)
        return _text(skill["body"])

    async def recall(self, query: str = "") -> dict[str, Any]:
        try:
            mem = self.kernel.bus.get("Memory", min_trust="experimental")
        except Exception:
            return _text("(no Memory capability registered)", is_error=True)
        out = mem.recall(query) if hasattr(mem, "recall") else ""
        return _text(out or "(no matches)")

    async def audit_tail(self, n: int = 20) -> dict[str, Any]:
        rows = await self.kernel.substrate.audit_tail(int(n))
        return _text(json.dumps(rows, ensure_ascii=False, indent=2, default=str))

    # --- dispatcher --------------------------------------------------------

    async def dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        handler = {
            "chat": self.chat,
            "list_capabilities": self.list_capabilities,
            "list_plugins": self.list_plugins,
            "list_skills": self.list_skills,
            "run_skill": self.run_skill,
            "recall": self.recall,
            "audit_tail": self.audit_tail,
        }.get(name)
        if handler is None:
            return _text(f"unknown tool: {name}", is_error=True)
        try:
            return await handler(**args)
        except TypeError as e:
            return _text(f"bad arguments: {e}", is_error=True)
        except Exception as e:
            return _text(f"{type(e).__name__}: {e}", is_error=True)


# --- wire-protocol loop ---------------------------------------------------


async def _read_one(reader: asyncio.StreamReader) -> dict[str, Any] | None:
    line = await reader.readline()
    if not line:
        return None
    try:
        return json.loads(line.decode("utf-8"))
    except json.JSONDecodeError:
        return {}


async def run_server(config_path: str | None = None) -> None:
    """Boot a kernel and serve the MCP stdio protocol until stdin EOF."""
    # Import lazily so importing this module is cheap.
    from aether.__main__ import Kernel

    kernel = Kernel(config_path=config_path)
    # restore=False: an MCP server is meant to be ephemeral against the
    # client; replaying old crash-recovery work each session would surprise
    # the user. The substrate WAL is still there if they want to revive.
    await kernel.boot(restore=False)
    server = AetherMCPServer(kernel)

    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)

    while True:
        msg = await _read_one(reader)
        if msg is None:
            break
        if not msg:
            continue

        method = msg.get("method", "")
        rid = msg.get("id")

        if method == "initialize":
            _send({
                "jsonrpc": JSON_RPC,
                "id": rid,
                "result": {
                    "protocolVersion": MCP_PROTO,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "aether", "version": "0.1.0"},
                },
            })
        elif method == "tools/list":
            _send({"jsonrpc": JSON_RPC, "id": rid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = msg.get("params", {})
            result = await server.dispatch_tool(
                params.get("name", ""), params.get("arguments", {})
            )
            _send({"jsonrpc": JSON_RPC, "id": rid, "result": result})
        elif method.startswith("notifications/"):
            continue
        else:
            _send({
                "jsonrpc": JSON_RPC, "id": rid,
                "error": {"code": -32601, "message": f"unknown method: {method}"},
            })


def main() -> int:
    try:
        asyncio.run(run_server())
    except KeyboardInterrupt:
        pass
    finally:
        # Crash-only: hard exit to release aiosqlite worker thread.
        os._exit(0)
    return 0


if __name__ == "__main__":
    main()
