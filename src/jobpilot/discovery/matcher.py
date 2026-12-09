from __future__ import annotations

import logging
from typing import Any

from sqlmodel import Session, select

from jobpilot.config_loader import SearchConfig, load_search
from jobpilot.db.models import DocumentChunk, Job, JobStatus
from jobpilot.db.session import get_session
from jobpilot.discovery.filters import clear_caches, my_years, stretch_years, title_relevance
from jobpilot.discovery.fit import experience_fit, stack_fit
from jobpilot.geo import is_india, location_fit, title_names_foreign_place
from jobpilot.llm.router import LLMRouter
from jobpilot.rag.embeddings import cosine_similarity, embed_texts

logger = logging.getLogger(__name__)

# Weights of the final score (0..1); the sum is then scaled by the experience fit.
W_TITLE, W_STACK, W_LOCATION, W_RESUME = 0.35, 0.20, 0.15, 0.30


def _resume_chunk_embeddings(session: Session) -> list[list[float]]:
    chunks = session.exec(select(DocumentChunk).where(DocumentChunk.source == "resume")).all()
    return [c.embedding for c in chunks if c.embedding]


def _resume_similarity(job_emb: list[float], chunk_embs: list[list[float]]) -> float:
    """Mean of the top-3 chunk similarities, rescaled from bge's typical 0.55-0.85 band to 0-1."""
    if not job_emb or not chunk_embs:
        return 0.5
    sims = sorted((cosine_similarity(job_emb, e) for e in chunk_embs), reverse=True)[:3]
    raw = sum(sims) / len(sims)
    return max(0.0, min(1.0, (raw - 0.55) / 0.30))


def _matches_exclude(job: Job, cfg: SearchConfig) -> tuple[bool, str]:
    hay = f"{job.title} {job.description}".lower()
    for company in cfg.exclude_companies:
        if company and company.lower() in (job.company or "").lower():
            return True, f"excluded company: {company}"
    for kw in cfg.exclude_keywords:
        if kw and kw.lower() in hay:
            return True, f"excluded keyword: {kw}"
    return False, ""


def _job_text(job: Job) -> str:
    return " ".join(p for p in (job.title, job.title, job.location, (job.description or "")[:1500]) if p).strip()


def score_job(job: Job, emb: list[float] | None, chunk_embs: list[list[float]]) -> tuple[float, dict[str, Any]]:
    title_s, title_reason = title_relevance(job.title)
    loc_s = location_fit(job.location)
    if not is_india(job.location) and title_names_foreign_place(job.title):
        loc_s = 0.0
    res_s = _resume_similarity(emb or [], chunk_embs)
    stack_s, stack_note, stack_skip = stack_fit(job.title, job.description or "")
    exp_f, exp_note, exp_skip = experience_fit(job.description or "", my_years(), stretch_years())
    detail: dict[str, Any] = {
        "title": round(title_s, 2),
        "stack": round(stack_s, 2),
        "location": round(loc_s, 2),
        "resume": round(res_s, 2),
    }
    if stack_note:
        detail["stack_note"] = stack_note
    if exp_note:
        detail["experience"] = exp_note
    if title_reason:
        detail["skip_reason"] = title_reason.replace("_", " ")
        return 0.0, detail
    if loc_s < 0.5:
        detail["skip_reason"] = "location outside India/remote"
        return 0.0, detail
    for reason in (stack_skip, exp_skip):
        if reason:
            detail["skip_reason"] = reason
            return 0.0, detail
    score = (W_TITLE * title_s + W_STACK * stack_s + W_LOCATION * loc_s + W_RESUME * res_s) * exp_f
    return round(score, 4), detail


def score_pending_jobs(
    session: Session | None = None,
    *,
    search: SearchConfig | None = None,
    llm: LLMRouter | None = None,
    limit: int | None = 400,
    use_borderline_llm: bool = False,
    rescore: bool = False,
) -> dict[str, int]:
    """
    Score 'discovered' jobs: title fit + location fit + resume similarity → queued/scored/skipped.

    ``rescore`` also re-evaluates discovered (non-manual) jobs that are queued/scored/skipped
    but never attempted, e.g. after changing keywords or weights.
    """
    from jobpilot.activity import log, progress

    cfg = search or load_search()
    clear_caches()
    threshold = cfg.match_threshold
    stats = {"examined": 0, "queued": 0, "scored": 0, "skipped": 0}

    def _run(sess: Session) -> None:
        chunk_embs = _resume_chunk_embeddings(sess)
        if not chunk_embs:
            log("Resume not ingested yet (run `jobpilot ingest`); scoring by title/location only", "warn")
        statuses = [JobStatus.discovered.value]
        if rescore:
            statuses += [JobStatus.queued.value, JobStatus.scored.value, JobStatus.skipped.value]
        query = select(Job).where(Job.status.in_(statuses))  # type: ignore[union-attr]
        if rescore:
            query = query.where(Job.source != "manual")
        jobs = list(sess.exec(query.order_by(Job.id.desc())).all())
        if rescore:
            jobs = [j for j in jobs if not (j.raw or {}).get("last_application_id")]
        if limit is not None and not rescore:
            jobs = jobs[:limit]
        if not jobs:
            return
        progress(0, len(jobs), "Scoring jobs")

        pending: list[Job] = []
        for job in jobs:
            stats["examined"] += 1
            excluded, reason = _matches_exclude(job, cfg)
            if excluded:
                job.match_score = 0.0
                job.status = JobStatus.skipped.value
                job.raw = {**(job.raw or {}), "skip_reason": reason}
                stats["skipped"] += 1
                sess.add(job)
            else:
                pending.append(job)

        embeddings: list[list[float]] = []
        if pending and chunk_embs:
            embeddings = embed_texts([_job_text(j)[:3000] for j in pending])
        for i, job in enumerate(pending):
            score, detail = score_job(job, embeddings[i] if embeddings else None, chunk_embs)
            job.match_score = score
            raw = {**(job.raw or {}), "score_detail": detail}
            if detail.get("skip_reason"):
                job.status = JobStatus.skipped.value
                raw["skip_reason"] = detail["skip_reason"]
                stats["skipped"] += 1
            elif score >= threshold:
                job.status = JobStatus.queued.value
                stats["queued"] += 1
            else:
                job.status = JobStatus.scored.value
                stats["scored"] += 1
            job.raw = raw
            sess.add(job)
        sess.commit()
        progress(len(jobs), len(jobs), "Scoring done")

    if session is not None:
        _run(session)
    else:
        with get_session() as sess:
            _run(sess)
    log(
        f"Matching: {stats['queued']} queued, {stats['scored']} below threshold {threshold}, "
        f"{stats['skipped']} skipped (of {stats['examined']})",
        "ok" if stats["queued"] else "info",
    )
    return stats


def run_match_task(task_id: int | None = None, *, rescore: bool = False) -> dict[str, int]:
    from jobpilot.activity import task

    title = "Re-score all un-applied jobs" if rescore else "Match jobs to resume"
    with task("match", title, task_id=task_id) as summary:
        result = score_pending_jobs(rescore=rescore)
        summary.update(result)
    return result
