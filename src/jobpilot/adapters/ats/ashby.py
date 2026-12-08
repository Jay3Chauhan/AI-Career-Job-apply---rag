from __future__ import annotations

import re

from jobpilot.adapters.base import PatternSiteAdapter


class AshbyAdapter(PatternSiteAdapter):
    name = "ashby"
    ats_name = "ashby"
    url_patterns = ("jobs.ashbyhq.com",)
    priority = 12

    def application_url(self, url: str) -> str:
        base = url.split("?")[0].rstrip("/")
        # https://jobs.ashbyhq.com/<company>/<uuid>  ->  .../<uuid>/application
        if re.search(r"ashbyhq\.com/[^/]+/[0-9a-f-]{36}$", base):
            return base + "/application"
        return url
