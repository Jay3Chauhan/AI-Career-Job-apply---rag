from __future__ import annotations

from jobpilot.adapters.base import PatternSiteAdapter


class IcimsAdapter(PatternSiteAdapter):
    name = "icims"
    ats_name = "icims"
    url_patterns = ("icims.com",)
    priority = 21

    def detect(self, url: str) -> bool:
        lowered = url.lower()
        return "icims.com" in lowered and ("/jobs" in lowered or "/job/" in lowered or "/login" in lowered)