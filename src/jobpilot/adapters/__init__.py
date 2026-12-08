"""Site adapters for job application flows."""

from jobpilot.adapters.base import ApplyContext, ApplyResult, SiteAdapter
from jobpilot.adapters.registry import get_adapter, list_adapters

__all__ = [
    "ApplyContext",
    "ApplyResult",
    "SiteAdapter",
    "get_adapter",
    "list_adapters",
]