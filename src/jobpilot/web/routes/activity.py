from __future__ import annotations

from fastapi import APIRouter, Query, Request
from sqlmodel import select

from jobpilot import activity
from jobpilot.db.models import TaskRun
from jobpilot.db.session import get_session
from jobpilot.web.deps import template_context, templates

router = APIRouter(tags=["activity"])


def _running() -> list[TaskRun]:
    activity.recover_stale()
    with get_session() as session:
        return list(session.exec(select(TaskRun).where(TaskRun.status == "running").order_by(TaskRun.id.desc())).all())


def _panel_ctx(limit: int, job_id: int | None, task_id: int | None) -> dict[str, object]:
    running = _running()
    recent = [t for t in activity.recent_tasks(8) if t.status != "running"][:5]
    logs = activity.recent_logs(limit, task_id=task_id, job_id=job_id)
    return {"running": running, "recent": recent, "logs": logs, "job_id": job_id}


@router.get("/activity")
def activity_page(request: Request, task: int | None = Query(None)) -> object:
    ctx = _panel_ctx(250, None, task)
    ctx["tasks"] = activity.recent_tasks(30)
    ctx["filter_task"] = task
    return templates.TemplateResponse(request, "activity.html", template_context(request, **ctx))


@router.get("/activity/panel")
def activity_panel(
    request: Request,
    limit: int = Query(40),
    job_id: int | None = Query(None),
    compact: int = Query(0),
) -> object:
    ctx = _panel_ctx(max(5, min(300, limit)), job_id, None)
    ctx["compact"] = bool(compact)
    return templates.TemplateResponse(request, "partials/activity_panel.html", template_context(request, **ctx))


@router.get("/activity/indicator")
def activity_indicator(request: Request) -> object:
    return templates.TemplateResponse(
        request, "partials/indicator.html", template_context(request, running=_running())
    )
