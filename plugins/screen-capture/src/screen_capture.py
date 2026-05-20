"""Screen capture plugin (mss when available; stub on other systems)."""
from __future__ import annotations

import io
from typing import Any


class ScreenCapturePlugin:
    name = "screen-capture"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self._mss = None
        try:
            import mss  # type: ignore
            self._mss = mss
        except ImportError:
            pass  # graceful fallback

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        kernel.register_capability(
            "ScreenCapture",
            "1.0.0",
            self,
            provides=["capture", "capture_region"],
            trust_level="experimental",
        )
        kernel.log("info", "screen_capture.registered",
                   backend="mss" if self._mss else "stub")

    def capture(self) -> bytes:
        if self.kernel is not None:
            self.kernel.audit("capture", region="full_screen")
        if self._mss is None:
            return b""  # stub
        with self._mss.mss() as sct:
            mon = sct.monitors[0]
            img = sct.grab(mon)
            from mss.tools import to_png
            return to_png(img.rgb, img.size)

    def capture_region(self, x: int, y: int, width: int, height: int) -> bytes:
        if self.kernel is not None:
            self.kernel.audit("capture_region", x=x, y=y, w=width, h=height)
        if self._mss is None:
            return b""
        with self._mss.mss() as sct:
            img = sct.grab({"left": x, "top": y, "width": width, "height": height})
            from mss.tools import to_png
            return to_png(img.rgb, img.size)


def create_plugin() -> ScreenCapturePlugin:
    return ScreenCapturePlugin()
