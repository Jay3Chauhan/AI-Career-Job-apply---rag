from __future__ import annotations

import asyncio
import logging
import random
import re
import threading
import time
from pathlib import Path
from typing import Any

from patchright.async_api import BrowserContext, Page, Playwright, async_playwright

from jobpilot.config_loader import load_search
from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)

# One Chrome process per profile: tasks in this process take turns, other processes are detected via Chrome's lock.
_PROFILE_LOCKS: dict[str, threading.Lock] = {}
_PROFILE_GUARD = threading.Lock()
_PROFILE_IN_USE_RE = re.compile(
    r"existing browser session|profile (is )?already in use|ProcessSingleton|SingletonLock", re.I
)


class ProfileBusy(RuntimeError):
    """The persistent browser profile is held by another window or task."""


def _profile_lock(path: Path) -> threading.Lock:
    key = str(path.resolve()).lower()
    with _PROFILE_GUARD:
        return _PROFILE_LOCKS.setdefault(key, threading.Lock())


def _check_cancel() -> None:
    from jobpilot.activity import check_cancel

    check_cancel()


def _note(msg: str) -> None:
    try:
        from jobpilot.activity import log

        log(msg, "warn")
    except Exception:
        logger.warning(msg)


def run_sync(coro: Any) -> Any:
    """Run an async coroutine from synchronous code."""
    return asyncio.run(coro)


class BrowserSession:
    """Patchright persistent browser context for job applications."""

    def __init__(self, *, headless: bool | None = None, slow_mo: int = 75, wait_s: float = 900) -> None:
        settings = get_settings()
        self._headless = settings.headless if headless is None else headless
        self._slow_mo = slow_mo
        self._profile_dir = settings.browser_profile_dir
        self._wait_s = wait_s
        self._lease: threading.Lock | None = None
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            raise RuntimeError("BrowserSession not started; call start() first")
        return self._context

    async def _acquire_lease(self, deadline: float) -> None:
        lease = _profile_lock(self._profile_dir)
        warned = False
        while not lease.acquire(blocking=False):
            if not warned:
                _note("Waiting for the browser — another JobPilot task is using it")
                warned = True
            if time.monotonic() > deadline:
                raise ProfileBusy("Another JobPilot task kept the browser busy; try again when it finishes")
            _check_cancel()
            await asyncio.sleep(2)
        self._lease = lease

    def _release_lease(self) -> None:
        if self._lease is not None:
            self._lease.release()
            self._lease = None

    async def _launch(self, launch_args: dict[str, Any]) -> BrowserContext:
        assert self._playwright is not None
        last_err: Exception | None = None
        for channel in ("chrome", "msedge", "chromium", None):
            try:
                kwargs = {**launch_args, **({"channel": channel} if channel else {})}
                ctx = await self._playwright.chromium.launch_persistent_context(**kwargs)
                logger.info("Browser launched with channel=%s", channel or "bundled")
                return ctx
            except Exception as exc:
                if _PROFILE_IN_USE_RE.search(str(exc)):
                    raise ProfileBusy(str(exc)) from exc
                last_err = exc
                logger.debug("Channel %s unavailable: %s", channel, exc)
        raise RuntimeError(f"No usable browser (install Google Chrome): {last_err}")

    async def start(self) -> None:
        if self._context is not None:
            return
        deadline = time.monotonic() + self._wait_s
        await self._acquire_lease(deadline)
        try:
            self._playwright = await async_playwright().start()
            launch_args: dict[str, Any] = {
                "user_data_dir": str(self._profile_dir),
                "headless": self._headless,
                "slow_mo": self._slow_mo,
                "viewport": {"width": 1366, "height": 900},
                "locale": "en-US",
            }
            warned = False
            while True:
                try:
                    self._context = await self._launch(launch_args)
                    break
                except ProfileBusy:
                    if time.monotonic() > deadline:
                        raise ProfileBusy(
                            "The JobPilot browser window (login window) is still open — close it, then retry"
                        ) from None
                    if not warned:
                        _note("The JobPilot browser window is open (login window?) — close it and the run continues")
                        warned = True
                    _check_cancel()
                    await asyncio.sleep(3)
        except BaseException:
            await self.stop()
            raise
        if self._context.pages:
            self._page = self._context.pages[0]
        else:
            self._page = await self._context.new_page()

    async def stop(self) -> None:
        try:
            if self._context is not None:
                try:
                    await self._context.close()
                except Exception:
                    logger.debug("context close failed", exc_info=True)
                self._context = None
                self._page = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None
        finally:
            self._release_lease()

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