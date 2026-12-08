from __future__ import annotations

from jobpilot.adapters.base import SiteAdapter
from jobpilot.adapters.generic import GenericAdapter

_GENERIC = GenericAdapter()
_ADAPTERS: list[SiteAdapter] | None = None


def _build_registry() -> list[SiteAdapter]:
    from jobpilot.adapters.ats import ALL_ATS_ADAPTERS
    from jobpilot.adapters.portals import ALL_PORTAL_ADAPTERS

    adapters: list[SiteAdapter] = [*ALL_PORTAL_ADAPTERS, *ALL_ATS_ADAPTERS]
    adapters.sort(key=lambda a: a.priority)
    return adapters


def _all_adapters() -> list[SiteAdapter]:
    global _ADAPTERS
    if _ADAPTERS is None:
        _ADAPTERS = _build_registry()
    return _ADAPTERS


def list_adapters() -> list[SiteAdapter]:
    """Return specialized adapters plus the generic fallback."""
    return [*_all_adapters(), _GENERIC]


def get_adapter(url: str) -> SiteAdapter:
    """Pick the highest-priority adapter whose detect() matches the URL."""
    for adapter in _all_adapters():
        if adapter.detect(url):
            return adapter
    return _GENERIC