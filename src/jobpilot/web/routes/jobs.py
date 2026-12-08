from __future__ import annotations

import csv
import io
import math
import re
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response
from sqlalchemy import func, or_
from sqlmodel import Session, col, select

from jobpilot.db.models import Application, Job, JobStatus, ReviewItem, utcnow
from jobpilot.db.session import get_session
from jobpilot.outreach import drafts_for_job, outreach_context
from jobpilot.web.deps import get_db, is_htmx, template_context, templates, toast
from jobpilot.web.tasks import TaskBusy

router = APIRouter(tags=["jobs"])

PER_PAGE = 50
TABS = ("all", "queued", "ready", "needs_review", "applied", "failed", "scored", "skipped", "discovered")
SORTS = {
    "score": (col(Job.match_score).desc(), col(Job.id).desc()),
    "newest": (col(Job.created_at).desc(),),
    "updated": (col(Job.updated_at).desc(),),
    "company": (col(Job.company).asc(), col(Job.match_score).desc()),
}
# What a user may set by hand from the UI.
MANUAL_STATUSES = {
    "queued": "Queued",
    "skipped": "Skipped",
    "applied": "Marked as applied",
    "ready": "Marked ready",
}
_URL_RE = re.compile(r"https?://[^\s<>\"']+")


def _conditions(source: str, q: str, min_score: float) -> list[object]:
    conds: list[object] = []
    if source:
        conds.append(Job.source == source)
    if q:
        like = f"%{q.strip()}%"
        conds.append(
            or_(col(Job.title).ilike(like), col(Job.company).ilike(like), col(Job.location).ilike(like), col(Job.url).ilike(like))
        )
    if min_score > 0:
        conds.append(Job.match_score >= min_score)
    return conds


def _filtered(status: str, source: str, q: str, min_score: float):  # type: ignore[no-untyped-def]
    stmt = select(Job).where(*_conditions(source, q, min_score))  # type: ignore[arg-type]
    if status and status != "all":
        stmt = stmt.where(Job.status == status)
    return stmt


def _jobs_ctx(session: Session, status: str, source: str, q: str, min_score: float, sort: str, page: int) -> dict[str, object]:
    stmt = _filtered(status, source, q, min_score)
    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    pages = max(1, math.ceil(total / PER_PAGE))
    page = max(1, min(page, pages))
    order = SORTS.get(sort, SORTS["score"])
    jobs = list(session.exec(stmt.order_by(*order).offset((page - 1) * PER_PAGE).limit(PER_PAGE)).all())

    counts_stmt = select(Job.status, func.count()).where(*_conditions(source, q, min_score)).group_by(Job.status)  # type: ignore[arg-type]
    counts = {str(s): int(n) for s, n in session.exec(counts_stmt).all()}
    counts["all"] = sum(counts.values())
    sources = sorted(s for s in session.exec(select(Job.source).distinct()).all() if s)

    params = {"status": status, "source": source, "q": q, "min_score": min_score or "", "sort": sort}

    def page_url(p: int) -> str:
        return "/jobs?" + urlencode({**{k: v for k, v in params.items() if v not in ("", None)}, "page": p})

    def tab_url(tab: str) -> str:
        return "/jobs?" + urlencode({k: v for k, v in {**params, "status": tab}.items() if v not in ("", None, "all")})

    open_reviews = {
        int(jid): int(n)
        for jid, n in session.exec(
            select(ReviewItem.job_id, func.count()).where(ReviewItem.status == "open").group_by(ReviewItem.job_id)
        ).all()
        if jid is not None
    }
    return {
        "jobs": jobs,
        "total": total,
        "page": page,
        "pages": pages,
        "page_url": page_url,
        "tab_url": tab_url,
        "tabs": TABS,
        "counts": counts,
        "sources": sources,
        "filter_status": status or "all",
        "filter_source": source,
        "filter_q": q,
        "filter_min_score": min_score,
        "filter_sort": sort,
        "manual_statuses": MANUAL_STATUSES,
        "open_reviews": open_reviews,
    }


@router.get("/jobs")
def jobs_list(
    request: Request,
    session: Session = Depends(get_db),
    status: str = Query("all"),
    source: str = Query(""),
    q: str = Query(""),
    min_score: str = Query(""),
    sort: str = Query("score"),
    page: int = Query(1),
) -> object:
    try:
        score = float(min_score) if min_score else 0.0
    except ValueError:
        score = 0.0
    ctx = _jobs_ctx(session, status, source, q, score, sort, page)
    name = "partials/jobs_results.html" if is_htmx(request) and request.headers.get("HX-Target") == "jobs-results" else "jobs.html"
    return templates.TemplateResponse(request, name, template_context(request, **ctx))


@router.post("/jobs/add")
def jobs_add(request: Request, urls: str = Form(""), then: str = Form("queue")) -> object:
    from jobpilot.engine.runner import queue_url
    from jobpilot.web.routes.controls import start_apply

    found = list(dict.fromkeys(u.rstrip(".,);") for u in _URL_RE.findall(urls or "")))
    if not found:
        return toast(request, "Paste at least one job link (https://…).", "err", redirect="/jobs")
    queued: list[Job] = []
    failed: list[str] = []
    for url in found[:30]:
        try:
            queued.append(queue_url(url))
        except Exception as exc:
            failed.append(f"{url[:60]}: {exc}")
    msg = f"Queued {len(queued)} job(s)" + (f"; {len(failed)} failed ({failed[0]})" if failed else "")
    if then == "apply" and queued:
        try:
            start_apply(job_ids=[int(j.id or 0) for j in queued])
            msg += " — applying now, watch Activity."
        except TaskBusy as busy:
            msg += f" — will apply later ({busy.running_title} is running)."
    resp = toast(request, msg, "ok" if queued else "err", redirect="/jobs?status=queued")
    if is_htmx(request):
        resp.headers["HX-Trigger"] = "jp:refresh, jp:jobs-changed"
    return resp


@router.post("/jobs/{job_id}/status")
def job_set_status(request: Request, job_id: int, status: str = Form(...), session: Session = Depends(get_db)) -> object:
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(404)
    if status not in MANUAL_STATUSES:
        return toast(request, f"Unknown status {status}", "err", redirect=f"/jobs/{job_id}")
    job.status = status
    if status == JobStatus.queued.value and job.match_score < 0.01:
        job.match_score = 0.5
    job.updated_at = utcnow()
    session.add(job)
    session.commit()
    if request.headers.get("HX-Target", "").startswith("job-row-"):
        session.refresh(job)
        resp = templates.TemplateResponse(
            request,
            "partials/job_row.html",
            template_context(request, job=job, manual_statuses=MANUAL_STATUSES, open_reviews={}),
        )
        resp.headers["HX-Trigger"] = "jp:refresh"
        return resp
    return toast(request, f"{MANUAL_STATUSES[status]}: {job.title or job.url}", redirect=f"/jobs/{job_id}")


@router.post("/jobs/bulk")
def jobs_bulk(request: Request, session: Session = Depends(get_db), action: str = Form(""), ids: list[int] = Form(default=[])) -> object:
    from jobpilot.web.routes.controls import start_apply

    if not ids:
        return toast(request, "Select some jobs first.", "warn", redirect="/jobs")
    if action == "apply":
        try:
            start_apply(job_ids=ids)
        except TaskBusy as busy:
            return toast(request, f"Wait: {busy.running_title} is still running.", "warn")
        return toast(request, f"Applying to {len(ids)} selected job(s)…")
    if action not in MANUAL_STATUSES:
        return toast(request, "Pick an action.", "warn")
    for job in session.exec(select(Job).where(col(Job.id).in_(ids))).all():
        job.status = action
        job.updated_at = utcnow()
        session.add(job)
    session.commit()
    resp = toast(request, f"{MANUAL_STATUSES[action]}: {len(ids)} job(s)", redirect="/jobs")
    if is_htmx(request):
        resp.headers["HX-Trigger"] = "jp:refresh, jp:jobs-changed"
    return resp


@router.post("/jobs/{job_id}/outreach")
def job_outreach(request: Request, job_id: int) -> object:
    try:
        drafts_for_job(job_id, refresh=True)
    except ValueError:
        raise HTTPException(404, "Job not found") from None
    with get_session() as db:
        job = db.get(Job, job_id)
        return templates.TemplateResponse(
            request, "partials/outreach.html", template_context(request, job=job, outreach=outreach_context(job))
        )


@router.get("/export/jobs.csv")
def export_jobs_csv(session: Session = Depends(get_db)) -> Response:
    """Job tracker as CSV (File → Import in Google Sheets / Excel)."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "status", "score", "title", "company", "location", "source", "url", "last_application", "applied_live", "error", "updated"])
    last_app: dict[int, Application] = {}
    for a in session.exec(select(Application).order_by(col(Application.id))).all():
        last_app[a.job_id] = a
    for j in session.exec(select(Job).order_by(col(Job.updated_at).desc())).all():
        a = last_app.get(int(j.id or 0))
        w.writerow([
            j.id, j.status, f"{j.match_score or 0:.2f}", j.title, j.company, j.location, j.source, j.url,
            a.status if a else "", "" if a is None else ("no" if a.dry_run else "yes"),
            (a.error or "")[:200] if a else "", j.updated_at.strftime("%Y-%m-%d %H:%M") if j.updated_at else "",
        ])
    stamp = utcnow().strftime("%Y%m%d")
    return Response(
        buf.getvalue(), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="jobpilot-jobs-{stamp}.csv"'},
    )


@router.get("/jobs/{job_id}")
def job_detail(request: Request, job_id: int, session: Session = Depends(get_db)) -> object:
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    apps = list(session.exec(select(Application).where(Application.job_id == job_id).order_by(col(Application.id).desc())).all())
    reviews = list(
        session.exec(select(ReviewItem).where(ReviewItem.job_id == job_id, ReviewItem.status == "open")).all()
    )
    raw = job.raw or {}
    return templates.TemplateResponse(
        request,
        "job_detail.html",
        template_context(
            request,
            job=job,
            applications=apps,
            reviews=reviews,
            outreach=outreach_context(job),
            score_detail=raw.get("score_detail") or {},
            skip_reason=raw.get("skip_reason") or "",
            last_error=raw.get("last_error") or "",
            career_url=raw.get("career_url") or "",
            manual_statuses=MANUAL_STATUSES,
        ),
    )
