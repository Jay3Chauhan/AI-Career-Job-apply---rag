from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timezone
from threading import Lock

from sqlalchemy import func
from sqlmodel import select

from jobpilot.db.models import LlmUsage
from jobpilot.db.session import get_session

# Soft daily call limits per provider (None = unlimited).
PROVIDER_DAILY_LIMITS: dict[str, int | None] = {
    "groq": 900,
    "gemini": 450,
    "openrouter": 45,
    "ollama": None,
}

PROVIDER_ORDER = ("groq", "gemini", "openrouter", "ollama")


class QuotaTracker:
    """Tracks LLM calls per provider for the current UTC day (memory + SQLite)."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._session_bumps: dict[str, int] = defaultdict(int)
        self._cached_day: date | None = None
        self._db_counts: dict[str, int] = {}

    def _utc_today(self) -> date:
        return datetime.now(timezone.utc).date()

    def _day_start_utc(self, day: date) -> datetime:
        return datetime.combine(day, time.min, tzinfo=timezone.utc)

    def _reset_if_new_day(self) -> None:
        today = self._utc_today()
        if self._cached_day == today:
            return
        self._session_bumps.clear()
        self._db_counts = self._load_db_counts(today)
        self._cached_day = today

    def _load_db_counts(self, day: date) -> dict[str, int]:
        start = self._day_start_utc(day)
        end = self._day_start_utc(day.fromordinal(day.toordinal() + 1))
        counts: dict[str, int] = {p: 0 for p in PROVIDER_ORDER}
        with get_session() as session:
            rows = session.exec(
                select(LlmUsage.provider, func.count())
                .where(
                    LlmUsage.success.is_(True),
                    LlmUsage.created_at >= start,
                    LlmUsage.created_at < end,
                )
                .group_by(LlmUsage.provider)
            ).all()
            for provider, count in rows:
                counts[str(provider)] = int(count)
        return counts

    def daily_count(self, provider: str) -> int:
        with self._lock:
            self._reset_if_new_day()
            base = self._db_counts.get(provider, 0)
            bump = self._session_bumps.get(provider, 0)
            return base + bump

    def record_call(self, provider: str) -> None:
        """Increment in-memory tally after a successful provider call."""
        with self._lock:
            self._reset_if_new_day()
            self._session_bumps[provider] = self._session_bumps.get(provider, 0) + 1

    def has_quota(self, provider: str) -> bool:
        limit = PROVIDER_DAILY_LIMITS.get(provider)
        if limit is None:
            return True
        return self.daily_count(provider) < limit

    def providers_with_quota(self) -> list[str]:
        return [p for p in PROVIDER_ORDER if self.has_quota(p)]


_tracker: QuotaTracker | None = None


def get_quota_tracker() -> QuotaTracker:
    global _tracker
    if _tracker is None:
        _tracker = QuotaTracker()
    return _tracker