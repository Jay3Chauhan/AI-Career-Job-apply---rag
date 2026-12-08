from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from jobpilot.adapters.base import ApplyContext, ApplyResult, SiteAdapter

if TYPE_CHECKING:
    from patchright.async_api import Page

logger = logging.getLogger(__name__)


class LinkedInAdapter(SiteAdapter):
    name = "linkedin"
    priority = 5

    def detect(self, url: str) -> bool:
        lowered = url.lower()
        return "linkedin.com" in lowered and ("/jobs" in lowered or "currentjobid=" in lowered)

    def detect_ats(self, url: str) -> str:
        return "linkedin" if self.detect(url) else ""

    def application_url(self, url: str) -> str:
        job_id = linkedin_job_id_from_url(url)
        return f"https://www.linkedin.com/jobs/view/{job_id}/" if job_id else url

    async def _external_apply_url(self, page: Page) -> str:
        """LinkedIn 'Apply' (not Easy Apply) links out to the company ATS."""
        for sel in ('a:has-text("Apply on company website")', "a.jobs-apply-button", 'a[data-tracking-control-name*="apply"]'):
            try:
                loc = page.locator(sel).first
                if await loc.count() and await loc.is_visible():
                    href = await loc.get_attribute("href") or ""
                    if href.startswith("http") and "linkedin.com" not in href:
                        return href
            except Exception:
                continue
        return ""

    async def prepare(self, page: Page) -> None:
        for sel in ('button.jobs-apply-button:has-text("Easy Apply")', 'button[aria-label*="Easy Apply"]'):
            try:
                btn = page.locator(sel).first
                if await btn.count() and await btn.is_visible():
                    await btn.click(timeout=8000)
                    await page.wait_for_timeout(1200)
                    return
            except Exception:
                continue

    async def apply(self, page: Page, ctx: ApplyContext) -> ApplyResult:
        from jobpilot.activity import log
        from jobpilot.adapters.apply_loop import run_form_apply_loop

        url = self.application_url(ctx.job.url)
        log(f"Opening {url}")
        await page.goto(url, wait_until="domcontentloaded", timeout=90_000)
        await page.wait_for_timeout(2500)

        external = await self._external_apply_url(page)
        if external:
            log(f"LinkedIn job applies on the company site: {external[:120]}")
            return await run_form_apply_loop(page, ctx, url=external, max_steps=14)

        return await run_form_apply_loop(page, ctx, prepare=self.prepare, navigate=False, max_steps=20)


def linkedin_job_id_from_url(url: str) -> str:
    match = re.search(r"currentJobId=(\d+)", url)
    if match:
        return match.group(1)
    match = re.search(r"/jobs/view/(?:[^/]*?-)?(\d{6,})", url)
    return match.group(1) if match else ""
