"""Setup checks shown by `jobpilot doctor` and the dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func
from sqlmodel import select

from jobpilot.config_loader import load_companies, load_profile
from jobpilot.db.models import AnswerBankEntry, DocumentChunk
from jobpilot.db.session import get_session, init_db
from jobpilot.settings import get_settings

_PLACEHOLDERS = ("your full name", "you@gmail.com", "xxxxxxxx", "example", "changeme")


@dataclass
class Check:
    name: str
    level: str  # ok | warn | error
    detail: str
    fix: str = ""


def run_checks(*, test_llm: bool = False) -> list[Check]:
    init_db()
    s = get_settings()
    checks: list[Check] = []

    try:
        p = load_profile()
        personal = p.personal or {}
        missing = [k for k in ("full_name", "first_name", "last_name", "email", "phone") if not str(personal.get(k) or "").strip()]
        placeholder = [k for k, v in personal.items() if any(ph in str(v).lower() for ph in _PLACEHOLDERS)]
        if missing or placeholder:
            checks.append(Check("Profile", "error", f"Missing/placeholder: {', '.join(missing + placeholder)}", "Edit config/profile.yaml"))
        else:
            checks.append(Check("Profile", "ok", f"{personal.get('full_name')} · {personal.get('email')} · {personal.get('city')}"))
    except Exception as exc:
        checks.append(Check("Profile", "error", f"profile.yaml invalid: {exc}", "Fix YAML indentation"))

    if s.resume_path.is_file():
        checks.append(Check("Resume PDF", "ok", f"{s.resume_path.name} ({s.resume_path.stat().st_size // 1024} KB)"))
    else:
        checks.append(Check("Resume PDF", "error", "data/resume.pdf not found", "Copy your resume to data/resume.pdf"))

    with get_session() as session:
        chunks = int(session.exec(select(func.count()).select_from(DocumentChunk).where(DocumentChunk.source == "resume")).one())
        answers = int(session.exec(select(func.count()).select_from(AnswerBankEntry)).one())
    checks.append(
        Check("Resume indexed", "ok" if chunks else "error", f"{chunks} chunks", "" if chunks else "Run: jobpilot ingest")
    )
    checks.append(
        Check("Answer bank", "ok" if answers else "warn", f"{answers} saved answers", "" if answers else "Run: jobpilot ingest")
    )

    providers = [n for n, k in (("Groq", s.groq_api_key), ("Gemini", s.google_api_key), ("OpenRouter", s.openrouter_api_key)) if k]
    if providers:
        checks.append(Check("LLM keys", "ok", ", ".join(providers) + " + Ollama fallback"))
    else:
        checks.append(Check("LLM keys", "warn", "No cloud key; only local Ollama (slow)", "Add GROQ_API_KEY to .env"))

    if test_llm:
        checks.append(_llm_check())

    if s.gmail_address and s.gmail_app_password:
        checks.append(Check("Gmail (OTP)", "ok", s.gmail_address))
    else:
        checks.append(Check("Gmail (OTP)", "warn", "Not configured; email codes go to review", "Set GMAIL_ADDRESS + GMAIL_APP_PASSWORD"))

    if s.telegram_bot_token and s.telegram_chat_id:
        checks.append(Check("Telegram bot", "ok", "Share job links from your phone"))
    elif s.telegram_bot_token:
        checks.append(Check("Telegram bot", "warn", "Token set, chat id missing", "Message your bot once; it replies with the TELEGRAM_CHAT_ID to put in .env"))
    else:
        checks.append(Check("Telegram bot", "warn", "Not configured", "Create a bot with @BotFather and set TELEGRAM_BOT_TOKEN in .env"))

    try:
        companies = [c for c in load_companies().companies if c.get("enabled", True)]
        checks.append(Check("Job boards", "ok" if companies else "warn", f"{len(companies)} company boards enabled", "" if companies else "Add boards to config/companies.yaml"))
    except Exception as exc:
        checks.append(Check("Job boards", "error", f"companies.yaml invalid: {exc}", "Fix YAML indentation"))

    from jobpilot.web.state import effective_dry_run

    checks.append(
        Check(
            "Mode",
            "ok" if effective_dry_run() else "warn",
            "Dry run: fills forms, never clicks final Submit" if effective_dry_run() else "LIVE: applications are really submitted",
        )
    )
    return checks


def _llm_check() -> Check:
    import time

    from jobpilot.llm.router import chat_json, get_router

    t = time.time()
    try:
        parsed = chat_json([{"role": "user", "content": "Say ok"}], schema_hint='{"ok": true}', purpose="health", router=get_router())
        from jobpilot.db.models import LlmUsage

        with get_session() as session:
            last = session.exec(select(LlmUsage).where(LlmUsage.success.is_(True)).order_by(LlmUsage.id.desc())).first()  # type: ignore[union-attr]
        who = f"{last.provider} / {last.model}" if last else "?"
        return Check("LLM test", "ok" if parsed else "warn", f"{who} answered in {time.time() - t:.1f}s")
    except Exception as exc:
        return Check("LLM test", "error", str(exc)[:300], "Check API keys / start Ollama")


def as_dicts(checks: list[Check]) -> list[dict[str, Any]]:
    return [c.__dict__ for c in checks]
