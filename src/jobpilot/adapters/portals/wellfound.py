from __future__ import annotations

from typing import TYPE_CHECKING

from jobpilot.adapters.base import PatternSiteAdapter
from jobpilot.adapters.ats._helpers import click_first_apply_button

if TYPE_CHECKING:
    from patchright.async_api import Page


class WellfoundAdapter(PatternSiteAdapter):
    name = "wellfound"
    ats_name = "wellfound"
    url_patterns = ("wellfound.com", "angel.co/jobs", "angel.co/company")
    priority = 31

    async def prepare(self, page: Page) -> None:
        await click_first_apply_button(page)