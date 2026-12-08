from __future__ import annotations

from fastapi import FastAPI

from jobpilot.web.routes.accounts import router as accounts_router
from jobpilot.web.routes.activity import router as activity_router
from jobpilot.web.routes.answers import router as answers_router
from jobpilot.web.routes.applications import router as applications_router
from jobpilot.web.routes.controls import router as controls_router
from jobpilot.web.routes.jobs import router as jobs_router
from jobpilot.web.routes.live import router as live_router
from jobpilot.web.routes.overview import router as overview_router
from jobpilot.web.routes.profile import router as profile_router
from jobpilot.web.routes.review import router as review_router
from jobpilot.web.routes.settings_page import router as settings_router


def register_routes(app: FastAPI) -> None:
    app.include_router(overview_router)
    app.include_router(jobs_router)
    app.include_router(review_router)
    app.include_router(answers_router)
    app.include_router(profile_router)
    app.include_router(accounts_router)
    app.include_router(applications_router)
    app.include_router(settings_router)
    app.include_router(controls_router)
    app.include_router(live_router)
    app.include_router(activity_router)