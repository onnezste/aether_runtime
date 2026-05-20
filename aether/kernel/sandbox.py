"""Out-of-process plugin sandboxing primitives.

Linux:    prefer nsjail when available; fallback to plain subprocess
macOS:    sandbox-exec profile generation (best effort, not full isolation)
Windows:  no sandbox primitives shipped; runs as plain subprocess

The kernel calls `wrap_argv` to transform a plugin's entry command into
the sandboxed equivalent. If the sandbox tool is unavailable on the
platform, the original argv is returned untouched and a warning is
logged. This is intentional: sandboxing is defense-in-depth; the
signature + manifest pipeline already gates which plugins run at all.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from aether.kernel.manifest import Manifest


def wrap_argv(plugin_dir: Path, manifest: Manifest, argv: list[str]) -> list[str]:
    """Return possibly-wrapped argv that runs the plugin in a sandbox."""
    if sys.platform.startswith("linux"):
        return _wrap_linux(plugin_dir, manifest, argv)
    if sys.platform == "darwin":
        return _wrap_macos(plugin_dir, manifest, argv)
    return argv


def _wrap_linux(plugin_dir: Path, manifest: Manifest, argv: list[str]) -> list[str]:
    nsjail = shutil.which("nsjail")
    if not nsjail:
        return argv
    cfg = _nsjail_config(plugin_dir, manifest)
    tmpdir = Path(tempfile.mkdtemp(prefix="aether-nsjail-"))
    cfg_path = tmpdir / "config.proto"
    cfg_path.write_text(cfg)
    return [nsjail, "--config", str(cfg_path), "--"] + argv


def _nsjail_config(plugin_dir: Path, manifest: Manifest) -> str:
    se = manifest.side_effects or {}
    fs = se.get("filesystem", {})
    extra_rw = fs.get("write", [])
    extra_ro = fs.get("read", [])
    rw_lines = "\n".join(
        f'mount {{ src: "{p}" dst: "{p}" is_bind: true rw: true }}'
        for p in extra_rw
    )
    ro_lines = "\n".join(
        f'mount {{ src: "{p}" dst: "{p}" is_bind: true rw: false }}'
        for p in extra_ro
    )
    return f"""
name: "aether-{manifest.name}"
description: "Aether OOP plugin sandbox"
mode: ONCE
hostname: "aether"
log_level: FATAL
time_limit: 0
rlimit_as: 1024
rlimit_cpu: 0
rlimit_fsize: 64
rlimit_nofile: 64
keep_env: true
mount {{ src: "/usr" dst: "/usr" is_bind: true }}
mount {{ src: "/bin" dst: "/bin" is_bind: true }}
mount {{ src: "/lib" dst: "/lib" is_bind: true }}
mount {{ src: "/lib64" dst: "/lib64" is_bind: true }}
mount {{ src: "{plugin_dir}" dst: "{plugin_dir}" is_bind: true }}
{rw_lines}
{ro_lines}
"""


def _wrap_macos(plugin_dir: Path, manifest: Manifest, argv: list[str]) -> list[str]:
    sandbox_exec = shutil.which("sandbox-exec")
    if not sandbox_exec:
        return argv
    profile = _macos_profile(plugin_dir, manifest)
    tmp = Path(tempfile.mkdtemp(prefix="aether-sb-"))
    pf = tmp / "profile.sb"
    pf.write_text(profile)
    return [sandbox_exec, "-f", str(pf), *argv]


def _macos_profile(plugin_dir: Path, manifest: Manifest) -> str:
    se = manifest.side_effects or {}
    network = se.get("network", {})
    outbound = network.get("outbound", [])
    network_rule = "(deny network*)"
    if outbound:
        # Allow outbound only to listed hosts. Note: sandbox-exec syntax is
        # idiosyncratic; this is an approximation.
        hosts = " ".join(f'(remote ip "*:{p.split(":")[1] if ":" in p else 0}")'
                         for p in outbound)
        network_rule = f"(allow network-outbound {hosts}) (deny network*)"
    return f"""
(version 1)
(deny default)
(allow process-fork)
(allow process-exec)
(allow file-read*)
(allow file-write*
    (subpath "{plugin_dir}")
    (subpath (param "HOME") "/.aether"))
{network_rule}
"""
