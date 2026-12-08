from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy import func
from sqlmodel import Session, col, select

from jobpilot.db.models import Application, Job, ReviewItem
from jobpilot.settings import get_settings
from jobpilot.web.deps import get_db, screenshot_url, template_context, templates

router = APIRouter(tags=["applications"])

PER_PAGE = 50


@router.get("/media/screenshots/{filename}")
def serve_screenshot(filename: str) -> FileResponse:
    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=404)
    settings = get_settings()
    base = settings.screenshots_dir.resolve()
    path = (settings.screenshots_dir / filename).resolve()
    if not str(path).startswith(str(base)) or not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path)


@router.get("/applications")
def applications_list(
    request: Request,
    session: Session = Depends(get_db),
    status: str = Query(""),
    page: int = Query(1),
) -> object:
    stmt = select(Application)
    if status:
        stmt = stmt.where(Application.status == status)
    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    pages = max(1, -(-total // PER_PAGE))
    page = max(1, min(page, pages))
    apps = list(session.exec(stmt.order_by(col(Application.id).desc()).offset((page - 1) * PER_PAGE).limit(PER_PAGE)).all())
    ids = list({a.job_id for a in apps})
    job_map = {j.id: j for j in session.exec(select(Job).where(col(Job.id).in_(ids))).all()} if ids else {}
    counts = {str(s): int(n) for s, n in session.exec(select(Application.status, func.count()).group_by(Application.status)).all()}
    return templates.TemplateResponse(
        request,
        "applications.html",
        template_context(
            request,
            applications=apps,
            job_map=job_map,
            counts=counts,
            filter_status=status,
            page=page,
            pages=pages,
            total=total,
        ),
    )


@router.get("/applications/{app_id}")
def application_detail(request: Request, app_id: int, session: Session = Depends(get_db)) -> object:
    app_row = session.get(Application, app_id)
    if app_row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    job = session.get(Job, app_row.job_id)
    steps = []
    for step in app_row.steps or []:
        if not isinstance(step, dict):
            continue
        enriched = dict(step)
        enriched["screenshot_url"] = screenshot_url(step.get("screenshot"))
        enriched["filled"] = [f for f in step.get("filled") or [] if isinstance(f, dict)]
        steps.append(enriched)
    reviews = list(session.exec(select(ReviewItem).where(ReviewItem.application_id == app_id)).all())
    return templates.TemplateResponse(
        request,
        "application_detail.html",
        template_context(request, application=app_row, job=job, steps=steps, reviews=reviews),
    )
