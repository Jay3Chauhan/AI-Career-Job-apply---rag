from __future__ import annotations

from typing import TYPE_CHECKING

from jobpilot.adapters.base import PatternSiteAdapter
from jobpilot.adapters.ats._helpers import click_first_apply_button

if TYPE_CHECKING:
    from patchright.async_api import Page


class InstahyreAdapter(PatternSiteAdapter):
    name = "instahyre"
    ats_name = "instahyre"
    url_patterns = ("instahyre.com",)
    priority = 30

    def detect(self, url: str) -> bool:
        return "instahyre.com" in url.lower()

    async def prepare(self, page: Page) -> None:
        await click_first_apply_button(page)