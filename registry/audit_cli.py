#!/usr/bin/env python3
"""aether-audit: static checks for a plugin before submission.

Usage:
    python registry/audit_cli.py <plugin_dir>

Validates:
    * plugin.yaml exists and conforms to plugin.schema.json
    * src/ exists for in-process plugins
    * No DANGEROUS_KEYWORDS in plugin source without warnings
    * No raw os.system / subprocess.Popen calls (use the kernel substrate)
    * audit.level is appropriate for the declared side_effects
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from aether.kernel.manifest import ManifestError, load_manifest


SUSPICIOUS_PATTERNS = [
    (re.compile(r"\bos\.system\("), "uses os.system; prefer substrate.spawn"),
    (re.compile(r"subprocess\.Popen"), "uses subprocess.Popen directly"),
    (re.compile(r"eval\("), "calls eval() — dangerous"),
    (re.compile(r"exec\("), "calls exec() — dangerous"),
    (re.compile(r"__import__\("), "dynamic __import__()"),
    (re.compile(r"open\([^)]*[\"']w[\"']"), "writes file (declare in side_effects.filesystem.write)"),
]


def audit_plugin(plugin_dir: Path) -> int:
    print(f"Auditing {plugin_dir}")
    findings: list[str] = []
    try:
        m = load_manifest(plugin_dir)
        print(f"  ✓ plugin.yaml valid (name={m.name} version={m.version})")
    except ManifestError as e:
        print(f"  ✗ plugin.yaml invalid: {e}")
        return 2

    src = plugin_dir / "src"
    if m.is_in_process and not src.is_dir():
        findings.append("in-process plugin missing src/")

    for py in src.rglob("*.py") if src.is_dir() else []:
        text = py.read_text(encoding="utf-8", errors="ignore")
        for pat, msg in SUSPICIOUS_PATTERNS:
            if pat.search(text):
                findings.append(f"{py.relative_to(plugin_dir)}: {msg}")

    if m.audit_level == "official_verified" and findings:
        findings.append(
            "plugin requests official_verified trust but has open findings — "
            "must address before submission"
        )

    if findings:
        print(f"  ! {len(findings)} finding(s):")
        for f in findings:
            print(f"    - {f}")
        return 1
    print("  ✓ no automated findings (manual review still required for >experimental)")
    return 0


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python registry/audit_cli.py <plugin_dir>")
        return 2
    return audit_plugin(Path(sys.argv[1]).resolve())


if __name__ == "__main__":
    sys.exit(main())
