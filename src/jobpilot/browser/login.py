"""Visible browser on the JobPilot profile so the user can log in / create an account once."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import urlparse

from jobpilot import activity
from jobpilot.browser.session import BrowserSession


async def _session(url: str, timeout_min: int) -> str:
    session = BrowserSession(headless=False, wait_s=60)
    await session.start()
    try:
        page = await session.fresh_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=90_000)
        activity.log("Browser open: log in or create the account there, then close the window (cookies are saved)")
        deadline = time.monotonic() + timeout_min * 60
        while session.context.pages:
            if time.monotonic() > deadline:
                activity.log(f"Login browser closed after {timeout_min} min", "warn")
                return "timeout"
            activity.check_cancel()
            await asyncio.sleep(2)
        return "closed"
    finally:
        await session.stop()


def open_login_browser(url: str, *, timeout_min: int = 20, task_id: int | None = None) -> dict[str, Any]:
    host = urlparse(url).netloc or url
    with activity.task("browser", f"Login browser: {host}", task_id=task_id) as summary:
        summary["result"] = asyncio.run(_session(url, timeout_min))
        summary["url"] = url
    return dict(summary)
