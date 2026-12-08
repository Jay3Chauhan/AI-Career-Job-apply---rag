from __future__ import annotations

from typing import TYPE_CHECKING

from jobpilot.adapters.base import PatternSiteAdapter

if TYPE_CHECKING:
    from patchright.async_api import Page


class WorkdayAdapter(PatternSiteAdapter):
    name = "workday"
    ats_name = "workday"
    url_patterns = ("myworkdayjobs.com", "myworkdaysite.com")
    priority = 13

    async def prepare(self, page: Page) -> None:
        # Workday: "Apply" opens a chooser; "Apply Manually" avoids resume-parse/LinkedIn flows.
        try:
            apply_btn = page.locator('[data-automation-id="adventureButton"], a[data-automation-id="jobPostingApplyButton"]').first
            if await apply_btn.count() and await apply_btn.is_visible():
                await apply_btn.click(timeout=6000)
                await page.wait_for_timeout(1200)
            manual = page.locator('[data-automation-id="applyManually"]').first
            if await manual.count() and await manual.is_visible():
                await manual.click(timeout=6000)
                await page.wait_for_timeout(1500)
        except Exception:
            pass
