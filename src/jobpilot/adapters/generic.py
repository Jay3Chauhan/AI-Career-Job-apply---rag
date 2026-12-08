from __future__ import annotations

from typing import TYPE_CHECKING

from jobpilot.adapters.base import ApplyContext, ApplyResult, SiteAdapter

if TYPE_CHECKING:
    from patchright.async_api import Page


class GenericAdapter(SiteAdapter):
    """Fallback adapter — matches any URL when no specialized adapter does."""

    name = "generic"
    priority = 10_000

    def detect(self, url: str) -> bool:
        return True

    def detect_ats(self, url: str) -> str:
        return ""

    async def apply(self, page: Page, ctx: ApplyContext) -> ApplyResult:
        from jobpilot.adapters.apply_loop import run_form_apply_loop

        return await run_form_apply_loop(page, ctx)
