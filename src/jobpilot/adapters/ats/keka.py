from __future__ import annotations

from jobpilot.adapters.base import PatternSiteAdapter


class KekaAdapter(PatternSiteAdapter):
    name = "keka"
    ats_name = "keka"
    url_patterns = ("keka.com/careers", "careers.keka.com", ".keka.com")
    priority = 25