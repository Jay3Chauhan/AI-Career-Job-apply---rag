from __future__ import annotations

from fastapi import APIRouter, Request

from jobpilot.config_loader import load_search
from jobpilot.llm.quota import PROVIDER_DAILY_LIMITS, PROVIDER_ORDER, get_quota_tracker
from jobpilot.settings import get_settings
from jobpilot.web.deps import template_context, templates

router = APIRouter(tags=["settings"])


@router.get("/settings")
def settings_page(request: Request) -> object:
    settings = get_settings()
    search = load_search()
    try:
        tracker = get_quota_tracker()
        quota = {p: tracker.daily_count(p) for p in PROVIDER_ORDER}
    except Exception:
        quota = {}
    keys = {
        "groq": bool(settings.groq_api_key),
        "gemini": bool(settings.google_api_key),
        "openrouter": bool(settings.openrouter_api_key),
        "ollama": True,
    }
    return templates.TemplateResponse(
        request,
        "settings.html",
        template_context(
            request,
            match_threshold=search.match_threshold,
            llm_threshold=settings.llm_confidence_threshold,
            headless=settings.headless,
            quota=quota,
            keys=keys,
            provider_limits=PROVIDER_DAILY_LIMITS,
            keywords=search.keywords,
        ),
    )
