from __future__ import annotations

import asyncio
import logging
import random
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlmodel import select

from jobpilot import activity
from jobpilot.browser.session import BrowserSession
from jobpilot.config_loader import load_profile, load_search
from jobpilot.db import Application, Job, ReviewItem, get_session, init_db
from jobpilot.db.models import ApplicationStatus, JobStatus, ReviewKind, utcnow
from jobpilot.llm.router import get_router
from jobpilot.rag.store import AnswerBank
from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)

STAT_KEYS = ("processed", "submitted", "dry_run_filled", "needs_review", "failed", "skipped")

_REVIEW_KIND = {
    "login": ReviewKind.login.value,
    "signup": ReviewKind.login.value,
    "email_verify": ReviewKind.otp_sms.value,
    "captcha": ReviewKind.captcha.value,
    "low_confidence": ReviewKind.low_confidence.value,
    "unknown": ReviewKind.blocked.value,
    "unknown_question": ReviewKind.unknown_question.value,
    "unresolved": ReviewKind.unknown_question.value,
    "required_missing": ReviewKind.unknown_question.value,
    "fill_failed": ReviewKind.unknown_question.value,
}

# outcome status -> (application status, job status, stats key)
_OUTCOMES = {
    "applied": (ApplicationStatus.submitted, JobStatus.applied, "submitted"),
    "submitted": (ApplicationStatus.submitted, JobStatus.applied, "submitted"),
    "dry_run_filled": (ApplicationStatus.dry_run_filled, JobStatus.ready, "dry_run_filled"),
    "needs_review": (ApplicationStatus.needs_review, JobStatus.needs_review, "needs_review"),
    "already_applied": (ApplicationStatus.skipped, JobStatus.already_applied, "skipped"),
    "closed": (ApplicationStatus.skipped, JobStatus.closed, "skipped"),
    "job_closed": (ApplicationStatus.skipped, JobStatus.closed, "skipped"),
    "limit_reached": (ApplicationStatus.skipped, JobStatus.skipped, "skipped"),
}


def _skip_company(db: Any, company: str, except_id: int | None, reason: str) -> int:
    """Park every other queued/ready job at a company that refused more applications."""
    if not company:
        return 0
    rows = db.exec(
        select(Job).where(
            Job.company == company,
            Job.status.in_([JobStatus.queued.value, JobStatus.ready.value]),  # type: ignore[attr-defined]
        )
    ).all()
    n = 0
    for other in rows:
        if other.id == except_id:
            continue
        other.status = JobStatus.skipped.value
        other.raw = {**(other.raw or {}), "skip_reason": reason}
        db.add(other)
        n += 1
    return n


def _empty_stats() -> dict[str, Any]:
    return {k: 0 for k in STAT_KEYS}


def _job_label(job: Job) -> str:
    title = job.title or job.url[:60]
    return f"{title} @ {job.company}" if job.company else title


async def _apply_one(job: Job, browser: BrowserSession, *, dry_run: bool) -> dict[str, Any]:
    from jobpilot.adapters.base import ApplyContext
    from jobpilot.adapters.registry import get_adapter

    settings = get_settings()
    stats = _empty_stats()
    stats["processed"] = 1
    started = utcnow()

    with get_session() as db:
        db_job = db.get(Job, job.id)
        if db_job:
            db_job.status = JobStatus.applying.value
            db_job.updated_at = utcnow()
            db.add(db_job)
            db.commit()

    adapter = get_adapter(job.url)
    activity.log(f"Applying ({'dry run' if dry_run else 'LIVE'}) via {adapter.name}: {_job_label(job)}")
    outcome: dict[str, Any]
    try:
        page = await browser.fresh_page()
        ctx = ApplyContext(
            job=job,
            profile=load_profile(),
            resume_path=settings.resume_path,
            dry_run=dry_run,
            llm=get_router(),
            answer_bank=AnswerBank(),
            settings=settings,
        )
        result = await adapter.apply(page, ctx)
        outcome = {
            "status": result.status,
            "answers": result.answers,
            "steps": result.steps,
            "needs_review": result.needs_review_items,
            "error": result.error,
            "cover_letter": result.cover_letter,
        }
    except activity.TaskCancelled:
        raise
    except Exception as exc:
        logger.exception("Apply failed for job %s", job.url)
        msg = str(exc).splitlines()[0][:400]
        outcome = {"status": "failed", "answers": {}, "steps": [], "needs_review": [], "error": f"{type(exc).__name__}: {msg}"}

    status = str(outcome.get("status", "failed"))
    app_status, job_status, key = _OUTCOMES.get(status, (ApplicationStatus.failed, JobStatus.failed, "failed"))
    stats[key] = 1

    application = Application(
        job_id=job.id or 0,
        status=app_status.value,
        dry_run=dry_run,
        answers=outcome.get("answers") or {},
        steps=outcome.get("steps") or [],
        error=str(outcome.get("error") or ""),
        cover_letter=str(outcome.get("cover_letter") or ""),
        started_at=started,
        finished_at=utcnow(),
    )
    with get_session() as db:
        db.add(application)
        db.commit()
        db.refresh(application)

        db_job = db.get(Job, job.id)
        if db_job:
            db_job.status = job_status.value
            db_job.updated_at = utcnow()
            raw = dict(db_job.raw or {})
            raw["last_error"] = application.error
            raw["last_application_id"] = application.id
            if status == "limit_reached":
                raw["skip_reason"] = "company application limit reached"
            db_job.raw = raw
            db.add(db_job)
        if status == "limit_reached":
            parked = _skip_company(db, job.company, job.id, "company application limit reached")
            if parked:
                activity.log(f"Skipped {parked} other queued job(s) at {job.company}", "warn")

        # One open review item per question per job; resolving it teaches the answer bank.
        # Items from earlier attempts that this attempt no longer needs are closed.
        current_questions = {str(i.get("label") or i.get("kind") or "") for i in outcome.get("needs_review") or []}
        existing: set[str] = set()
        for r in db.exec(select(ReviewItem).where(ReviewItem.job_id == job.id, ReviewItem.status == "open")).all():
            if (r.question or "") in current_questions:
                existing.add(r.question or "")
            else:
                r.status = "dismissed"
                db.add(r)
        for item in outcome.get("needs_review") or []:
            question = str(item.get("label") or item.get("kind") or "")
            if question in existing:
                continue
            existing.add(question)
            db.add(
                ReviewItem(
                    job_id=job.id,
                    application_id=application.id,
                    kind=_REVIEW_KIND.get(str(item.get("kind", "")).lower(), ReviewKind.other.value),
                    question=question,
                    context={
                        "url": job.url,
                        "suggested": item.get("suggested", ""),
                        "confidence": item.get("confidence"),
                        "selector": item.get("selector", ""),
                        "options": item.get("options") or [],
                        **(item.get("context") or {}),
                    },
                    suggested_answer=str(item.get("suggested") or ""),
                    status="open",
                )
            )
        db.commit()

    level = {"submitted": "ok", "dry_run_filled": "ok", "needs_review": "warn", "failed": "error"}.get(key, "info")
    detail = f" — {application.error}" if application.error else ""
    activity.log(f"Result: {status.replace('_', ' ')}{detail}", level)
    try:
        from jobpilot.telegram_bot import notify_apply_result

        shots = [s.get("screenshot") for s in outcome.get("steps") or [] if s.get("screenshot")]
        notify_apply_result(int(job.id or 0), status, application.error, dry_run, shots[-1] if shots else "")
    except Exception as exc:
        logger.warning("Telegram result notification failed: %s", exc)
    return stats


def reset_stale_applying() -> int:
    """Jobs left in 'applying' by a crashed run go back to the queue."""
    if activity.running_task(("apply", "apply_one")) is not None:
        return 0
    with get_session() as db:
        rows = db.exec(select(Job).where(Job.status == JobStatus.applying.value)).all()
        for job in rows:
            job.status = JobStatus.queued.value
            db.add(job)
        db.commit()
        return len(rows)


def _pick_jobs(limit: int, dry_run: bool, job_ids: list[int] | None) -> list[Job]:
    with get_session() as db:
        if job_ids:
            jobs = [j for j in (db.get(Job, i) for i in job_ids) if j is not None]
            return jobs[:limit] if limit else jobs
        statuses = [JobStatus.queued.value] if dry_run else [JobStatus.ready.value, JobStatus.queued.value]
        rows = db.exec(
            select(Job).where(Job.status.in_(statuses)).order_by(Job.match_score.desc(), Job.id.desc())  # type: ignore[attr-defined]
        ).all()
        # Live runs submit dry-run-verified ('ready') jobs first.
        rows = sorted(rows, key=lambda j: (j.status != JobStatus.ready.value, -(j.match_score or 0)))
        if dry_run:
            return list(rows[:limit])
        cap = int(load_search().pacing.get("max_per_company_30d", 3) or 0)
        if cap <= 0:
            return list(rows[:limit])
        since = utcnow() - timedelta(days=30)
        used: Counter[str] = Counter(
            (c or "").lower()
            for c in db.exec(
                select(Job.company)
                .join(Application, Application.job_id == Job.id)
                .where(Application.status == ApplicationStatus.submitted.value, Application.created_at >= since)
            ).all()
        )
        picked: list[Job] = []
        for j in rows:
            key = (j.company or "").lower()
            if used[key] >= cap:
                continue
            used[key] += 1
            picked.append(j)
            if len(picked) >= limit:
                break
        return picked


async def _apply_batch(jobs: list[Job], dry_run: bool) -> dict[str, Any]:
    settings = get_settings()
    pacing = load_search().pacing
    aggregate = _empty_stats()
    if not jobs:
        activity.log("Nothing to apply: the queue is empty. Run Discover/Match or add a job URL.", "warn")
        return aggregate

    activity.progress(0, len(jobs), "Starting browser")
    browser = BrowserSession(headless=settings.headless)
    await browser.start()
    try:
        for i, job in enumerate(jobs):
            activity.check_cancel()
            activity.progress(i, len(jobs), _job_label(job))
            with activity.job_scope(job.id):
                one = await _apply_one(job, browser, dry_run=dry_run)
            for k, v in one.items():
                aggregate[k] = aggregate.get(k, 0) + v
            activity.progress(i + 1, len(jobs), _job_label(job))
            if i < len(jobs) - 1:
                lo = float(pacing.get("min_delay_seconds", 8))
                hi = float(pacing.get("max_delay_seconds", 25))
                wait = random.uniform(lo, max(lo, hi)) if not dry_run else 2.0
                await asyncio.sleep(wait)
    finally:
        await browser.stop()
    aggregate["finished_at"] = datetime.now(timezone.utc).isoformat()
    return aggregate


def apply_jobs(
    limit: int = 5,
    dry_run: bool | None = None,
    *,
    job_ids: list[int] | None = None,
    task_id: int | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    if dry_run is None:
        dry_run = settings.dry_run
    init_db()
    reset_stale_applying()
    jobs = _pick_jobs(limit, dry_run, job_ids)
    kind = "apply_one" if job_ids and len(job_ids) == 1 else "apply"
    title = (
        f"Apply ({'dry run' if dry_run else 'LIVE'}): {_job_label(jobs[0])}"
        if kind == "apply_one" and jobs
        else f"Apply {len(jobs)} job(s) ({'dry run' if dry_run else 'LIVE'})"
    )
    with activity.task(kind, title, task_id=task_id) as summary:
        result = asyncio.run(_apply_batch(jobs, dry_run))
        summary.update(result)
    return result


def queue_url(url: str, *, title: str = "", company: str = "") -> Job:
    """Add (or re-queue) a manual job URL so it is applied next."""
    from jobpilot.discovery.queue import upsert_job
    from jobpilot.discovery.portal_search import parse_job_from_url

    init_db()
    meta = parse_job_from_url(url)
    with get_session() as db:
        canonical = meta.get("url") or url
        existing = db.exec(select(Job).where(Job.url.in_({canonical, url}))).first()
        if existing is not None:
            # Board jobs keep their metadata; manual ones take the fresher parse (better parsers over time).
            fresh = existing.source == "manual" and not (meta.get("raw") or {}).get("parsed_from_url")
            for key in ("title", "company", "location", "description"):
                if meta.get(key) and (fresh or not getattr(existing, key)):
                    setattr(existing, key, meta[key])
            existing.status = JobStatus.queued.value
            existing.updated_at = utcnow()
            db.add(existing)
            db.commit()
            db.refresh(existing)
            return existing
        job, _ = upsert_job(
            db,
            url=meta.get("url") or url,
            title=title or meta.get("title", ""),
            company=company or meta.get("company", ""),
            location=meta.get("location", ""),
            description=meta.get("description", ""),
            source="manual",
            ats=meta.get("ats", ""),
            status=JobStatus.queued.value,
            match_score=1.0,
            raw=meta.get("raw"),
            force_status=True,
        )
        return job


def apply_single_url(url: str, dry_run: bool | None = None) -> dict[str, Any]:
    job = queue_url(url)
    return apply_jobs(limit=1, dry_run=dry_run, job_ids=[int(job.id or 0)])
