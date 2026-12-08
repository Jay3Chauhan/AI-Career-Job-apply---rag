from __future__ import annotations

import re

from jobpilot.adapters.base import PatternSiteAdapter


class LeverAdapter(PatternSiteAdapter):
    name = "lever"
    ats_name = "lever"
    url_patterns = ("jobs.lever.co", "jobs.eu.lever.co")
    priority = 11

    def application_url(self, url: str) -> str:
        base = url.split("?")[0].rstrip("/")
        # https://jobs.lever.co/<company>/<uuid>  ->  .../<uuid>/apply
        if re.search(r"lever\.co/[^/]+/[0-9a-f-]{36}$", base):
            return base + "/apply"
        return url
