"""Applicant tracking system site adapters."""

from jobpilot.adapters.ats.ashby import AshbyAdapter
from jobpilot.adapters.ats.darwinbox import DarwinboxAdapter
from jobpilot.adapters.ats.greenhouse import GreenhouseAdapter
from jobpilot.adapters.ats.icims import IcimsAdapter
from jobpilot.adapters.ats.keka import KekaAdapter
from jobpilot.adapters.ats.lever import LeverAdapter
from jobpilot.adapters.ats.smartrecruiters import SmartRecruitersAdapter
from jobpilot.adapters.ats.successfactors import SuccessFactorsAdapter
from jobpilot.adapters.ats.workday import WorkdayAdapter
from jobpilot.adapters.ats.zoho_recruit import ZohoRecruitAdapter

ALL_ATS_ADAPTERS = [
    GreenhouseAdapter(),
    LeverAdapter(),
    AshbyAdapter(),
    WorkdayAdapter(),
    SmartRecruitersAdapter(),
    IcimsAdapter(),
    SuccessFactorsAdapter(),
    DarwinboxAdapter(),
    ZohoRecruitAdapter(),
    KekaAdapter(),
]

__all__ = [
    "ALL_ATS_ADAPTERS",
    "AshbyAdapter",
    "DarwinboxAdapter",
    "GreenhouseAdapter",
    "IcimsAdapter",
    "KekaAdapter",
    "LeverAdapter",
    "SmartRecruitersAdapter",
    "SuccessFactorsAdapter",
    "WorkdayAdapter",
    "ZohoRecruitAdapter",
]