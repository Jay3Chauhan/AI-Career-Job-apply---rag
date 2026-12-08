from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Any

import httpx

from jobpilot.discovery.filters import board_prefilter, title_relevance

logger = logging.getLogger(__name__)

JobDict = dict[str, Any]

DEFAULT_BOARD_LIMIT = 25
_HEADERS = {"User-Agent": "Mozilla/5.0 (JobPilot job discovery)"}


def _strip_html(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _rank_and_cap(rows: list[JobDict], limit: int) -> list[JobDict]:
    rows.sort(key=lambda r: title_relevance(r.get("title", ""))[0], reverse=True)
    return rows[: max(1, limit)]


def _keep(title: str, location: str, stats: dict[str, int]) -> bool:
    ok, reason = board_prefilter(title, location)
    if not ok:
        stats[reason] = stats.get(reason, 0) + 1
    return ok


def greenhouse_job_url(board: str, job_id: Any) -> str:
    if not board or not job_id:
        return ""
    return f"https://job-boards.greenhouse.io/{board}/jobs/{job_id}"


async def fetch_greenhouse_board(
    token: str,
    company_name: str = "",
    *,
    limit: int = DEFAULT_BOARD_LIMIT,
    stats: dict[str, int] | None = None,
) -> list[JobDict]:
    """Greenhouse board → filter by India/remote + relevant title → fetch descriptions."""
    stats = stats if stats is not None else {}
    base = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
    async with httpx.AsyncClient(timeout=45.0, headers=_HEADERS) as client:
        resp = await client.get(base, params={"content": "false"})
        resp.raise_for_status()
        listing = resp.json().get("jobs") or []
        stats["listed"] = stats.get("listed", 0) + len(listing)
        rows: list[JobDict] = []
        for row in listing:
            loc = (row.get("location") or {}).get("name", "") if isinstance(row.get("location"), dict) else str(row.get("location") or "")
            if not _keep(row.get("title", ""), loc, stats):
                continue
            rows.append(
                {
                    "title": (row.get("title") or "").strip(),
                    "company": company_name or token,
                    "location": loc,
                    # Company career pages wrap the form in an iframe; the hosted board URL is fillable directly.
                    "url": greenhouse_job_url(token, row.get("id")) or row.get("absolute_url", ""),
                    "description": "",
                    "source": "greenhouse",
                    "ats": "greenhouse",
                    "raw": {
                        "id": row.get("id"),
                        "board": token,
                        "updated_at": row.get("updated_at"),
                        "career_url": row.get("absolute_url", ""),
                    },
                }
            )
        rows = _rank_and_cap(rows, limit)

        sem = asyncio.Semaphore(6)

        async def _describe(r: JobDict) -> None:
            async with sem:
                try:
                    d = await client.get(f"{base}/{r['raw']['id']}")
                    if d.status_code == 200:
                        r["description"] = _strip_html(d.json().get("content", ""))[:6000]
                except Exception:
                    pass

        await asyncio.gather(*(_describe(r) for r in rows))
    return rows


async def fetch_lever_board(
    token: str,
    company_name: str = "",
    *,
    limit: int = DEFAULT_BOARD_LIMIT,
    stats: dict[str, int] | None = None,
) -> list[JobDict]:
    stats = stats if stats is not None else {}
    async with httpx.AsyncClient(timeout=45.0, headers=_HEADERS) as client:
        resp = await client.get(f"https://api.lever.co/v0/postings/{token}", params={"mode": "json"})
        resp.raise_for_status()
        payload = resp.json()
    if not isinstance(payload, list):
        return []
    stats["listed"] = stats.get("listed", 0) + len(payload)
    rows: list[JobDict] = []
    for row in payload:
        cats = row.get("categories") or {}
        loc = cats.get("location", "") if isinstance(cats, dict) else ""
        all_locs = ", ".join(cats.get("allLocations") or []) if isinstance(cats, dict) else ""
        loc_full = all_locs or loc
        if not _keep(row.get("text", ""), loc_full, stats):
            continue
        rows.append(
            {
                "title": (row.get("text") or "").strip(),
                "company": company_name or token,
                "location": loc_full,
                "url": row.get("hostedUrl", "") or row.get("applyUrl", ""),
                "description": (row.get("descriptionPlain") or _strip_html(row.get("description", "")))[:6000],
                "source": "lever",
                "ats": "lever",
                "raw": {"id": row.get("id"), "board": token, "workplace": row.get("workplaceType")},
            }
        )
    return _rank_and_cap(rows, limit)


async def fetch_ashby_board(
    token: str,
    company_name: str = "",
    *,
    limit: int = DEFAULT_BOARD_LIMIT,
    stats: dict[str, int] | None = None,
) -> list[JobDict]:
    stats = stats if stats is not None else {}
    async with httpx.AsyncClient(timeout=45.0, headers=_HEADERS) as client:
        resp = await client.get(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
        resp.raise_for_status()
        payload = resp.json()
    listing = payload.get("jobs") or []
    stats["listed"] = stats.get("listed", 0) + len(listing)
    rows: list[JobDict] = []
    for row in listing:
        loc = row.get("location", "") or ""
        secondary = ", ".join(
            str((s or {}).get("location", "")) for s in row.get("secondaryLocations") or [] if isinstance(s, dict)
        )
        loc_full = ", ".join(x for x in (loc, secondary) if x)
        if row.get("isRemote") and "remote" not in loc_full.lower():
            loc_full = f"{loc_full} (Remote)" if loc_full else "Remote"
        if not _keep(row.get("title", ""), loc_full, stats):
            continue
        rows.append(
            {
                "title": (row.get("title") or "").strip(),
                "company": company_name or row.get("companyName", "") or token,
                "location": loc_full,
                "url": row.get("jobUrl", "") or row.get("applyUrl", ""),
                "description": (row.get("descriptionPlain") or _strip_html(row.get("descriptionHtml", "")))[:6000],
                "source": "ashby",
                "ats": "ashby",
                "raw": {"id": row.get("id"), "board": token},
            }
        )
    return _rank_and_cap(rows, limit)


def _search_terms() -> list[str]:
    from jobpilot.config_loader import load_search

    search = load_search()
    terms = [str(t) for t in (search.board_queries or search.keywords)]
    return list(dict.fromkeys(terms))[:8]


async def _workday_post(client: httpx.AsyncClient, url: str, body: dict[str, Any]) -> dict[str, Any] | None:
    """POST with backoff: Workday rate-limits bursts (429) and sometimes answers with an empty body."""
    for attempt in range(4):
        try:
            resp = await client.post(url, json=body)
            if resp.status_code == 200 and resp.content:
                return resp.json()
            if resp.status_code not in (429, 500, 502, 503) and resp.content:
                return None
        except (httpx.HTTPError, ValueError):
            pass
        await asyncio.sleep(2.0 * (attempt + 1))
    return None


def _india_facet(facets: list[dict[str, Any]], param: str = "") -> dict[str, list[str]]:
    """Find the country facet value for India anywhere in Workday's (nested) facet tree."""
    for facet in facets:
        p = str(facet.get("facetParameter") or param)
        for v in facet.get("values") or []:
            if v.get("values"):
                found = _india_facet([v], p)
                if found:
                    return found
            if str(v.get("descriptor", "")).strip().lower() == "india" and "country" in p.lower() and v.get("id"):
                return {p: [v["id"]]}
    return {}


_WORKDAY_RE = re.compile(r"https?://([^/]+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)")


async def fetch_workday_board(
    site_url: str,
    company_name: str = "",
    *,
    limit: int = DEFAULT_BOARD_LIMIT,
    stats: dict[str, int] | None = None,
) -> list[JobDict]:
    """Workday career site (most MNCs): keyword searches filtered to India via the site's country facet."""
    stats = stats if stats is not None else {}
    m = _WORKDAY_RE.match(site_url.strip())
    if not m:
        raise ValueError(f"not a Workday site URL: {site_url}")
    host, site = m.groups()
    tenant = host.split(".")[0]
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    seen: set[str] = set()
    rows: list[JobDict] = []
    async with httpx.AsyncClient(timeout=45.0, headers={**_HEADERS, "Accept": "application/json"}) as client:
        first = await _workday_post(client, f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
        if first is None:
            raise RuntimeError("Workday site did not answer (rate-limited or wrong site URL)")
        facets = _india_facet(first.get("facets") or [])
        india_filtered = bool(facets)
        for term in _search_terms():
            data = await _workday_post(
                client,
                f"{api}/jobs",
                {"appliedFacets": facets, "limit": 20, "offset": 0, "searchText": term if india_filtered else f"{term} India"},
            )
            for post in (data or {}).get("jobPostings") or []:
                path = str(post.get("externalPath") or "")
                if not path or path in seen:
                    continue
                seen.add(path)
                stats["listed"] = stats.get("listed", 0) + 1
                loc = str(post.get("locationsText") or "")
                if india_filtered and re.match(r"^\d+ locations?$", loc, re.I):
                    loc = "India (multiple locations)"
                elif india_filtered and "india" not in loc.lower():
                    loc = f"{loc}, India" if loc else "India"
                title = str(post.get("title") or "").strip()
                if not _keep(title, loc, stats):
                    continue
                rows.append(
                    {
                        "title": title,
                        "company": company_name or tenant.title(),
                        "location": loc,
                        "url": f"https://{host}/{site}{path}",
                        "description": "",
                        "source": "workday",
                        "ats": "workday",
                        "raw": {"board": site_url, "path": path, "posted": post.get("postedOn")},
                    }
                )
        rows = _rank_and_cap(rows, limit)
        sem = asyncio.Semaphore(4)

        async def _describe(r: JobDict) -> None:
            async with sem:
                try:
                    d = await client.get(f"{api}{r['raw']['path']}")
                    if d.status_code == 200 and d.content:
                        r["description"] = _strip_html((d.json().get("jobPostingInfo") or {}).get("jobDescription", ""))[:6000]
                except Exception:
                    pass

        await asyncio.gather(*(_describe(r) for r in rows))
    return rows


async def fetch_smartrecruiters_board(
    company_id: str,
    company_name: str = "",
    *,
    limit: int = DEFAULT_BOARD_LIMIT,
    stats: dict[str, int] | None = None,
) -> list[JobDict]:
    """SmartRecruiters public postings API, India only."""
    stats = stats if stats is not None else {}
    rows: list[JobDict] = []
    seen: set[str] = set()
    async with httpx.AsyncClient(timeout=45.0, headers=_HEADERS) as client:
        for term in _search_terms():
            resp = await client.get(
                f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings",
                params={"country": "in", "limit": 50, "q": term},
            )
            if resp.status_code != 200:
                continue
            for post in resp.json().get("content") or []:
                pid = str(post.get("id") or "")
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                stats["listed"] = stats.get("listed", 0) + 1
                loc_d = post.get("location") or {}
                loc = ", ".join(x for x in (loc_d.get("city"), loc_d.get("region"), "India") if x)
                if loc_d.get("remote"):
                    loc += " (Remote)"
                title = str(post.get("name") or "").strip()
                if not _keep(title, loc, stats):
                    continue
                rows.append(
                    {
                        "title": title,
                        "company": company_name or (post.get("company") or {}).get("name") or company_id,
                        "location": loc,
                        "url": f"https://jobs.smartrecruiters.com/{company_id}/{pid}",
                        "description": "",
                        "source": "smartrecruiters",
                        "ats": "smartrecruiters",
                        "raw": {"id": pid, "board": company_id, "ref": post.get("ref")},
                    }
                )
        rows = _rank_and_cap(rows, limit)
        sem = asyncio.Semaphore(4)

        async def _describe(r: JobDict) -> None:
            async with sem:
                try:
                    d = await client.get(str(r["raw"]["ref"]))
                    if d.status_code == 200:
                        sections = (d.json().get("jobAd") or {}).get("sections") or {}
                        text = " ".join(str((s or {}).get("text", "")) for s in sections.values() if isinstance(s, dict))
                        r["description"] = _strip_html(text)[:6000]
                except Exception:
                    pass

        await asyncio.gather(*(_describe(r) for r in rows if r["raw"].get("ref")))
    return rows


_BOARD_FETCHERS = (
    ("greenhouse_board", fetch_greenhouse_board),
    ("lever_board", fetch_lever_board),
    ("ashby_board", fetch_ashby_board),
    ("workday_site", fetch_workday_board),
    ("smartrecruiters_id", fetch_smartrecruiters_board),
)


async def discover_ats_from_companies(
    companies: list[dict[str, Any]],
    *,
    on_board: Any = None,
) -> tuple[list[JobDict], dict[str, Any]]:
    """Pull relevant jobs for enabled companies from public ATS APIs (boards fetched concurrently)."""
    report: dict[str, Any] = {"boards": 0, "boards_failed": [], "filtered_out": {}, "per_board": {}}
    sem = asyncio.Semaphore(5)

    async def _one(company: dict[str, Any]) -> list[JobDict]:
        name = company.get("name", "")
        limit = int(company.get("limit", DEFAULT_BOARD_LIMIT))
        out: list[JobDict] = []
        for key, fn in _BOARD_FETCHERS:
            token = company.get(key)
            if not token:
                continue
            stats: dict[str, int] = {}
            async with sem:
                try:
                    rows = await fn(str(token), name, limit=limit, stats=stats)
                    out.extend(rows)
                    report["per_board"][name or token] = {"listed": stats.get("listed", 0), "kept": len(rows)}
                    for k, v in stats.items():
                        if k != "listed":
                            report["filtered_out"][k] = report["filtered_out"].get(k, 0) + v
                except Exception as exc:
                    logger.warning("ATS discovery failed for %s (%s): %s", name, key, exc)
                    report["boards_failed"].append(f"{name or token}: {exc}"[:200])
            report["boards"] += 1
            if on_board:
                on_board(name or str(token), len(out))
        return out

    enabled = [c for c in companies if c.get("enabled", True)]
    results = await asyncio.gather(*(_one(c) for c in enabled))
    discovered = [row for rows in results for row in rows if row.get("url")]
    return discovered, report


def fetch_greenhouse_jobs(token: str, company_name: str = "") -> list[JobDict]:
    return asyncio.run(fetch_greenhouse_board(token, company_name))


def fetch_lever_jobs(token: str, company_name: str = "") -> list[JobDict]:
    return asyncio.run(fetch_lever_board(token, company_name))


def fetch_ashby_jobs(token: str, company_name: str = "") -> list[JobDict]:
    return asyncio.run(fetch_ashby_board(token, company_name))
