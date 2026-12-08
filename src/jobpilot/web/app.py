from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from jobpilot.db import init_db
from jobpilot.web.routes import register_routes

WEB_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    from jobpilot import telegram_bot

    init_db()
    telegram_bot.start_in_background()
    yield
    telegram_bot.stop_background()


app = FastAPI(title="JobPilot Admin", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
register_routes(app)