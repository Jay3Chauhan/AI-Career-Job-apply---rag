from __future__ import annotations

import asyncio
import logging
import random
from pathlib import Path
from typing import Any

from patchright.async_api import BrowserContext, Page, Playwright, async_playwright

from jobpilot.config_loader import load_search
from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)


def run_sync(coro: Any) -> Any:
    """Run an async coroutine from synchronous code."""
    return asyncio.run(coro)


class BrowserSession:
    """Patchright persistent browser context for job applications."""

    def __init__(self, *, headless: bool | None = None, slow_mo: int = 75) -> None:
        settings = get_settings()
        self._headless = settings.headless if headless is None else headless
        self._slow_mo = slow_mo
        self._profile_dir = settings.browser_profile_dir
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            raise RuntimeError("BrowserSession not started; call start() first")
        return self._context

    async def start(self) -> None:
        if self._context is not None:
            return
        self._playwright = await async_playwright().start()
        launch_args: dict[str, Any] = {
            "user_data_dir": str(self._profile_dir),
            "headless": self._headless,
            "slow_mo": self._slow_mo,
            "viewport": {"width": 1366, "height": 900},
            "locale": "en-US",
        }
        last_err: Exception | None = None
        for channel in ("chrome", "msedge", "chromium"):
            try:
                self._context = await self._playwright.chromium.launch_persistent_context(
                    channel=channel,
                    **launch_args,
                )
                logger.info("Browser launched with channel=%s", channel)
                break
            except Exception as exc:
                last_err = exc
                logger.debug("Channel %s unavailable: %s", channel, exc)
        if self._context is None:
            self._context = await self._playwright.chromium.launch_persistent_context(
                **launch_args,
            )
        if self._context.pages:
            self._page = self._context.pages[0]
        else:
            self._page = await self._context.new_page()

    async def stop(self) -> None:
        if self._context is not None:
            await self._context.close()
            self._context = None
            self._page = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None

    async def new_page(self) -> Page:
        self._page = await self.context.new_page()
        return self._page

    async def fresh_page(self) -> Page:
        """One clean tab per job: close leftovers (popups, new-tab apply links)."""
        pages = list(self.context.pages)
        keep = pages[0] if pages else await self.context.new_page()
        for extra in pages[1:]:
            try:
                await extra.close()
            except Exception:
                pass
        try:
            await keep.goto("about:blank", timeout=10_000)
        except Exception:
            keep = await self.context.new_page()
        keep.set_default_timeout(15_000)
        self._page = keep
        return keep

    def get_page(self) -> Page:
        if self._page is None:
            raise RuntimeError("No active page; call start() or new_page()")
        return self._page

    async def screenshot(self, path: str | Path) -> Path:
        page = self.get_page()
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(dest), full_page=True)
        return dest

    async def goto(self, url: str, *, wait_until: str = "domcontentloaded") -> Page:
        page = self.get_page()
        await page.goto(url, wait_until=wait_until, timeout=90_000)
        return page

    async def wait_closed(self) -> None:
        """Block until the user closes every tab (used for manual logins)."""
        while self._context is not None and self._context.pages:
            await asyncio.sleep(1)

    async def human_delay(self, min_s: float | None = None, max_s: float | None = None) -> None:
        pacing = load_search().pacing
        lo = float(pacing.get("min_delay_seconds", 8) if min_s is None else min_s)
        hi = float(pacing.get("max_delay_seconds", 25) if max_s is None else max_s)
        if hi < lo:
            hi = lo
        await asyncio.sleep(random.uniform(lo, hi))