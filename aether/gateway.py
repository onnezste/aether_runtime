"""Aether Gateway — multiplex MCP plugins over HTTP.

A lightweight FastAPI app that:

    1. Loads a configured set of OOP MCP plugins (as subprocesses
       via the existing stdio MCPRuntime) on startup.
    2. Exposes each one at /mcp/<plugin_name> as an HTTP JSON-RPC endpoint.
    3. Optionally requires `Authorization: Bearer <token>` from clients.

Operators run this on a beefy box (LAN server, VPS, home server) and
point lightweight kernels (Pi Zero, ESP32 host) at it via
`plugin.yaml` with `entry.type: http-mcp` and `entry.url:
http://gateway-host:9000/mcp/<plugin_name>`.

Run:
    aether gateway --plugins-dir /opt/aether-plugins --port 9000 --token SECRET
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request

from aether.kernel.manifest import Manifest, load_manifest
from aether.kernel.mcp_client import MCPClient, MCPRuntime
from aether.kernel.substrate import Substrate


# --------------------------------------------------------------------------
# Gateway state
# --------------------------------------------------------------------------


class Gateway:
    """Loads OOP plugins and serves their MCP wire over HTTP."""

    def __init__(
        self,
        plugins_dir: Path,
        data_dir: Path,
        *,
        token: str | None = None,
    ) -> None:
        self.plugins_dir = plugins_dir
        self.data_dir = data_dir
        self.token = token
        self.substrate = Substrate(data_dir)
        self.runtime: MCPRuntime | None = None
        self.clients: dict[str, MCPClient] = {}
        self.manifests: dict[str, Manifest] = {}

    async def boot(self) -> None:
        await self.substrate.startup()
        self.runtime = MCPRuntime(self.substrate, sandbox=False)
        for entry in sorted(self.plugins_dir.iterdir()):
            if not entry.is_dir() or not (entry / "plugin.yaml").is_file():
                continue
            try:
                manifest = load_manifest(entry)
            except Exception as e:
                print(f"[gateway] skip {entry.name}: {e}", file=sys.stderr)
                continue
            if not manifest.is_out_of_process:
                continue
            try:
                client = await self.runtime.spawn(entry, manifest)
            except Exception as e:
                print(f"[gateway] failed to spawn {manifest.name}: {e}", file=sys.stderr)
                continue
            self.clients[manifest.name] = client
            self.manifests[manifest.name] = manifest
            print(f"[gateway] hosting {manifest.name} ({len(client.tools)} tools)",
                  file=sys.stderr)

    def check_auth(self, header: str | None) -> None:
        if not self.token:
            return
        expected = f"Bearer {self.token}"
        if header != expected:
            raise HTTPException(status_code=401, detail="bad bearer token")

    async def dispatch(self, name: str, msg: dict[str, Any]) -> dict[str, Any] | None:
        client = self.clients.get(name)
        if client is None:
            return {
                "jsonrpc": "2.0",
                "id": msg.get("id"),
                "error": {"code": -32601, "message": f"no plugin {name!r}"},
            }
        method = msg.get("method", "")
        rid = msg.get("id")
        try:
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": f"aether-gateway/{name}", "version": "1.0.0"},
                    },
                }
            if method == "tools/list":
                tools = [
                    {
                        "name": t.name,
                        "description": t.description,
                        "inputSchema": t.input_schema,
                    }
                    for t in client.tools.values()
                ]
                return {"jsonrpc": "2.0", "id": rid, "result": {"tools": tools}}
            if method == "tools/call":
                params = msg.get("params", {})
                text = await client.call_tool(
                    params.get("name", ""), params.get("arguments", {})
                )
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {"content": [{"type": "text", "text": text}], "isError": False},
                }
            if method.startswith("notifications/"):
                return None
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"unknown method: {method}"},
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"},
            }


# --------------------------------------------------------------------------
# FastAPI app factory
# --------------------------------------------------------------------------


def build_app(gateway: Gateway) -> FastAPI:
    app = FastAPI(
        title="Aether Gateway",
        version="1.0.0",
        description="Multiplexes Aether OOP plugins as HTTP MCP endpoints.",
    )

    @app.on_event("startup")
    async def _startup() -> None:
        await gateway.boot()

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "hosted": [
                {"name": n, "tools": list(c.tools.keys())}
                for n, c in gateway.clients.items()
            ],
        }

    @app.post("/mcp/{name}")
    async def mcp_endpoint(
        name: str,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> Any:
        gateway.check_auth(authorization)
        try:
            msg = await request.json()
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="invalid json")
        resp = await gateway.dispatch(name, msg)
        return resp or {}

    return app


# --------------------------------------------------------------------------
# CLI entry point
# --------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(prog="aether-gateway")
    parser.add_argument("--plugins-dir", default=str(
        Path(os.environ.get("AETHER_GATEWAY_PLUGINS", "")
             or Path.cwd() / "plugins")
    ))
    parser.add_argument("--data-dir", default=str(
        Path(os.environ.get("AETHER_GATEWAY_DATA",
                            str(Path.home() / ".aether-gateway")))
    ))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--token", default=os.environ.get("AETHER_GATEWAY_TOKEN") or None)
    args = parser.parse_args()

    import uvicorn  # imported lazily so cli help works without uvicorn installed
    gw = Gateway(Path(args.plugins_dir), Path(args.data_dir), token=args.token)
    app = build_app(gw)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
