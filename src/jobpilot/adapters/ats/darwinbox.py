from __future__ import annotations

from jobpilot.adapters.base import PatternSiteAdapter


class DarwinboxAdapter(PatternSiteAdapter):
    name = "darwinbox"
    ats_name = "darwinbox"
    url_patterns = ("darwinbox.in", "darwinbox.com")
    priority = 23