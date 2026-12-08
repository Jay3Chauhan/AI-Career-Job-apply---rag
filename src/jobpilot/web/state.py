"""Process-level overrides for the dashboard (e.g. dry_run toggle)."""

from __future__ import annotations

_dry_run_override: bool | None = None


def get_dry_run_override() -> bool | None:
    return _dry_run_override


def set_dry_run_override(value: bool | None) -> None:
    global _dry_run_override
    _dry_run_override = value
    if value is not None:
        from jobpilot.settings import get_settings

        get_settings.cache_clear()
        s = get_settings()
        object.__setattr__(s, "dry_run", value)


def effective_dry_run() -> bool:
    if _dry_run_override is not None:
        return _dry_run_override
    from jobpilot.settings import get_settings

    return get_settings().dry_run