from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from jobpilot.adapters.base import PatternSiteAdapter

if TYPE_CHECKING:
    from patchright.async_api import Page

logger = logging.getLogger(__name__)


class NaukriAdapter(PatternSiteAdapter):
    name = "naukri"
    ats_name = "naukri"
    url_patterns = ("naukri.com",)
    priority = 6

    def detect(self, url: str) -> bool:
        lowered = url.lower()
        return "naukri.com" in lowered and ("/job-listings" in lowered or "/job/" in lowered or "jobid" in lowered)

    async def prepare(self, page: Page) -> None:
        """Click Naukri's own Apply (not 'Apply on company site') when shown."""
        for sel in ("button#apply-button", "button.apply-button", 'button:has-text("Apply")'):
            try:
                loc = page.locator(sel).first
                if await loc.count() and await loc.is_visible():
                    text = (await loc.inner_text()).strip().lower()
                    if text in ("apply", "apply now", "easy apply"):
                        await loc.click(timeout=5000)
                        await page.wait_for_timeout(1500)
                        return
            except Exception:
                continue
