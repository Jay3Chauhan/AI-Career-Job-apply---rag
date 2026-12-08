"""Referral / recruiter / hiring-manager outreach drafts for a job.

Drafts only: nothing is sent automatically, and contacts are never guessed. The user finds the
person via the search links and sends the message (mailto / copy-paste / LinkedIn).
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote, quote_plus

from jobpilot.config_loader import load_profile
from jobpilot.db.models import Job, utcnow
from jobpilot.db.session import get_session

logger = logging.getLogger(__name__)

_SCHEMA = (
    'an object {"connection_note": str (<=280 characters, LinkedIn connect note to an employee for a referral), '
    '"referral_message": str (<=120 words, sent after they accept), '
    '"email_subject": str, "email_body": str (<=150 words, to a recruiter / hiring manager), '
    '"followup_email": str (<=70 words, 5-7 days later)}'
)


def people_search_links(company: str, title: str) -> list[dict[str, str]]:
    role = "AI engineer" if any(k in title.lower() for k in ("ai", "ml", "llm", "genai", "machine learning")) else "software engineer"
    queries = [
        ("Recruiters / talent team", f"{company} recruiter India"),
        ("Engineering managers", f"{company} engineering manager {role}"),
        ("Engineers to ask for a referral", f"{company} {role} India"),
    ]
    links = [
        {"label": label, "url": f"https://www.linkedin.com/search/results/people/?keywords={quote_plus(q)}&origin=GLOBAL_SEARCH_HEADER"}
        for label, q in queries
    ]
    xray = f'site:linkedin.com/in "{company}" ("talent acquisition" OR recruiter OR "engineering manager") India'
    links.append({"label": "Google search for recruiters", "url": f"https://www.google.com/search?q={quote_plus(xray)}"})
    return links


def _resume_context(job: Job) -> str:
    try:
        from jobpilot.rag.store import search_chunks

        hits = search_chunks(f"{job.title} {job.company} {(job.description or '')[:600]}", k=4)
        return "\n\n".join((h.chunk.text if hasattr(h, "chunk") else str(h)) for h in hits)
    except Exception as exc:
        logger.debug("resume context unavailable: %s", exc)
        return ""


def _fallback(job: Job, name: str, skills: str) -> dict[str, str]:
    return {
        "connection_note": (
            f"Hi, I'm {name}, a software engineer working with {skills}. I'm applying for the {job.title} role at "
            f"{job.company} and would value a quick chat or a referral if you think I'd fit. Thanks!"
        )[:280],
        "referral_message": (
            f"Thanks for connecting! I've applied / am applying for {job.title} at {job.company} ({job.url}). "
            f"I work with {skills}. If you're comfortable, a referral would mean a lot — happy to share my resume."
        ),
        "email_subject": f"Application: {job.title} — {name}",
        "email_body": (
            f"Hi,\n\nI'm {name}, a software engineer working with {skills}. I'd like to be considered for the "
            f"{job.title} role at {job.company} ({job.url}). My resume is attached; I'd welcome a short call.\n\nThanks,\n{name}"
        ),
        "followup_email": f"Hi, following up on my note about the {job.title} role — still very interested. Thanks, {name}",
    }


def generate_drafts(job: Job) -> dict[str, str]:
    profile = load_profile()
    p, e = profile.personal or {}, profile.experience or {}
    name = str(p.get("full_name") or "")
    skills_d = e.get("skills") or {}
    skills = ", ".join(list(skills_d)[:5]) if isinstance(skills_d, dict) else str(skills_d)[:80]
    facts = (
        f"Name: {name}\nCurrent: {e.get('current_title', '')} at {e.get('current_company', '')}\n"
        f"Total experience: {e.get('total_years', '')} years\nSkills: {skills}\n"
        f"LinkedIn: {p.get('linkedin_url', '')}\nGitHub: {p.get('github_url', '')}\nPortfolio: {p.get('portfolio_url', '')}"
    )
    messages = [
        {
            "role": "system",
            "content": (
                "You write short, specific, honest outreach messages for a job seeker in India. "
                "Use ONLY facts from the candidate profile and resume context. Never invent employers, metrics, "
                "projects, or mutual connections. No flattery, no emojis, no placeholders like [Name] — address "
                "the reader as 'Hi' so it works for anyone. Mention one concrete, relevant skill/project match. "
                "Do not add a signature; it is appended automatically."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Job: {job.title} at {job.company} ({job.location})\nLink: {job.url}\n"
                f"Job description (excerpt):\n{(job.description or '')[:2000]}\n\n"
                f"Candidate profile:\n{facts}\n\nResume context:\n{_resume_context(job)}"
            ),
        },
    ]
    try:
        from jobpilot.llm.router import chat_json

        out = chat_json(messages, _SCHEMA, purpose="outreach")
        drafts = {k: str(out.get(k) or "").strip() for k in ("connection_note", "referral_message", "email_subject", "email_body", "followup_email")}
        if all(drafts.values()):
            drafts["connection_note"] = drafts["connection_note"][:300]
            signature = "\n".join(x for x in (name, str(p.get("phone") or ""), str(p.get("linkedin_url") or "")) if x)
            for key in ("email_body", "followup_email"):
                if name and name.split()[0] not in drafts[key][-60:]:
                    drafts[key] = f"{drafts[key].rstrip()}\n\nBest regards,\n{signature}"
            return drafts
    except Exception as exc:
        logger.warning("outreach LLM failed, using template: %s", exc)
    return _fallback(job, name, skills)


def drafts_for_job(job_id: int, *, refresh: bool = False) -> list[dict[str, str]]:
    """Drafts as display blocks (cached on the job)."""
    with get_session() as db:
        job = db.get(Job, job_id)
        if job is None:
            raise ValueError(f"job #{job_id} not found")
        cached = (job.raw or {}).get("outreach")
        if not cached or refresh:
            cached = {**generate_drafts(job), "generated_at": utcnow().isoformat()}
            job.raw = {**(job.raw or {}), "outreach": cached}
            db.add(job)
            db.commit()
        title, company = job.title, job.company
    return [
        {"title": "LinkedIn connection note (referral)", "text": cached["connection_note"]},
        {"title": "After they accept — referral ask", "text": cached["referral_message"]},
        {"title": f"Email to recruiter / hiring manager — {cached['email_subject']}", "text": cached["email_body"]},
        {"title": "Follow-up (5–7 days later)", "text": cached["followup_email"]},
        {
            "title": "Find the right people",
            "text": "\n".join(f"{x['label']}: {x['url']}" for x in people_search_links(company, title)),
        },
    ]


def mailto(subject: str, body: str, to: str = "") -> str:
    return f"mailto:{quote(to)}?subject={quote(subject)}&body={quote(body)}"


def outreach_context(job: Job) -> dict[str, Any]:
    """Template data for the job page."""
    cached = (job.raw or {}).get("outreach") or {}
    return {
        "drafts": cached,
        "links": people_search_links(job.company, job.title),
        "mailto": mailto(cached.get("email_subject", ""), cached.get("email_body", "")) if cached else "",
    }
