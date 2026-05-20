"""aether CLI - kernel boot + utility commands.

Usage:
    python -m aether run --message "Hello" --session demo
    python -m aether list-capabilities
    python -m aether list-plugins
    python -m aether audit-tail
    python -m aether serve            # keep the kernel running (for triggers)
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from aether.config_loader import load_config_file, merge_config, resolved_path
from aether.kernel.agent_loop import AgentLoop
from aether.kernel.capability_bus import CapabilityBus
from aether.kernel.kernel_api import KernelAPI
from aether.kernel.mcp_client import MCPRuntime
from aether.kernel.plugin_substrate import PluginSubstrate
from aether.kernel.policy_guard import ActionValidator, BudgetTracker
from aether.kernel.session_runtime import SessionRuntime
from aether.kernel.substrate import Substrate


def _default_data_dir() -> Path:
    return Path(os.environ.get("AETHER_DATA_DIR", str(Path.home() / ".aether")))


def _default_plugins_dir() -> Path:
    env = os.environ.get("AETHER_PLUGINS_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "plugins"


class Kernel:
    """Container holding the wired-up 6-layer kernel."""

    def __init__(
        self,
        data_dir: Path | None = None,
        plugins_dir: Path | None = None,
        config: dict | None = None,
        config_path: Path | str | None = None,
    ) -> None:
        self.data_dir = data_dir or _default_data_dir()
        self.plugins_dir = plugins_dir or _default_plugins_dir()
        # Resolve and merge config. Resolution order (in config_loader.py):
        # --config > $AETHER_CONFIG > ./aether.yaml > ~/.aether/config.yaml.
        self.config_path = resolved_path(config_path)
        file_cfg = load_config_file(config_path)
        self.config = merge_config(file_cfg, config)

        self.substrate = Substrate(self.data_dir)
        self.bus = CapabilityBus()
        self.budget = BudgetTracker(self.substrate)
        self.api = KernelAPI(self.substrate, self.bus, self.budget, config=self.config)
        self.mcp_runtime = MCPRuntime(self.substrate)
        self.plugin_substrate = PluginSubstrate(
            self.substrate, self.api, mcp_runtime=self.mcp_runtime
        )
        self.agent_loop = AgentLoop(
            self.substrate, self.bus, ActionValidator(), min_trust="experimental"
        )
        self.session_runtime = SessionRuntime(self.substrate)
        self.session_runtime.set_agent_loop(self.agent_loop)

    async def boot(self, restore: bool = True) -> None:
        await self.substrate.startup()
        # Wire incoming-message bridge BEFORE plugins start so an early
        # incoming message can't slip through unhandled.
        bridge = self.api._for_plugin("kernel-bridge")
        sr = self.session_runtime

        async def _on_incoming_message(**payload):
            # Compose a stable session id per (channel, chat).
            chan = payload.get("source") or payload.get("channel") or "incoming"
            chat = payload.get("chat_id", "default")
            session_id = f"{chan}:{chat}"
            await sr.submit(session_id, "incoming_message", payload)

        bridge.on("incoming_message", _on_incoming_message)

        await self.plugin_substrate.discover_and_load(self.plugins_dir)
        if restore:
            await self.session_runtime.restore_from_checkpoint()


async def cmd_run(args: argparse.Namespace) -> int:
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot()
    await kernel.session_runtime.submit(args.session, "msg", {"text": args.message})
    await kernel.session_runtime.wait_idle(timeout=120)
    msgs = await kernel.substrate.load_messages(args.session, limit=10)
    last_assistant = next(
        (m for m in reversed(msgs) if m["role"] == "assistant"), None
    )
    if last_assistant:
        print(last_assistant["content"])
        return 0
    print("(no response)", file=sys.stderr)
    return 1


async def cmd_list_capabilities(args: argparse.Namespace) -> int:
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot(restore=False)
    caps = kernel.bus.list_capabilities()
    if not caps:
        print("(no capabilities registered)")
        return 0
    for c in caps:
        provs = [
            f"{p.plugin_name}@{p.version}[{p.trust_level}]"
            for p in kernel.bus._providers.get(c, [])
        ]
        print(f"{c:<24} {', '.join(provs)}")
    return 0


async def cmd_list_plugins(args: argparse.Namespace) -> int:
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot(restore=False)
    for p in kernel.plugin_substrate._plugins.values():
        marker = "OK " if p.state.value == "running" else "ERR"
        err = f"  ({p.error})" if p.error else ""
        print(f"[{marker}] {p.manifest.name:<24} {p.manifest.version}  {p.state.value}{err}")
    return 0


async def cmd_audit_tail(args: argparse.Namespace) -> int:
    import json as _json
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot(restore=False)
    rows = await kernel.substrate.audit_tail(args.n)
    plugin_filter = getattr(args, "plugin", None)
    for r in rows:
        if plugin_filter and plugin_filter not in r["plugin"]:
            continue
        params = r.get("params") or {}
        if isinstance(params, dict):
            params_str = _json.dumps(params, ensure_ascii=False, default=str)
        else:
            params_str = str(params)
        if not getattr(args, "full", False) and len(params_str) > 160:
            params_str = params_str[:157] + "..."
        print(
            f"{r['ts']:.3f} [{r['plugin']:<18}] {r['action']:<24} "
            f"{r['result']:<8} {params_str}"
        )
    return 0


async def cmd_serve(args: argparse.Namespace) -> int:
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot()
    cfg_origin = str(kernel.config_path) if kernel.config_path else "(no config file)"
    print(
        f"Aether kernel ready.\n"
        f"  data_dir   = {kernel.data_dir}\n"
        f"  plugins_dir= {kernel.plugins_dir}\n"
        f"  config     = {cfg_origin}",
    )
    # Run until SIGINT
    await asyncio.Event().wait()
    return 0


async def cmd_mcp_server(args: argparse.Namespace) -> int:
    """Expose Aether over stdio MCP so external MCP-aware clients can drive it."""
    from aether.mcp_server import run_server
    await run_server(config_path=getattr(args, "config", None))
    return 0


async def cmd_install_plugin(args: argparse.Namespace) -> int:
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot(restore=False)
    src = Path(args.path).expanduser().resolve()
    rec = await kernel.plugin_substrate.install_plugin(src, kernel.plugins_dir)
    print(f"installed {rec.manifest.name} {rec.manifest.version} ({rec.state.value})")
    if rec.error:
        print(f"  error: {rec.error}", file=sys.stderr)
        return 1
    return 0


async def cmd_uninstall_plugin(args: argparse.Namespace) -> int:
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot(restore=False)
    ok = await kernel.plugin_substrate.uninstall_plugin(args.name, delete_files=args.delete)
    print("uninstalled" if ok else "plugin not loaded")
    return 0 if ok else 1


async def cmd_upgrade_plugin(args: argparse.Namespace) -> int:
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot(restore=False)
    src = Path(args.path).expanduser().resolve()
    rec = await kernel.plugin_substrate.upgrade_plugin(src, kernel.plugins_dir)
    print(f"upgraded {rec.manifest.name} → {rec.manifest.version}")
    return 0


async def cmd_rollback_plugin(args: argparse.Namespace) -> int:
    kernel = Kernel(config_path=getattr(args, "config", None))
    await kernel.boot(restore=False)
    rec = await kernel.plugin_substrate.rollback_plugin(args.name, kernel.plugins_dir)
    if rec is None:
        print("nothing to roll back")
        return 1
    print(f"rolled back to {rec.manifest.name} {rec.manifest.version}")
    return 0


async def cmd_gateway(args: argparse.Namespace) -> int:
    """Run as a remote Gateway hosting OOP plugins over HTTP MCP."""
    import uvicorn
    from aether.gateway import Gateway, build_app

    plugins_dir = Path(args.plugins_dir).expanduser() if args.plugins_dir else _default_plugins_dir()
    data_dir = (
        Path(args.data_dir).expanduser()
        if args.data_dir
        else Path.home() / ".aether-gateway"
    )
    gw = Gateway(plugins_dir, data_dir, token=args.token)
    app = build_app(gw)
    config = uvicorn.Config(app, host=args.host, port=args.port, log_level="info")
    server = uvicorn.Server(config)
    print(f"aether-gateway listening on {args.host}:{args.port} (plugins_dir={plugins_dir})",
          file=sys.stderr)
    await server.serve()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aether", description="Project Aether kernel CLI")
    p.add_argument(
        "--config",
        default=None,
        help="Path to a YAML config (default: ~/.aether/config.yaml or $AETHER_CONFIG)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="One-shot message → agent loop → print response")
    p_run.add_argument("--message", "-m", required=True)
    p_run.add_argument("--session", "-s", default="cli")
    p_run.set_defaults(func=cmd_run)

    p_lc = sub.add_parser("list-capabilities", help="Show registered capabilities")
    p_lc.set_defaults(func=cmd_list_capabilities)

    p_lp = sub.add_parser("list-plugins", help="Show plugin load status")
    p_lp.set_defaults(func=cmd_list_plugins)

    p_at = sub.add_parser("audit-tail", help="Show recent audit log entries")
    p_at.add_argument("-n", type=int, default=50)
    p_at.add_argument("--plugin", help="Only show rows whose plugin name contains this string")
    p_at.add_argument("--full", action="store_true", help="Show full params (no truncation)")
    p_at.set_defaults(func=cmd_audit_tail)

    p_serve = sub.add_parser("serve", help="Run the kernel until SIGINT (for triggers)")
    p_serve.set_defaults(func=cmd_serve)

    p_mcp = sub.add_parser(
        "mcp-server",
        help="Expose Aether as a stdio MCP server (point Claude Desktop / Cursor here)",
    )
    p_mcp.set_defaults(func=cmd_mcp_server)

    p_install = sub.add_parser("install", help="Install a plugin directory at runtime")
    p_install.add_argument("path", help="Path to the plugin directory (contains plugin.yaml)")
    p_install.set_defaults(func=cmd_install_plugin)

    p_uninstall = sub.add_parser("uninstall", help="Remove a loaded plugin")
    p_uninstall.add_argument("name")
    p_uninstall.add_argument("--delete", action="store_true",
                             help="Also move files to .trash/ (default: keep on disk)")
    p_uninstall.set_defaults(func=cmd_uninstall_plugin)

    p_upgrade = sub.add_parser("upgrade", help="Upgrade a loaded plugin from a new directory")
    p_upgrade.add_argument("path", help="Path to the new plugin directory")
    p_upgrade.set_defaults(func=cmd_upgrade_plugin)

    p_rollback = sub.add_parser("rollback", help="Restore the last trashed version of a plugin")
    p_rollback.add_argument("name")
    p_rollback.set_defaults(func=cmd_rollback_plugin)

    p_gw = sub.add_parser(
        "gateway",
        help="Run as an Aether Gateway (host OOP plugins, serve them over HTTP MCP)",
    )
    p_gw.add_argument("--plugins-dir", default=None)
    p_gw.add_argument("--data-dir", default=None)
    p_gw.add_argument("--host", default="0.0.0.0")
    p_gw.add_argument("--port", type=int, default=9000)
    p_gw.add_argument("--token", default=None)
    p_gw.set_defaults(func=cmd_gateway)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    code = asyncio.run(args.func(args))
    sys.stdout.flush()
    sys.stderr.flush()
    # Crash-only model: hard-exit instead of letting Python's threading
    # module wait for non-daemon worker threads (e.g. aiosqlite's). This
    # is equivalent to how the kernel is intended to terminate in
    # production — by signal, not by graceful shutdown.
    os._exit(code or 0)


if __name__ == "__main__":
    main()
