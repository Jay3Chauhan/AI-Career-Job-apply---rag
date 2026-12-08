from __future__ import annotations

import asyncio
import logging
from typing import Any

from jobpilot.activity import log, progress, task
from jobpilot.config_loader import load_companies, load_search
from jobpilot.db.models import JobStatus
from jobpilot.db.session import get_session, init_db
from jobpilot.discovery.ats_apis import discover_ats_from_companies
from jobpilot.discovery.matcher import score_pending_jobs
from jobpilot.discovery.queue import enqueue_manual_urls, upsert_job

logger = logging.getLogger(__name__)


async def run_discovery(
    *,
    use_portals: bool = True,
    use_ats: bool = True,
    use_urls: bool = True,
) -> dict[str, Any]:
    """Pull jobs from company boards, manual URLs, and (optionally) LinkedIn, then score them."""
    init_db()
    search = load_search()
    stats: dict[str, Any] = {"ats_jobs": 0, "linkedin_jobs": 0, "manual_urls": 0, "new": 0, "existing": 0, "match": {}}

    if use_ats and any((search.ats_discovery or {}).values()):
        companies = load_companies().companies
        enabled = [c for c in companies if c.get("enabled", True)]
        log(f"Fetching {len(enabled)} company job boards (Greenhouse / Lever / Ashby)…")
        done = {"n": 0}

        def on_board(name: str, kept: int) -> None:
            done["n"] += 1
            progress(done["n"], len(enabled), f"Board: {name}")

        rows, report = await discover_ats_from_companies(companies, on_board=on_board)
        stats["ats_jobs"] = len(rows)
        stats["boards"] = report
        top = sorted(report["per_board"].items(), key=lambda kv: -kv[1]["kept"])[:8]
        log(
            f"Boards: {len(rows)} relevant India/remote jobs kept"
            + (f" — top: {', '.join(f'{k} {v['kept']}' for k, v in top if v['kept'])}" if top else "")
        )
        if report["filtered_out"]:
            log("Filtered out: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in report["filtered_out"].items()))
        for failed in report["boards_failed"]:
            log(f"Board failed: {failed}", "warn")
        with get_session() as session:
            for row in rows:
                fields = {k: v for k, v in row.items() if k != "status"}
                _, created = upsert_job(session, **fields, status=JobStatus.discovered.value)
                stats["new" if created else "existing"] += 1

    linkedin_cfg = (search.portals or {}).get("linkedin", {}) or {}
    if use_portals and linkedin_cfg.get("enabled") and linkedin_cfg.get("discover", False):
        from jobpilot.discovery.portal_search import browser_search_linkedin

        log("Searching LinkedIn in the saved browser profile…")
        li_rows = await browser_search_linkedin(search.keywords[:4], "India")
        stats["linkedin_jobs"] = len(li_rows)
        with get_session() as session:
            for row in li_rows:
                _, created = upsert_job(session, **row, status=JobStatus.discovered.value)
                stats["new" if created else "existing"] += 1

    if use_urls:
        with get_session() as session:
            manual = enqueue_manual_urls(session)
        stats["manual_urls"] = manual.get("created", 0)
        if manual.get("created"):
            log(f"Queued {manual['created']} new URL(s) from config/urls.txt", "ok")

    log(f"Discovery: {stats['new']} new jobs, {stats['existing']} already known")
    stats["match"] = score_pending_jobs()
    return stats


def run_discovery_task(task_id: int | None = None, **kwargs: Any) -> dict[str, Any]:
    with task("discover", "Discover + match jobs", task_id=task_id) as summary:
        result = asyncio.run(run_discovery(**kwargs))
        summary.update({k: v for k, v in result.items() if k != "boards"})
    return result
