from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlmodel import Session

from jobpilot.db.session import get_session
from jobpilot.settings import Settings, get_settings
from jobpilot.web.state import effective_dry_run

WEB_ROOT = Path(__file__).resolve().parent

templates = Jinja2Templates(directory=str(WEB_ROOT / "templates"))

# Badge colour per status (jobs, applications, tasks, log levels).
STATUS_TONE: dict[str, str] = {
    "queued": "info",
    "ready": "ok",
    "applied": "ok",
    "submitted": "ok",
    "dry_run_filled": "ok",
    "success": "ok",
    "ok": "ok",
    "applying": "run",
    "running": "run",
    "needs_review": "warn",
    "warn": "warn",
    "scored": "muted",
    "discovered": "muted",
    "skipped": "muted",
    "already_applied": "muted",
    "closed": "muted",
    "cancelled": "muted",
    "dismissed": "muted",
    "failed": "err",
    "error": "err",
}

STATUS_LABEL: dict[str, str] = {
    "needs_review": "needs review",
    "dry_run_filled": "filled (dry run)",
    "already_applied": "already applied",
    "ready": "ready to submit",
}


def fmt_dt(value: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone().strftime(fmt)


def ago(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    secs = int((datetime.now(timezone.utc) - value).total_seconds())
    if secs < 45:
        return "just now"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def duration(start: datetime | None, end: datetime | None = None) -> str:
    if start is None:
        return ""
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    end = end or datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    secs = max(0, int((end - start).total_seconds()))
    return f"{secs // 60}m {secs % 60:02d}s" if secs >= 60 else f"{secs}s"


def truncate(text: str, length: int = 80) -> str:
    text = text or ""
    if len(text) <= length:
        return text
    return text[: length - 1] + "…"


def tone(status: str) -> str:
    return STATUS_TONE.get(str(status or ""), "muted")


def status_label(status: str) -> str:
    return STATUS_LABEL.get(str(status or ""), str(status or "").replace("_", " "))


def screenshot_url(path_str: str | None) -> str | None:
    if not path_str:
        return None
    name = Path(str(path_str)).name
    if not name.endswith(".png"):
        return None
    return f"/media/screenshots/{name}"


def settings_ctx() -> dict[str, Any]:
    s = get_settings()
    return {
        "settings": s,
        "dry_run": effective_dry_run(),
        "profile_path": s.config_dir / "profile.yaml",
    }


for _name, _fn in {
    "fmt_dt": fmt_dt,
    "ago": ago,
    "duration": duration,
    "truncate": truncate,
    "tone": tone,
    "status_label": status_label,
    "screenshot_url": screenshot_url,
}.items():
    templates.env.globals[_name] = _fn
    templates.env.filters[_name] = _fn


def _open_review_count() -> int:
    from sqlalchemy import func
    from sqlmodel import select

    from jobpilot.db.models import ReviewItem

    try:
        with get_session() as session:
            return int(session.exec(select(func.count()).select_from(ReviewItem).where(ReviewItem.status == "open")).one())
    except Exception:
        return 0


def template_context(request: Request, **extra: Any) -> dict[str, Any]:
    ctx = {"request": request, **settings_ctx()}
    if request.headers.get("HX-Request") != "true":
        ctx["open_review_count"] = _open_review_count()
    ctx.update(extra)
    return ctx


def is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def toast(request: Request, message: str, level: str = "ok", *, redirect: str = "/", refresh: bool = True) -> Any:
    """HTMX: a toast + 'jp:refresh' event so live panels update now. Plain form post: redirect back."""
    if not is_htmx(request):
        return RedirectResponse(url=redirect, status_code=303)
    resp = templates.TemplateResponse(request, "partials/toast.html", template_context(request, level=level, message=message))
    if refresh:
        resp.headers["HX-Trigger"] = "jp:refresh"
    return resp


def empty(request: Request, *, refresh: bool = True) -> HTMLResponse:
    resp = HTMLResponse("")
    if refresh:
        resp.headers["HX-Trigger"] = "jp:refresh"
    return resp


def get_db() -> Generator[Session, None, None]:
    with get_session() as session:
        yield session


def current_settings() -> Settings:
    return get_settings()
