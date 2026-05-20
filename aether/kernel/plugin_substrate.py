"""L1 — Plugin substrate.

Responsibilities:
    - Discover plugins under a root directory
    - Validate plugin.yaml (manifest.py)
    - Verify Ed25519 signatures (security.py), skipping experimental
    - Check platform support
    - Topologically sort by provides/requires
    - Load:
        * in-process: importlib with isolated `aether_plugin.<name>` namespace
        * out-of-process: spawn subprocess + MCP stdio handshake (mcp_client)
    - Track lifecycle state in substrate.plugin_state
    - Hot reload: install / uninstall / upgrade / rollback at runtime
"""
from __future__ import annotations

import asyncio
import importlib.util
import platform
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aether.kernel.kernel_api import KernelAPI
from aether.kernel.manifest import Manifest, ManifestError, load_manifest
from aether.kernel.security import SignatureError, verify_plugin
from aether.kernel.substrate import Substrate
from aether.kernel.types import PluginState

if TYPE_CHECKING:
    from aether.kernel.mcp_client import MCPClient


PLUGIN_MODULE_PREFIX = "aether_plugin"


class _MCPToolsAdapter:
    """Wrap an MCPClient so it looks like an in-process Tools:1.0 capability.

    Each MCP tool becomes a method (via __getattr__) returning a coroutine
    that proxies tools/call. The agent loop's dispatcher can then call
    ``getattr(impl, tool_name)(**args)`` uniformly.
    """

    def __init__(self, client: "MCPClient", plugin_name: str) -> None:
        self._client = client
        self._plugin = plugin_name

    @property
    def tools(self) -> list[str]:
        return list(self._client.tools.keys())

    def __getattr__(self, name: str):  # noqa: ANN001
        if name in self._client.tools:
            async def _call(**kwargs):
                return await self._client.call_tool(name, kwargs)
            return _call
        raise AttributeError(name)


class _MCPChannelAdapter(_MCPToolsAdapter):
    """Wrap an MCPClient as a MessageChannel:1.0 capability.

    The channel-specific MCP server (telegram-channel, slack-channel, …)
    exposes a "send"-like tool. We probe a known set of names so the
    `MessageChannel.send(text=..., chat_id=...)` API is uniform regardless
    of which channel is wired up.
    """

    SEND_TOOL_CANDIDATES = (
        "send_message",      # Telegram, Slack
        "send",              # generic
        "post_message",      # IRC, some MCP servers
        "send_text",         # WhatsApp variants
    )

    def __init__(self, client: "MCPClient", plugin_name: str) -> None:
        super().__init__(client, plugin_name)
        self._send_tool: str | None = None
        for candidate in self.SEND_TOOL_CANDIDATES:
            if candidate in client.tools:
                self._send_tool = candidate
                break

    async def send(
        self,
        text: str = "",
        chat_id: object | None = None,
        **extra: object,
    ) -> str:
        if not text:
            return ""
        if self._send_tool is None:
            return f"channel {self._plugin}: no send tool available"
        args: dict[str, object] = {"text": text}
        if chat_id is not None:
            args["chat_id"] = chat_id
        # Pass through any extra channel-specific args (parse_mode, etc.)
        for k, v in extra.items():
            if k in ("session_id", "payload"):
                continue  # internal kernel context; not for the wire
            args.setdefault(k, v)
        return await self._client.call_tool(self._send_tool, args)


# ----- platform detection --------------------------------------------------


def current_platform_id() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "darwin":
        return "macos-arm64" if machine in ("arm64", "aarch64") else "macos-x64"
    if system == "linux":
        if machine in ("aarch64", "arm64"):
            return "linux-arm64"
        return "linux-x64"
    if system == "windows":
        return "windows-x64"
    return f"{system}-{machine}"


# ----- loaded plugin record ------------------------------------------------


@dataclass(slots=True)
class LoadedPlugin:
    manifest: Manifest
    plugin_dir: Path
    state: PluginState = PluginState.DISCOVERED
    in_process_instance: object | None = None
    mcp_client: "MCPClient | None" = None
    error: str = ""


# ----- substrate -----------------------------------------------------------


class PluginSubstrate:
    """Loads, verifies, and runs the lifecycle of plugins."""

    def __init__(
        self,
        substrate: Substrate,
        kernel_api: KernelAPI,
        *,
        mcp_runtime: Any | None = None,  # injected at CP9; None means OOP disabled
    ) -> None:
        self._sub = substrate
        self._api = kernel_api
        self._mcp = mcp_runtime
        self._plugins: dict[str, LoadedPlugin] = {}
        self._platform = current_platform_id()

    # -- discovery ---------------------------------------------------------

    async def discover_and_load(self, plugins_root: Path) -> list[LoadedPlugin]:
        """Top-level entry point.

        Walks plugins_root for any directory containing plugin.yaml,
        validates and loads each according to its plugin_type.
        Returns the final list (including failed ones with their error).
        """
        manifests: list[tuple[Path, Manifest]] = []
        if not plugins_root.is_dir():
            self._sub.log("warning", "plugin_substrate.no_root", root=str(plugins_root))
            return []

        for plugin_dir in sorted(plugins_root.iterdir()):
            if not plugin_dir.is_dir():
                continue
            if not (plugin_dir / "plugin.yaml").is_file():
                continue
            try:
                m = load_manifest(plugin_dir)
            except ManifestError as exc:
                self._sub.log(
                    "warning",
                    "plugin_substrate.manifest_invalid",
                    plugin=plugin_dir.name,
                    error=str(exc),
                )
                continue
            manifests.append((plugin_dir, m))

        # Verify + filter
        verified: list[tuple[Path, Manifest]] = []
        for plugin_dir, m in manifests:
            rec = LoadedPlugin(manifest=m, plugin_dir=plugin_dir)
            self._plugins[m.name] = rec
            await self._sub.set_plugin_state(m.name, rec.state.value, m.version)

            # Platform check
            if self._platform not in m.platforms_supported:
                rec.error = (
                    f"current platform {self._platform!r} not in "
                    f"supported {m.platforms_supported!r}"
                )
                self._sub.log(
                    "info",
                    "plugin_substrate.platform_skip",
                    plugin=m.name,
                    platform=self._platform,
                )
                continue

            # Signature check
            try:
                verify_plugin(plugin_dir, m)
            except SignatureError as exc:
                rec.error = str(exc)
                self._sub.log(
                    "warning",
                    "plugin_substrate.signature_failed",
                    plugin=m.name,
                    error=str(exc),
                )
                continue

            rec.state = PluginState.VERIFIED
            await self._sub.set_plugin_state(m.name, rec.state.value, m.version)
            verified.append((plugin_dir, m))

        # Topological sort by provides/requires
        ordered = _topo_sort(verified)

        # Load + start each
        for plugin_dir, m in ordered:
            rec = self._plugins[m.name]
            instance = None
            try:
                if m.is_in_process:
                    instance = self._load_in_process(plugin_dir, m)
                    rec.in_process_instance = instance
                elif m.is_out_of_process:
                    if self._mcp is None:
                        rec.error = "MCP runtime not configured; OOP plugin skipped"
                        continue
                    client = await self._mcp.spawn(plugin_dir, m)
                    rec.mcp_client = client
                    self._register_oop_capabilities(client, m)
                    self._wire_oop_notifications(client, m)
                else:  # data plugin
                    pass
                rec.state = PluginState.LOADED
                await self._sub.set_plugin_state(m.name, rec.state.value, m.version)

                # in-process: pass a per-plugin KernelAPI view so audit/log
                # automatically attribute to this plugin.
                if m.is_in_process and instance is not None and hasattr(instance, "register"):
                    view = self._api._for_plugin(m.name)
                    res = instance.register(view)
                    if asyncio.iscoroutine(res):
                        await res

                rec.state = PluginState.RUNNING
                await self._sub.set_plugin_state(m.name, rec.state.value, m.version)
            except Exception as exc:
                rec.error = f"{type(exc).__name__}: {exc}"
                rec.state = PluginState.UNLOADED
                await self._sub.set_plugin_state(m.name, rec.state.value, m.version)
                self._sub.log(
                    "error",
                    "plugin_substrate.load_failed",
                    plugin=m.name,
                    error=rec.error,
                )

        return list(self._plugins.values())

    # -- loading -----------------------------------------------------------

    def _load_in_process(self, plugin_dir: Path, manifest: Manifest) -> object:
        """Import an in-process plugin under the isolated namespace prefix."""
        src_dir = plugin_dir / "src"
        if not src_dir.is_dir():
            raise FileNotFoundError(f"missing src/ in {plugin_dir}")

        snake = manifest.name.replace("-", "_")
        candidate = src_dir / f"{snake}.py"
        if not candidate.is_file():
            # Fall back to src/__init__.py
            candidate = src_dir / "__init__.py"
        if not candidate.is_file():
            raise FileNotFoundError(
                f"expected {src_dir}/{snake}.py or src/__init__.py"
            )

        module_name = f"{PLUGIN_MODULE_PREFIX}.{snake}"
        spec = importlib.util.spec_from_file_location(module_name, candidate)
        if spec is None or spec.loader is None:
            raise ImportError(f"could not build import spec for {candidate}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)

        if not hasattr(module, "create_plugin"):
            raise AttributeError(
                f"{candidate} must define `create_plugin() -> Plugin`"
            )
        return module.create_plugin()

    # -- introspection -----------------------------------------------------

    def loaded(self) -> list[LoadedPlugin]:
        return [p for p in self._plugins.values() if p.state == PluginState.RUNNING]

    def get(self, name: str) -> LoadedPlugin | None:
        return self._plugins.get(name)

    # -- hot reload --------------------------------------------------------

    async def install_plugin(
        self,
        src_dir: Path,
        plugins_root: Path,
    ) -> LoadedPlugin:
        """Copy a plugin into plugins_root and load it without a restart.

        - The source directory must contain a valid plugin.yaml.
        - If a plugin of the same name is already loaded, raises ValueError
          (use upgrade_plugin instead).
        """
        manifest = load_manifest(src_dir)
        if manifest.name in self._plugins and self._plugins[manifest.name].state == PluginState.RUNNING:
            raise ValueError(
                f"plugin {manifest.name!r} already loaded; use upgrade_plugin"
            )
        dst = plugins_root / manifest.name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src_dir, dst)
        rec = await self._verify_and_load_one(dst, manifest)
        await self._sub.audit("plugin_substrate", "install",
                              {"name": manifest.name, "version": manifest.version})
        return rec

    async def uninstall_plugin(self, name: str, *, delete_files: bool = False) -> bool:
        """Unregister capabilities and (optionally) delete the plugin directory."""
        rec = self._plugins.get(name)
        if rec is None:
            return False
        # Tear down: unregister any capability whose plugin_name matches.
        bus = self._api._bus
        for cap_name in list(bus._providers.keys()):
            bus._providers[cap_name] = [
                p for p in bus._providers[cap_name] if p.plugin_name != name
            ]
            if not bus._providers[cap_name]:
                del bus._providers[cap_name]
        # Kill any OOP subprocess.
        if rec.mcp_client is not None:
            try:
                rec.mcp_client.proc.terminate()
                await rec.mcp_client.proc.wait()
            except Exception:
                pass
        rec.state = PluginState.UNLOADED
        await self._sub.set_plugin_state(name, rec.state.value, rec.manifest.version)
        if delete_files and rec.plugin_dir.is_dir():
            trash = rec.plugin_dir.parent / ".trash"
            trash.mkdir(exist_ok=True)
            shutil.move(
                str(rec.plugin_dir),
                str(trash / f"{name}-{int(time.time())}"),
            )
        self._plugins.pop(name, None)
        await self._sub.audit("plugin_substrate", "uninstall", {"name": name})
        return True

    async def upgrade_plugin(
        self,
        src_dir: Path,
        plugins_root: Path,
    ) -> LoadedPlugin:
        """Replace an existing plugin with a newer copy.

        The old version is moved into `<plugins_root>/.trash/<name>-<ts>` and
        kept for a week before automatic cleanup (cleanup loop is the
        operator's responsibility — e.g. via cron). If install fails, the
        old version is restored.
        """
        new_manifest = load_manifest(src_dir)
        name = new_manifest.name
        dst = plugins_root / name

        trash = plugins_root / ".trash"
        trash.mkdir(exist_ok=True)
        backup = None
        if dst.exists():
            backup = trash / f"{name}-{int(time.time())}"
            shutil.move(str(dst), str(backup))

        # Uninstall the running version (in-memory)
        await self.uninstall_plugin(name, delete_files=False)

        try:
            shutil.copytree(src_dir, dst)
            rec = await self._verify_and_load_one(dst, new_manifest)
        except Exception:
            # Rollback
            if dst.exists():
                shutil.rmtree(dst)
            if backup is not None and backup.exists():
                shutil.move(str(backup), str(dst))
                old_manifest = load_manifest(dst)
                await self._verify_and_load_one(dst, old_manifest)
            raise
        await self._sub.audit("plugin_substrate", "upgrade",
                              {"name": name, "version": new_manifest.version})
        return rec

    async def rollback_plugin(
        self,
        name: str,
        plugins_root: Path,
    ) -> LoadedPlugin | None:
        """Restore the most recent trashed version of a plugin."""
        trash = plugins_root / ".trash"
        if not trash.is_dir():
            return None
        candidates = sorted(trash.glob(f"{name}-*"), reverse=True)
        if not candidates:
            return None
        old = candidates[0]
        # Remove current if running
        await self.uninstall_plugin(name, delete_files=True)
        dst = plugins_root / name
        shutil.move(str(old), str(dst))
        manifest = load_manifest(dst)
        rec = await self._verify_and_load_one(dst, manifest)
        await self._sub.audit("plugin_substrate", "rollback",
                              {"name": name, "restored_version": manifest.version})
        return rec

    async def _verify_and_load_one(
        self, plugin_dir: Path, manifest: Manifest
    ) -> LoadedPlugin:
        """Run the verify → load → register pipeline for a single plugin."""
        rec = LoadedPlugin(manifest=manifest, plugin_dir=plugin_dir)
        self._plugins[manifest.name] = rec
        if self._platform not in manifest.platforms_supported:
            rec.error = f"platform {self._platform!r} not supported"
            return rec
        verify_plugin(plugin_dir, manifest)
        rec.state = PluginState.VERIFIED
        if manifest.is_in_process:
            instance = self._load_in_process(plugin_dir, manifest)
            rec.in_process_instance = instance
            rec.state = PluginState.LOADED
            view = self._api._for_plugin(manifest.name)
            res = instance.register(view)
            if asyncio.iscoroutine(res):
                await res
        elif manifest.is_out_of_process and self._mcp is not None:
            client = await self._mcp.spawn(plugin_dir, manifest)
            rec.mcp_client = client
            self._register_oop_capabilities(client, manifest)
            self._wire_oop_notifications(client, manifest)
        rec.state = PluginState.RUNNING
        await self._sub.set_plugin_state(manifest.name, rec.state.value, manifest.version)
        return rec

    # -- OOP plugin registration helpers ----------------------------------

    def _register_oop_capabilities(self, client: "MCPClient", manifest: Manifest) -> None:
        """Honor manifest.provides — register one entry per declared capability.

        Each capability gets the right adapter:
          MessageChannel:* → _MCPChannelAdapter (knows how to `send`)
          anything else    → _MCPToolsAdapter (generic tool proxy)

        If the manifest has no `provides` list, fall back to the legacy
        "Tools:<ver>" registration so older plugins keep working.
        """
        view = self._api._for_plugin(manifest.name)
        provides = list(manifest.provides) or [f"Tools:{_short_version(manifest.version)}"]
        for spec in provides:
            try:
                cap_name, cap_ver = _split_cap(spec)
            except ValueError:
                continue  # unparseable line — skip rather than crash boot
            if cap_name == "MessageChannel":
                adapter: object = _MCPChannelAdapter(client, manifest.name)
            else:
                adapter = _MCPToolsAdapter(client, manifest.name)
            view.register_capability(
                cap_name,
                manifest.version,
                adapter,
                provides=list(client.tools.keys()),
                trust_level="experimental",
            )

    def _wire_oop_notifications(self, client: "MCPClient", manifest: Manifest) -> None:
        """Bridge MCP notifications/incoming_message → kernel-level event.

        The kernel-side Kernel.boot() subscribes to "incoming_message" and
        forwards to session_runtime. This indirection keeps L1 from having
        to import L3.
        """
        api = self._api  # shared kernel API

        async def _forward_incoming(**payload):
            await api.emit("incoming_message", source=manifest.name, **payload)

        client.on_notification("notifications/incoming_message", _forward_incoming)


def _short_version(v: str) -> str:
    """Map "1.2.3" → "1.2" so capability versions stay in Name:Major.Minor form."""
    parts = v.split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else v


# ----- topo sort -----------------------------------------------------------


_CAP_RE = re.compile(r"^([A-Z][A-Za-z0-9]+):(\d+\.\d+)$")


def _split_cap(spec: str) -> tuple[str, str]:
    m = _CAP_RE.match(spec)
    if not m:
        raise ValueError(f"bad capability spec {spec!r}")
    return m.group(1), m.group(2)


def _topo_sort(
    items: list[tuple[Path, Manifest]],
) -> list[tuple[Path, Manifest]]:
    """Sort plugins so a plugin's `requires` are loaded first.

    Missing requirements are non-fatal here (we just keep the natural order
    for those); L2 will fail at runtime if the dep is truly missing.
    """
    # name -> Manifest
    by_name = {m.name: (d, m) for d, m in items}

    # provides_cap -> name
    cap_to_name: dict[str, str] = {}
    for d, m in items:
        for prov in m.provides:
            try:
                cn, _v = _split_cap(prov)
            except ValueError:
                continue
            cap_to_name[cn] = m.name

    # Build dep graph
    deps: dict[str, set[str]] = {m.name: set() for _, m in items}
    for _, m in items:
        for req in m.requires:
            try:
                cn, _v = _split_cap(req)
            except ValueError:
                continue
            provider_name = cap_to_name.get(cn)
            if provider_name and provider_name != m.name:
                deps[m.name].add(provider_name)

    visited: set[str] = set()
    out: list[tuple[Path, Manifest]] = []

    def visit(name: str) -> None:
        if name in visited:
            return
        visited.add(name)
        for d in deps.get(name, ()):
            if d in by_name:
                visit(d)
        if name in by_name:
            out.append(by_name[name])

    for _, m in items:
        visit(m.name)
    return out
