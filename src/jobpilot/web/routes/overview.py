from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func
from sqlmodel import Session, col, select

from jobpilot.db.models import Application, Job, LlmUsage, ReviewItem
from jobpilot.web.deps import get_db, template_context, templates

router = APIRouter(tags=["overview"])

GOOD_APP_STATUSES = ("submitted", "dry_run_filled")


def _count(session: Session, stmt) -> int:  # type: ignore[no-untyped-def]
    return int(session.exec(stmt).one() or 0)


@router.get("/")
def overview(request: Request, session: Session = Depends(get_db)) -> object:
    by_status = {str(s): int(n) for s, n in session.exec(select(Job.status, func.count()).group_by(Job.status)).all()}
    open_reviews = _count(session, select(func.count()).select_from(ReviewItem).where(ReviewItem.status == "open"))

    week_ago = datetime.now(timezone.utc) - timedelta(days=7)
    recent_apps = list(
        session.exec(select(Application).where(Application.created_at >= week_ago)).all()
    )
    attempts = len(recent_apps)
    good = sum(1 for a in recent_apps if a.status in GOOD_APP_STATUSES)
    success_rate = round(100 * good / attempts) if attempts else None

    today = datetime.combine(datetime.now(timezone.utc).date(), time.min, tzinfo=timezone.utc)
    llm_calls = _count(session, select(func.count()).select_from(LlmUsage).where(LlmUsage.created_at >= today))

    latest = list(session.exec(select(Application).order_by(col(Application.id).desc()).limit(8)).all())
    ids = list({a.job_id for a in latest})
    job_map = {j.id: j for j in session.exec(select(Job).where(col(Job.id).in_(ids))).all()} if ids else {}

    return templates.TemplateResponse(
        request,
        "overview.html",
        template_context(
            request,
            by_status=by_status,
            total_jobs=sum(by_status.values()),
            open_reviews=open_reviews,
            attempts=attempts,
            good=good,
            success_rate=success_rate,
            llm_calls=llm_calls,
            latest=latest,
            job_map=job_map,
        ),
    )
