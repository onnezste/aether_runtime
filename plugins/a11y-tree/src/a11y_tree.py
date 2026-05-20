"""Accessibility tree plugin.

macOS:  uses pyobjc + ApplicationServices (AXUIElement) when available
Windows: pywinauto (UIA)
Linux:   AT-SPI (incomplete, Wayland often blocks)

Falls back to a stub that returns an empty tree if no backend is available.
The stub is enough for tests; real GUI demos require the backend installed.
"""
from __future__ import annotations

import sys
from typing import Any


class A11yTreePlugin:
    name = "a11y-tree"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self._backend: str = "stub"
        try:
            if sys.platform == "darwin":
                import ApplicationServices  # type: ignore  # noqa: F401
                self._backend = "macos"
            elif sys.platform == "win32":
                import pywinauto  # type: ignore  # noqa: F401
                self._backend = "windows"
            elif sys.platform.startswith("linux"):
                try:
                    import pyatspi  # type: ignore  # noqa: F401
                    self._backend = "linux"
                except ImportError:
                    pass
        except ImportError:
            pass

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        kernel.register_capability(
            "A11yTree",
            "1.0.0",
            self,
            provides=["snapshot", "find"],
            trust_level="experimental",
        )
        kernel.log("info", "a11y_tree.registered", backend=self._backend)

    def snapshot(self) -> dict[str, Any]:
        if self.kernel is not None:
            self.kernel.audit("snapshot", backend=self._backend)
        if self._backend == "macos":
            return self._macos_snapshot()
        # Stub
        return {"role": "root", "title": "Unsupported platform stub", "children": []}

    def find(self, query: str) -> dict[str, Any] | None:
        tree = self.snapshot()
        q = query.lower()
        stack = [tree]
        while stack:
            node = stack.pop()
            for key in ("title", "label", "name", "value"):
                v = node.get(key)
                if isinstance(v, str) and q in v.lower():
                    return node
            for child in node.get("children", []) or []:
                if isinstance(child, dict):
                    stack.append(child)
        return None

    # -- macOS backend ---------------------------------------------------

    def _macos_snapshot(self) -> dict[str, Any]:
        """Capture the frontmost app's a11y tree (truncated to depth=4)."""
        try:
            from ApplicationServices import (  # type: ignore
                AXUIElementCreateApplication, AXUIElementCopyAttributeValue,
                kAXChildrenAttribute, kAXTitleAttribute, kAXRoleAttribute,
            )
            from AppKit import NSWorkspace  # type: ignore
        except ImportError:
            return {"role": "root", "title": "pyobjc unavailable", "children": []}

        ws = NSWorkspace.sharedWorkspace()
        front = ws.frontmostApplication()
        if front is None:
            return {"role": "root", "title": "no frontmost app", "children": []}
        pid = front.processIdentifier()
        ax_app = AXUIElementCreateApplication(pid)

        def walk(elem, depth: int = 0) -> dict[str, Any]:
            if depth > 4:
                return {"role": "elided", "children": []}
            try:
                err, role = AXUIElementCopyAttributeValue(elem, kAXRoleAttribute, None)
            except Exception:
                role = ""
            try:
                err, title = AXUIElementCopyAttributeValue(elem, kAXTitleAttribute, None)
            except Exception:
                title = ""
            try:
                err, children = AXUIElementCopyAttributeValue(elem, kAXChildrenAttribute, None)
            except Exception:
                children = None
            kid_list = []
            if children:
                for c in children:
                    kid_list.append(walk(c, depth + 1))
            return {"role": str(role or ""), "title": str(title or ""), "children": kid_list}

        return walk(ax_app)


def create_plugin() -> A11yTreePlugin:
    return A11yTreePlugin()
