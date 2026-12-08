from __future__ import annotations

import logging
from datetime import datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import func
from sqlmodel import select

from jobpilot.config_loader import load_search
from jobpilot.db import Application, Job, ReviewItem, get_session, init_db
from jobpilot.discovery.matcher import run_match_task
from jobpilot.discovery.pipeline import run_discovery_task
from jobpilot.engine.runner import apply_jobs
from jobpilot.scheduler.notify import notify
from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)

_DAY_MAP = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tues": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}

_notified_review_ids: set[int] = set()


def within_working_hours(now: datetime | None = None) -> bool:
    """Return True if 
ow` falls inside search.yaml working_hours."""
    cfg = load_search()
    wh = cfg.working_hours or {}
    tz_name = wh.get("timezone") or "UTC"
    try:
        tz = ZoneInfo(str(tz_name))
    except Exception:
        tz = ZoneInfo("UTC")

    local_now = (now or datetime.now(timezone.utc)).astimezone(tz)
    allowed_days = wh.get("days")
    if allowed_days:
        weekday_names = [str(d).lower() for d in allowed_days]
        if local_now.weekday() not in {_DAY_MAP[d] for d in weekday_names if d in _DAY_MAP}:
            return False

    start_raw = str(wh.get("start") or "00:00")
    end_raw = str(wh.get("end") or "23:59")
    try:
        sh, sm = (int(x) for x in start_raw.split(":", 1))
        eh, em = (int(x) for x in end_raw.split(":", 1))
    except (ValueError, TypeError):
        return True

    start_t = time(sh, sm)
    end_t = time(eh, em)
    current = local_now.time()
    if start_t <= end_t:
        return start_t <= current <= end_t
    return current >= start_t or current <= end_t


def _utc_day_start() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _applications_today_by_source() -> dict[str, int]:
    start = _utc_day_start()
    with get_session() as session:
        rows = session.exec(
            select(Job.source, func.count())
            .select_from(Application)
            .join(Job, Job.id == Application.job_id)
            .where(Application.created_at >= start)
            .group_by(Job.source)
        ).all()
    return {str(source or "unknown").lower(): int(count) for source, count in rows}


def _remaining_apply_budget() -> int:
    search = load_search()
    portals = search.portals or {}
    counts = _applications_today_by_source()
    remaining = 0
    for name, raw in portals.items():
        if not isinstance(raw, dict):
            continue
        if not raw.get("enabled", True):
            continue
        cap = int(raw.get("daily_cap", 0) or 0)
        if cap <= 0:
            remaining += 5
            continue
        used = counts.get(name.lower(), 0)
        remaining += max(0, cap - used)
    return remaining


def _busy(kinds: tuple[str, ...]) -> bool:
    from jobpilot.activity import running_task

    return running_task(kinds) is not None


def job_discovery() -> None:
    if _busy(("discover",)):
        return
    logger.info("Scheduler: discovery started")
    try:
        stats = run_discovery_task()
        notify(f"Discovery finished: {stats.get('new', 0)} new jobs, match {stats.get('match')}")
    except Exception as exc:
        logger.exception("Discovery job failed")
        notify(f"Discovery failed: {exc}")


def job_match() -> None:
    if _busy(("discover", "match")):
        return
    logger.info("Scheduler: match started")
    try:
        stats = run_match_task()
        if stats.get("examined"):
            notify(f"Match finished: {stats}")
    except Exception as exc:
        logger.exception("Match job failed")
        notify(f"Match failed: {exc}")


def job_apply() -> None:
    if _busy(("apply", "apply_one")):
        return
    if not within_working_hours():
        logger.info("Scheduler: apply skipped (outside working hours)")
        return

    settings = get_settings()
    remaining = _remaining_apply_budget()
    if remaining <= 0:
        logger.info("Scheduler: apply skipped (daily caps reached)")
        notify("Apply skipped: daily portal caps reached for today.")
        return

    limit = min(5, remaining)
    logger.info("Scheduler: apply started (limit=%s, dry_run=%s)", limit, settings.dry_run)
    try:
        stats = apply_jobs(limit=limit, dry_run=settings.dry_run)
        notify(f"Apply finished (dry_run={settings.dry_run}): {stats}")
    except Exception as exc:
        logger.exception("Apply job failed")
        notify(f"Apply failed: {exc}")


def job_review_watch() -> None:
    global _notified_review_ids
    try:
        with get_session() as session:
            open_items = session.exec(
                select(ReviewItem)
                .where(ReviewItem.status == "open")
                .order_by(ReviewItem.created_at.desc())
            ).all()

        new_items = [item for item in open_items if item.id not in _notified_review_ids]
        if not new_items:
            return

        for item in new_items:
            if item.id is not None:
                _notified_review_ids.add(item.id)
            kind = item.kind or "other"
            question = (item.question or "").strip() or "(no question)"
            notify(f"Review needed [{kind}]: {question[:500]}")

    except Exception as exc:
        logger.exception("Review watch failed")
        notify(f"Review watch failed: {exc}")


def start_scheduler(*, blocking: bool = True) -> Any:
    """Start APScheduler with discovery, match, apply, and review notification jobs."""
    init_db()
    scheduler_cls = BlockingScheduler if blocking else BackgroundScheduler
    scheduler = scheduler_cls(timezone="UTC")

    scheduler.add_job(job_discovery, "interval", hours=2, id="discovery", max_instances=1)
    scheduler.add_job(job_match, "interval", minutes=30, id="match", max_instances=1)
    scheduler.add_job(job_apply, "interval", minutes=15, id="apply", max_instances=1)
    scheduler.add_job(job_review_watch, "interval", minutes=10, id="review_watch", max_instances=1)

    notify("JobPilot scheduler starting (discovery/2h, match/30m, apply/15m in working hours).")
    job_discovery()
    job_match()
    job_review_watch()

    if blocking:
        scheduler.start()
    else:
        scheduler.start()
    return scheduler