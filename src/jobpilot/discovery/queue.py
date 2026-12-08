from __future__ import annotations

from typing import Any

from sqlmodel import Session, select

from jobpilot.config_loader import load_manual_urls
from jobpilot.db.models import Job, JobStatus, utcnow
from jobpilot.discovery.portal_search import parse_job_from_url

_METADATA_KEYS = ("title", "company", "location", "description", "source", "ats")


def upsert_job(session: Session, *, force_status: bool = False, **fields: Any) -> tuple[Job, bool]:
    """
    Insert or update a job keyed by URL. Returns (job, created).

    Existing jobs keep their status/score (so re-discovery never resets applied,
    ready, or review jobs) unless ``force_status`` is set.
    """
    url = (fields.get("url") or "").strip()
    if not url:
        raise ValueError("upsert_job requires url")

    existing = session.exec(select(Job).where(Job.url == url)).first()
    now = utcnow()
    raw = fields.pop("raw", None)

    if existing:
        for key in _METADATA_KEYS:
            value = fields.get(key)
            if value:
                # Don't replace a real title with a URL-slug guess.
                if key == "title" and existing.title and (raw or {}).get("parsed_from_url"):
                    continue
                setattr(existing, key, value)
        if force_status:
            if "status" in fields:
                existing.status = fields["status"]
            if "match_score" in fields:
                existing.match_score = float(fields["match_score"])
        if raw is not None:
            merged = dict(existing.raw or {})
            merged.update(raw if isinstance(raw, dict) else {"payload": raw})
            existing.raw = merged
        existing.updated_at = now
        session.add(existing)
        session.commit()
        session.refresh(existing)
        return existing, False

    job = Job(
        title=fields.get("title", "") or "",
        company=fields.get("company", "") or "",
        location=fields.get("location", "") or "",
        url=url,
        source=fields.get("source", "manual") or "manual",
        ats=fields.get("ats", "") or "",
        description=fields.get("description", "") or "",
        match_score=float(fields.get("match_score", 0.0) or 0.0),
        status=fields.get("status", JobStatus.discovered.value),
        raw=raw if isinstance(raw, dict) else ({} if raw is None else {"payload": raw}),
        created_at=now,
        updated_at=now,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job, True


def enqueue_manual_urls(session: Session) -> dict[str, int]:
    """Queue new URLs from config/urls.txt directly (you chose them, so no matching)."""
    stats = {"urls": 0, "created": 0, "updated": 0}
    for url in load_manual_urls():
        stats["urls"] += 1
        if session.exec(select(Job).where(Job.url == url)).first() is not None:
            stats["updated"] += 1
            continue
        meta = parse_job_from_url(url)
        upsert_job(
            session,
            url=meta.get("url") or url,
            title=meta.get("title", ""),
            company=meta.get("company", ""),
            location=meta.get("location", ""),
            description=meta.get("description", ""),
            source="manual",
            ats=meta.get("ats", ""),
            status=JobStatus.queued.value,
            match_score=1.0,
            raw=meta.get("raw"),
        )
        stats["created"] += 1
    return stats
