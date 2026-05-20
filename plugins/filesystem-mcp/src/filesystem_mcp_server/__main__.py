"""Minimal MCP server: stdio JSON-RPC 2.0 with read_file/write_file/list_dir.

Implemented from scratch (no MCP SDK dependency) so the plugin works
even when the official Python SDK isn't installed. Conforms to the
subset our internal MCPClient negotiates: initialize / tools/list /
tools/call.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


JSON_RPC = "2.0"
MCP_PROTO = "2024-11-05"


TOOLS = [
    {
        "name": "read_file",
        "description": "Read the text contents of a file",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Write text to a file (overwrites)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "list_dir",
        "description": "List entries under a directory (non-recursive)",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
]


def _text_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "read_file":
            return _text_result(Path(args["path"]).expanduser().read_text())
        if name == "write_file":
            p = Path(args["path"]).expanduser()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"])
            return _text_result(f"wrote {p} ({len(args['content'])} bytes)")
        if name == "list_dir":
            p = Path(args["path"]).expanduser()
            entries = sorted(e.name for e in p.iterdir())
            return _text_result(json.dumps(entries, ensure_ascii=False))
        return _text_result(f"unknown tool: {name}", is_error=True)
    except Exception as e:
        return _text_result(f"{type(e).__name__}: {e}", is_error=True)


def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _handle(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method", "")
    rid = msg.get("id")
    if method == "initialize":
        return {
            "jsonrpc": JSON_RPC,
            "id": rid,
            "result": {
                "protocolVersion": MCP_PROTO,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "filesystem-mcp", "version": "1.0.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": JSON_RPC, "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params", {})
        return {
            "jsonrpc": JSON_RPC,
            "id": rid,
            "result": _dispatch(params.get("name", ""), params.get("arguments", {})),
        }
    if method.startswith("notifications/"):
        return None
    return {
        "jsonrpc": JSON_RPC,
        "id": rid,
        "error": {"code": -32601, "message": f"unknown method: {method}"},
    }


def main() -> None:
    # Use readline() in a loop instead of `for line in sys.stdin`. The
    # iterator form uses block buffering on pipes, which deadlocks the
    # request/response pattern.
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = _handle(msg)
        if resp is not None:
            _send(resp)


if __name__ == "__main__":
    main()
