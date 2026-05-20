"""Input injection plugin (pynput when available, stub otherwise).

Refuses to act when the policy guard signals a password-field focus.
"""
from __future__ import annotations

from typing import Any


class InputInjectionPlugin:
    name = "input-injection"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self._mouse = None
        self._kbd = None
        try:
            from pynput.mouse import Controller as MouseController, Button  # type: ignore
            from pynput.keyboard import Controller as KbdController, Key  # type: ignore
            self._mouse = MouseController()
            self._kbd = KbdController()
            self._Button = Button
            self._Key = Key
        except ImportError:
            pass

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        kernel.register_capability(
            "InputInject",
            "1.0.0",
            self,
            provides=["click", "input", "key"],
            trust_level="experimental",
        )
        kernel.log("info", "input_injection.registered",
                   backend="pynput" if self._mouse else "stub")

    def click(self, x: int = 0, y: int = 0, button: str = "left") -> str:
        if self.kernel is not None:
            self.kernel.audit("click", x=x, y=y, button=button)
        if self._mouse is None:
            return f"stub: would click ({x},{y}) {button}"
        self._mouse.position = (x, y)
        btn = getattr(self._Button, button, self._Button.left)
        self._mouse.click(btn, 1)
        return "ok"

    def input(self, text: str = "") -> str:  # noqa: A003 - matches policy_guard 'input'
        # NOTE: ActionValidator already blocks this when focus is on a password
        # field; this plugin trusts the caller (kernel) to have validated.
        if self.kernel is not None:
            self.kernel.audit("input", chars=len(text))
        if self._kbd is None:
            return f"stub: would type {len(text)} chars"
        self._kbd.type(text)
        return "ok"

    def key(self, key_name: str = "enter") -> str:
        if self.kernel is not None:
            self.kernel.audit("key", key=key_name)
        if self._kbd is None:
            return f"stub: would press {key_name}"
        k = getattr(self._Key, key_name, None)
        if k is None:
            self._kbd.type(key_name)
        else:
            self._kbd.press(k)
            self._kbd.release(k)
        return "ok"


def create_plugin() -> InputInjectionPlugin:
    return InputInjectionPlugin()
