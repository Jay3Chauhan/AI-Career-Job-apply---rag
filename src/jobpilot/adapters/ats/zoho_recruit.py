from __future__ import annotations

from jobpilot.adapters.base import PatternSiteAdapter


class ZohoRecruitAdapter(PatternSiteAdapter):
    name = "zoho_recruit"
    ats_name = "zoho_recruit"
    url_patterns = ("zohorecruit.com", "zoho.in/recruit", "recruit.zoho")
    priority = 24