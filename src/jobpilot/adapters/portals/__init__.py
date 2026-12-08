"""Job board portal adapters."""

from jobpilot.adapters.portals.cutshort import CutshortAdapter
from jobpilot.adapters.portals.foundit import FounditAdapter
from jobpilot.adapters.portals.instahyre import InstahyreAdapter
from jobpilot.adapters.portals.linkedin import LinkedInAdapter
from jobpilot.adapters.portals.naukri import NaukriAdapter
from jobpilot.adapters.portals.wellfound import WellfoundAdapter

ALL_PORTAL_ADAPTERS = [
    LinkedInAdapter(),
    NaukriAdapter(),
    InstahyreAdapter(),
    WellfoundAdapter(),
    CutshortAdapter(),
    FounditAdapter(),
]

__all__ = [
    "ALL_PORTAL_ADAPTERS",
    "CutshortAdapter",
    "FounditAdapter",
    "InstahyreAdapter",
    "LinkedInAdapter",
    "NaukriAdapter",
    "WellfoundAdapter",
]