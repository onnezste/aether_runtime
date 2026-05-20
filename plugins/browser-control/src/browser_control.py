"""Browser-control plugin (Playwright when available; lazy startup).

The first goto() boots a Chromium browser. Subsequent calls reuse the
same page. Refusal to run when playwright not installed.
"""
from __future__ import annotations

import asyncio
from typing import Any


class BrowserControlPlugin:
    name = "browser-control"
    version = "1.0.0"

    def __init__(self) -> None:
        self.kernel: Any | None = None
        self._pw = None  # type: ignore[assignment]
        self._browser = None  # type: ignore[assignment]
        self._page = None  # type: ignore[assignment]

    def register(self, kernel: Any) -> None:
        self.kernel = kernel
        kernel.register_capability(
            "Browser",
            "1.0.0",
            self,
            provides=["goto", "find", "click", "fill", "evaluate", "html"],
            trust_level="experimental",
        )
        kernel.log("info", "browser_control.registered")

    # --- lazy init ----------------------------------------------------

    async def _ensure(self) -> bool:
        if self._page is not None:
            return True
        try:
            from playwright.async_api import async_playwright  # type: ignore
        except ImportError:
            return False
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=True)
        self._page = await self._browser.new_page()
        return True

    # --- capability surface -------------------------------------------

    async def goto(self, url: str) -> str:
        if self.kernel is not None:
            self.kernel.audit("goto", url=url)
        if not await self._ensure():
            return "STUB: playwright not installed"
        await self._page.goto(url)
        return self._page.url

    async def html(self) -> str:
        if not await self._ensure():
            return "STUB: playwright not installed"
        return await self._page.content()

    async def find(self, selector: str) -> dict[str, Any] | None:
        if not await self._ensure():
            return None
        loc = self._page.locator(selector).first
        if not await loc.count():
            return None
        text = await loc.inner_text()
        return {"selector": selector, "text": text}

    async def click(self, selector: str) -> str:
        if self.kernel is not None:
            self.kernel.audit("click", selector=selector)
        if not await self._ensure():
            return "STUB"
        await self._page.locator(selector).first.click()
        return "ok"

    async def fill(self, selector: str, value: str) -> str:
        if self.kernel is not None:
            self.kernel.audit("fill", selector=selector, chars=len(value))
        if not await self._ensure():
            return "STUB"
        await self._page.locator(selector).first.fill(value)
        return "ok"

    async def evaluate(self, expression: str) -> Any:
        if not await self._ensure():
            return None
        return await self._page.evaluate(expression)


def create_plugin() -> BrowserControlPlugin:
    return BrowserControlPlugin()
