from __future__ import annotations

import logging

from fastapi import APIRouter, Form, Request

from jobpilot import activity
from jobpilot.web.deps import template_context, templates, toast
from jobpilot.web.state import effective_dry_run, set_dry_run_override
from jobpilot.web.tasks import TaskBusy, launch

logger = logging.getLogger(__name__)

router = APIRouter(tags=["controls"])


def _mode() -> str:
    return "dry run" if effective_dry_run() else "LIVE"


def start_apply(job_ids: list[int] | None = None, limit: int = 5, *, dry: bool | None = None) -> int:
    from jobpilot.engine.runner import apply_jobs

    dry = effective_dry_run() if dry is None else dry
    mode = "dry run" if dry else "LIVE"
    if job_ids and len(job_ids) == 1:
        kind, title = "apply_one", f"Apply ({mode}) to job #{job_ids[0]}"
    elif job_ids:
        kind, title = "apply", f"Apply ({mode}) to {len(job_ids)} selected job(s)"
    else:
        kind, title = "apply", f"Apply ({mode}) to next {limit} queued job(s)"
    return launch(kind, title, apply_jobs, limit=len(job_ids) if job_ids else limit, dry_run=dry, job_ids=job_ids)


@router.post("/controls/dry-run")
def toggle_dry_run(request: Request, enabled: str = Form("true")) -> object:
    on = enabled.lower() in ("true", "1", "on", "yes")
    set_dry_run_override(on)
    msg = "Dry run ON: forms are filled but never submitted." if on else "LIVE mode: applications will really be submitted."
    resp = toast(request, msg, "ok" if on else "warn", redirect=request.headers.get("referer") or "/")
    if request.headers.get("HX-Request"):
        resp.headers["HX-Refresh"] = "true"
    return resp


@router.post("/controls/discover")
def control_discover(request: Request) -> object:
    from jobpilot.discovery.pipeline import run_discovery_task

    try:
        launch("discover", "Discover + match jobs", run_discovery_task)
    except TaskBusy as busy:
        return toast(request, f"Wait: {busy.running_title} is still running.", "warn")
    return toast(request, "Discovery started: fetching company job boards…")


@router.post("/controls/match")
def control_match(request: Request, rescore: str = Form("")) -> object:
    from jobpilot.discovery.matcher import run_match_task

    full = rescore.lower() in ("1", "true", "on", "yes")
    try:
        launch("match", "Re-score all un-applied jobs" if full else "Match jobs to resume", run_match_task, rescore=full)
    except TaskBusy as busy:
        return toast(request, f"Wait: {busy.running_title} is still running.", "warn")
    return toast(request, "Re-scoring every un-applied job…" if full else "Scoring new jobs against your resume…")


@router.post("/controls/apply")
def control_apply(request: Request, limit: int = Form(5)) -> object:
    limit = max(1, min(50, int(limit)))
    try:
        start_apply(limit=limit)
    except TaskBusy as busy:
        return toast(request, f"Wait: {busy.running_title} is still running.", "warn")
    return toast(request, f"Applying ({_mode()}) to up to {limit} job(s)… watch Activity for progress.")


@router.post("/controls/apply-job/{job_id}")
def control_apply_job(request: Request, job_id: int) -> object:
    try:
        start_apply(job_ids=[job_id])
    except TaskBusy as busy:
        return toast(request, f"Wait: {busy.running_title} is still running.", "warn")
    return toast(request, f"Applying ({_mode()}) to job #{job_id}…")


@router.post("/controls/browser")
def control_browser(request: Request, url: str = Form("https://www.linkedin.com/login")) -> object:
    from jobpilot.browser.login import open_login_browser

    url = url.strip()
    if not url.startswith(("http://", "https://")):
        return toast(request, "Give a full https:// link.", "err")
    try:
        launch("browser", "Login browser", open_login_browser, url)
    except TaskBusy as busy:
        return toast(request, f"Wait: {busy.running_title} is still running.", "warn")
    return toast(request, "Opening the JobPilot browser on this PC — log in / sign up, then close the window.")


@router.post("/controls/cancel/{task_id}")
def control_cancel(request: Request, task_id: int) -> object:
    if activity.request_cancel(task_id):
        return toast(request, "Stopping after the current step…", "warn")
    return toast(request, "That task already finished.", "info")


@router.get("/controls/health")
def control_health(request: Request, test_llm: str = "") -> object:
    from jobpilot.health import as_dicts, run_checks

    checks = as_dicts(run_checks(test_llm=test_llm.lower() in ("1", "true", "yes")))
    return templates.TemplateResponse(request, "partials/health.html", template_context(request, checks=checks))
