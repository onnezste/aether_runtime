"""Gateway tests: in-process FastAPI app + HTTP MCP client integration."""
from __future__ import annotations

import shutil
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from aether.gateway import Gateway, build_app
from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.manifest import Manifest
from aether.kernel.mcp_http_client import HTTPMCPClient
from aether.kernel.substrate import Substrate
from aether.kernel.policy_guard import BudgetTracker


REPO = Path(__file__).resolve().parents[1]
PLUGINS = REPO / "plugins"


@pytest.fixture
def gateway_plugins_dir(tmp_path: Path) -> Path:
    """Gateway only hosts OOP plugins; copy filesystem-mcp + telegram-channel."""
    root = tmp_path / "gw-plugins"
    root.mkdir()
    shutil.copytree(PLUGINS / "filesystem-mcp", root / "filesystem-mcp")
    return root


def test_gateway_boot_and_health(
    gateway_plugins_dir: Path, tmp_path: Path
) -> None:
    gw = Gateway(gateway_plugins_dir, tmp_path / "gw-data", token=None)
    app = build_app(gw)
    with TestClient(app) as c:
        r = c.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        names = {h["name"] for h in body["hosted"]}
        assert "filesystem-mcp" in names


def test_gateway_dispatches_tools_list(
    gateway_plugins_dir: Path, tmp_path: Path
) -> None:
    gw = Gateway(gateway_plugins_dir, tmp_path / "gw-data")
    app = build_app(gw)
    with TestClient(app) as c:
        r = c.post(
            "/mcp/filesystem-mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert r.status_code == 200
        data = r.json()
        names = {t["name"] for t in data["result"]["tools"]}
        assert {"read_file", "write_file", "list_dir"} <= names


def test_gateway_tools_call_round_trip(
    gateway_plugins_dir: Path, tmp_path: Path
) -> None:
    gw = Gateway(gateway_plugins_dir, tmp_path / "gw-data")
    app = build_app(gw)
    with TestClient(app) as c:
        target = tmp_path / "from-gw.txt"
        c.post("/mcp/filesystem-mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "write_file", "arguments": {
                "path": str(target), "content": "remote",
            }},
        })
        assert target.read_text() == "remote"


def test_gateway_token_required(
    gateway_plugins_dir: Path, tmp_path: Path
) -> None:
    gw = Gateway(gateway_plugins_dir, tmp_path / "gw-data", token="secret")
    app = build_app(gw)
    with TestClient(app) as c:
        r = c.post(
            "/mcp/filesystem-mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert r.status_code == 401
        r2 = c.post(
            "/mcp/filesystem-mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Authorization": "Bearer secret"},
        )
        assert r2.status_code == 200


def test_gateway_unknown_plugin_returns_error(
    gateway_plugins_dir: Path, tmp_path: Path
) -> None:
    gw = Gateway(gateway_plugins_dir, tmp_path / "gw-data")
    app = build_app(gw)
    with TestClient(app) as c:
        r = c.post(
            "/mcp/nonexistent",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert r.status_code == 200
        assert "error" in r.json()


async def test_http_mcp_client_against_gateway(
    gateway_plugins_dir: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end: HTTPMCPClient talks to Gateway in-process via httpx."""
    gw = Gateway(gateway_plugins_dir, tmp_path / "gw-data")
    app = build_app(gw)
    with TestClient(app) as tc:
        # Replace httpx.AsyncClient inside the HTTP client with one that
        # routes through the TestClient.
        class _PatchedAsync:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a, **kw):
                return False
            async def post(self, url: str, json=None, headers=None):
                resp = tc.post(url.replace("http://gw", ""), json=json,
                               headers=headers or {})
                # Wrap into an httpx-like response
                class R:
                    status_code = resp.status_code
                    def raise_for_status(self):
                        if resp.status_code >= 400:
                            raise httpx.HTTPStatusError("e", request=None, response=resp)
                    def json(self_inner):
                        return resp.json()
                return R()

        monkeypatch.setattr(httpx, "AsyncClient", _PatchedAsync)

        client = HTTPMCPClient("http://gw/mcp/filesystem-mcp", "filesystem-mcp")
        await client.handshake()
        assert "read_file" in client.tools
        target = tmp_path / "via-client.txt"
        out = await client.call_tool("write_file", {
            "path": str(target), "content": "hi-from-client",
        })
        assert "wrote" in out
        assert target.read_text() == "hi-from-client"


def test_manifest_accepts_http_mcp_entry(tmp_path: Path) -> None:
    """plugin.yaml with entry.type http-mcp + url passes schema."""
    from aether.kernel.manifest import load_manifest
    pd = tmp_path / "remote-plug"
    pd.mkdir()
    pd.joinpath("plugin.yaml").write_text(
        "name: remote-plug\n"
        "version: 1.0.0\n"
        "schema_version: 1\n"
        "maintainer:\n"
        "  name: t\n"
        "  public_key: 'ed25519:00'\n"
        "license: Apache-2.0\n"
        "plugin_type: out-of-process\n"
        "capability_class: mcp-server\n"
        "intent:\n"
        "  primary: remote test\n"
        "keywords: [test]\n"
        "provides: ['Tools:1.0']\n"
        "platforms:\n"
        "  supported: [linux-x64, linux-arm64, macos-x64, macos-arm64, windows-x64]\n"
        "entry:\n"
        "  type: http-mcp\n"
        "  url: http://gateway:9000/mcp/remote-plug\n"
        "  token: mySecret\n"
        "audit:\n"
        "  level: experimental\n"
    )
    m = load_manifest(pd)
    assert m.entry["type"] == "http-mcp"
    assert m.entry["url"].endswith("/mcp/remote-plug")
