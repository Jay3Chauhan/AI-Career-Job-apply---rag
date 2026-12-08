from __future__ import annotations

from jobpilot.adapters.base import PatternSiteAdapter


class SmartRecruitersAdapter(PatternSiteAdapter):
    name = "smartrecruiters"
    ats_name = "smartrecruiters"
    url_patterns = ("jobs.smartrecruiters.com", "careers.smartrecruiters.com")
    priority = 20