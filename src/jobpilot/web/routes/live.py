from __future__ import annotations

from fastapi import APIRouter, Request

from jobpilot.settings import get_settings
from jobpilot.web.deps import screenshot_url, template_context, templates

router = APIRouter(tags=["live"])


def _latest_shots(limit: int = 12) -> list[dict[str, str]]:
    folder = get_settings().screenshots_dir
    if not folder.is_dir():
        return []
    files = sorted(folder.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return [{"url": screenshot_url(str(p)) or "", "name": p.stem} for p in files]


@router.get("/live")
def live_view(request: Request) -> object:
    settings = get_settings()
    return templates.TemplateResponse(
        request,
        "live.html",
        template_context(request, shots=_latest_shots(), headless=settings.headless),
    )


@router.get("/live/shots")
def live_shots(request: Request) -> object:
    return templates.TemplateResponse(request, "partials/shots.html", template_context(request, shots=_latest_shots()))
