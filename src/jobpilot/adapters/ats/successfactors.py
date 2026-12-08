from __future__ import annotations

from jobpilot.adapters.base import PatternSiteAdapter


class SuccessFactorsAdapter(PatternSiteAdapter):
    name = "successfactors"
    ats_name = "successfactors"
    url_patterns = (
        "successfactors.com",
        "successfactors.eu",
        "sfsites.",
        "jobs.sap.com",
    )
    priority = 22