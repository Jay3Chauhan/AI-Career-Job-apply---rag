from __future__ import annotations

import re
from typing import TYPE_CHECKING

from jobpilot.adapters.base import PatternSiteAdapter

if TYPE_CHECKING:
    from patchright.async_api import Page

_HOSTED_JOB_RE = re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?!embed)([\w-]+)/jobs/(\d+)")


class GreenhouseAdapter(PatternSiteAdapter):
    name = "greenhouse"
    ats_name = "greenhouse"
    url_patterns = (
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "job-boards.eu.greenhouse.io",
        "greenhouse.io/embed",
        "gh_jid=",
    )
    priority = 10

    def application_url(self, url: str) -> str:
        # Hosted boards may redirect to the company's own (often bot-blocked) careers site;
        # the embed URL always serves the bare application form.
        m = _HOSTED_JOB_RE.search(url)
        if m:
            host = "job-boards.eu.greenhouse.io" if ".eu." in url else "job-boards.greenhouse.io"
            return f"https://{host}/embed/job_app?for={m.group(1)}&token={m.group(2)}"
        return url

    async def prepare(self, page: Page) -> None:
        # Newer boards render the form inline; classic ones embed it in an iframe.
        try:
            await page.wait_for_selector(
                "form#application-form, #application_form, form[action*='applications'], "
                "iframe#grnhse_iframe, iframe[src*='greenhouse'], input#first_name",
                timeout=8000,
            )
        except Exception:
            pass
