from __future__ import annotations

from collections import OrderedDict

from fastapi import APIRouter, Depends, Form, Request
from sqlmodel import Session, col, select

from jobpilot.db.models import Job, JobStatus, ReviewItem, utcnow
from jobpilot.rag.store import AnswerBank
from jobpilot.web.deps import get_db, is_htmx, template_context, templates, toast

router = APIRouter(tags=["review"])

# Kinds that need a human action on the site rather than a typed answer.
ACTION_KINDS = {"captcha", "login", "otp_sms", "blocked"}


def _groups(session: Session) -> list[dict[str, object]]:
    items = list(
        session.exec(select(ReviewItem).where(ReviewItem.status == "open").order_by(col(ReviewItem.job_id), col(ReviewItem.id))).all()
    )
    job_ids = {i.job_id for i in items if i.job_id}
    jobs = {j.id: j for j in session.exec(select(Job).where(col(Job.id).in_(job_ids))).all()} if job_ids else {}
    grouped: OrderedDict[int, dict[str, object]] = OrderedDict()
    for item in items:
        key = item.job_id or 0
        if key not in grouped:
            ctx = item.context or {}
            grouped[key] = {"job": jobs.get(item.job_id), "items": [], "screenshot": ctx.get("screenshot", "")}
        grouped[key]["items"].append(item)  # type: ignore[union-attr]
    return list(grouped.values())


def _render(request: Request, session: Session, message: str = "", level: str = "ok") -> object:
    groups = _groups(session)
    resp = templates.TemplateResponse(
        request,
        "partials/review_list.html",
        template_context(request, groups=groups, action_kinds=ACTION_KINDS, message=message, level=level),
    )
    resp.headers["HX-Trigger"] = "jp:refresh"
    return resp


@router.get("/review")
def review_list(request: Request, session: Session = Depends(get_db)) -> object:
    return templates.TemplateResponse(
        request, "review.html", template_context(request, groups=_groups(session), action_kinds=ACTION_KINDS)
    )


def _maybe_requeue(session: Session, job_id: int | None) -> str:
    """Once every question of a job is answered, put it back in the queue so the answers get used."""
    if not job_id:
        return ""
    remaining = session.exec(select(ReviewItem).where(ReviewItem.job_id == job_id, ReviewItem.status == "open")).first()
    job = session.get(Job, job_id)
    if remaining is None and job is not None and job.status in (JobStatus.needs_review.value, JobStatus.failed.value):
        job.status = JobStatus.queued.value
        job.updated_at = utcnow()
        session.add(job)
        session.commit()
        return f" All questions answered — “{job.title}” is back in the queue."
    return ""


@router.post("/review/{item_id}/resolve")
def review_resolve(
    request: Request,
    item_id: int,
    session: Session = Depends(get_db),
    answer: str = Form(""),
    learn: str = Form(""),
) -> object:
    item = session.get(ReviewItem, item_id)
    if item is None or item.status != "open":
        return toast(request, "That item was already handled.", "info", redirect="/review")
    resolved = answer.strip() or (item.suggested_answer or "").strip()
    if not resolved and item.kind not in ACTION_KINDS:
        return toast(request, "Type or pick an answer first.", "warn", redirect="/review", refresh=False)
    item.resolved_answer = resolved
    item.status = "resolved"
    item.resolved_at = utcnow()
    session.add(item)
    session.commit()
    msg = "Saved."
    if learn and resolved and item.question and item.kind not in ACTION_KINDS:
        try:
            AnswerBank().learn(item.question, resolved, source="learned")
            msg = "Saved to your answer bank — similar questions are answered automatically from now on."
        except Exception as exc:
            msg = f"Saved (answer bank update failed: {exc})."
    msg += _maybe_requeue(session, item.job_id)
    if not is_htmx(request):
        return toast(request, msg, redirect="/review")
    return _render(request, session, msg)


@router.post("/review/{item_id}/dismiss")
def review_dismiss(request: Request, item_id: int, session: Session = Depends(get_db)) -> object:
    item = session.get(ReviewItem, item_id)
    if item is None or item.status != "open":
        return toast(request, "That item was already handled.", "info", redirect="/review")
    item.status = "dismissed"
    item.resolved_at = utcnow()
    session.add(item)
    session.commit()
    msg = "Dismissed." + _maybe_requeue(session, item.job_id)
    if not is_htmx(request):
        return toast(request, msg, redirect="/review")
    return _render(request, session, msg, "info")


@router.post("/review/job/{job_id}/skip")
def review_skip_job(request: Request, job_id: int, session: Session = Depends(get_db)) -> object:
    """Give up on a job: skip it and close its questions."""
    for item in session.exec(select(ReviewItem).where(ReviewItem.job_id == job_id, ReviewItem.status == "open")).all():
        item.status = "dismissed"
        item.resolved_at = utcnow()
        session.add(item)
    job = session.get(Job, job_id)
    if job is not None:
        job.status = JobStatus.skipped.value
        job.updated_at = utcnow()
        session.add(job)
    session.commit()
    if not is_htmx(request):
        return toast(request, "Job skipped.", redirect="/review")
    return _render(request, session, "Job skipped.", "info")
