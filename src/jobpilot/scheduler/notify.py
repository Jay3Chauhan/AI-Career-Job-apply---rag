from __future__ import annotations

import logging

import httpx

from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)


def notify(message: str) -> None:
    """Send a notification via ntfy and/or Telegram when configured; always print."""
    text = (message or "").strip()
    if not text:
        return

    print(text, flush=True)

    settings = get_settings()

    if settings.ntfy_topic:
        topic = settings.ntfy_topic.strip().lstrip("/")
        url = f"https://ntfy.sh/{topic}"
        try:
            httpx.post(
                url,
                content=text.encode("utf-8"),
                headers={"Title": "JobPilot"},
                timeout=15.0,
            )
        except Exception as exc:
            logger.warning("ntfy notify failed: %s", exc)

    if settings.telegram_bot_token and settings.telegram_chat_id:
        api = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
        try:
            httpx.post(
                api,
                json={
                    "chat_id": settings.telegram_chat_id,
                    "text": text[:4000],
                    "disable_web_page_preview": True,
                },
                timeout=15.0,
            )
        except Exception as exc:
            logger.warning("Telegram notify failed: %s", exc)