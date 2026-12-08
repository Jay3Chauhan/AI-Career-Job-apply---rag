from __future__ import annotations

import html
import logging
import re
from typing import Any
from urllib.parse import quote_plus, urlparse

import httpx

from jobpilot.adapters.registry import get_adapter

logger = logging.getLogger(__name__)

JobDict = dict[str, Any]
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def build_linkedin_search_url(keyword: str, location: str = "", *, past_week: bool = True) -> str:
    q = f"https://www.linkedin.com/jobs/search/?keywords={quote_plus(keyword)}"
    if location:
        q += f"&location={quote_plus(location)}"
    if past_week:
        q += "&f_TPR=r604800"
    return q


def build_naukri_search_url(keyword: str, location: str = "") -> str:
    kw = quote_plus(keyword.lower().replace(" ", "-"))
    if location:
        return f"https://www.naukri.com/{kw}-jobs-in-{quote_plus(location.lower())}"
    return f"https://www.naukri.com/{kw}-jobs"


def _strip(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def _fetch_ats_metadata(url: str) -> JobDict:
    """Title/company/location/description from public ATS APIs (no browser)."""
    u = url.split("?")[0].rstrip("/")
    try:
        with httpx.Client(timeout=12, follow_redirects=True, headers={"User-Agent": _UA}) as client:
            m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([^/]+)/jobs/(\d+)", url)
            if m:
                token, jid = m.group(1), m.group(2)
                r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{jid}")
                if r.status_code == 200:
                    d = r.json()
                    return {
                        "title": d.get("title", ""),
                        "company": (d.get("company_name") or token).strip(),
                        "location": (d.get("location") or {}).get("name", ""),
                        "description": _strip(d.get("content", ""))[:6000],
                    }
            # Company careers page with a Greenhouse job id (?gh_jid=…): guess the board token
            # from the domain so we can apply via Greenhouse instead of the (often bot-blocked) site.
            m = re.search(r"[?&]gh_jid=(\d+)", url)
            if m and "greenhouse.io" not in url:
                jid = m.group(1)
                host = (urlparse(url).hostname or "").lower()
                generic = {"www", "careers", "jobs", "job", "com", "io", "co", "in", "ai", "org", "net", "app"}
                cands: list[str] = []
                for part in host.split("."):
                    if part and part not in generic:
                        cands += [part, part.replace("-", ""), f"{part}inc", f"{part}careers"]
                for token in dict.fromkeys(cands):
                    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{jid}")
                    if r.status_code == 200:
                        d = r.json()
                        return {
                            "title": d.get("title", ""),
                            "company": (d.get("company_name") or token).strip(),
                            "location": (d.get("location") or {}).get("name", ""),
                            "description": _strip(d.get("content", ""))[:6000],
                            "canonical_url": f"https://job-boards.greenhouse.io/{token}/jobs/{jid}",
                        }
            m = re.search(r"lever\.co/([^/]+)/([0-9a-f-]{36})", u)
            if m:
                r = client.get(f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}")
                if r.status_code == 200:
                    d = r.json()
                    return {
                        "title": d.get("text", ""),
                        "company": m.group(1),
                        "location": (d.get("categories") or {}).get("location", ""),
                        "description": (d.get("descriptionPlain") or "")[:6000],
                    }
            m = re.search(r"ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", u)
            if m:
                r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{m.group(1)}")
                if r.status_code == 200:
                    for d in r.json().get("jobs") or []:
                        if m.group(2) in (d.get("jobUrl") or "") or d.get("id") == m.group(2):
                            return {
                                "title": d.get("title", ""),
                                "company": m.group(1),
                                "location": d.get("location", ""),
                                "description": (d.get("descriptionPlain") or "")[:6000],
                            }
            # Any other site: read <title>/OpenGraph tags.
            r = client.get(url)
            if r.status_code < 400:
                page = r.text[:300_000]

                def meta(prop: str) -> str:
                    mm = re.search(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']+)', page, re.I)
                    return html.unescape(mm.group(1)).strip() if mm else ""

                title = meta("og:title")
                if not title:
                    mt = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
                    title = _strip(mt.group(1)) if mt else ""
                return {
                    "title": title[:200],
                    "company": meta("og:site_name")[:120],
                    "location": "",
                    "description": meta("og:description")[:2000],
                }
    except Exception as exc:
        logger.debug("metadata fetch failed for %s: %s", url, exc)
    return {}


def parse_job_from_url(url: str, *, fetch: bool = True) -> JobDict:
    """Best-effort job metadata for a manually added URL."""
    original = url.strip()
    meta = _fetch_ats_metadata(original) if fetch else {}
    url = meta.get("canonical_url") or original
    adapter = get_adapter(url)
    ats = adapter.detect_ats(url) or ""
    title = meta.get("title") or ""
    parsed_from_url = False
    if not title:
        slug = urlparse(url).path.rstrip("/").split("/")[-1]
        title = re.sub(r"[-_]+", " ", slug).strip().title() if not slug.isdigit() else ""
        parsed_from_url = True
    company = meta.get("company") or ""
    if not company:
        host = (urlparse(url).hostname or "").replace("www.", "")
        m = re.search(r"(?:greenhouse\.io|lever\.co|ashbyhq\.com)/([^/?#]+)", url)
        company = (m.group(1) if m else host.split(".")[0]).replace("-", " ").title()
    company = re.sub(r"\s+(careers|jobs|hiring)\s*$", "", company, flags=re.I).strip() or company
    if company and title:
        # "Backend Engineer | Okta" / "Backend Engineer - Okta Careers" → "Backend Engineer"
        title = re.sub(
            rf"\s*[|\-–—@]\s*(at\s+)?{re.escape(company)}(\s+(careers|jobs))?\s*$", "", title, flags=re.I
        ).strip() or title
    return {
        "title": title[:200],
        "company": company[:120],
        "location": meta.get("location", ""),
        "url": url,
        "description": meta.get("description", ""),
        "source": ats or "manual",
        "ats": ats if ats != "generic" else "",
        "raw": {
            "parsed_from_url": parsed_from_url,
            "manual": True,
            **({"career_url": original} if url != original else {}),
        },
    }


_LINKEDIN_CARDS_JS = r"""
() => {
  const out = [];
  const cards = document.querySelectorAll('li div.base-card, li.jobs-search-results__list-item, div.job-card-container, li.scaffold-layout__list-item');
  for (const c of cards) {
    const a = c.querySelector('a.base-card__full-link, a.job-card-container__link, a.job-card-list__title, a[href*="/jobs/view/"]');
    if (!a) continue;
    const t = (sel) => { const n = c.querySelector(sel); return n ? n.innerText.replace(/\s+/g, ' ').trim() : ''; };
    out.push({
      url: a.href.split('?')[0],
      title: t('.base-search-card__title, .job-card-list__title, .job-card-container__link strong, a strong') || a.innerText.trim(),
      company: t('.base-search-card__subtitle, .job-card-container__primary-description, .artdeco-entity-lockup__subtitle'),
      location: t('.job-search-card__location, .job-card-container__metadata-item, .artdeco-entity-lockup__caption'),
      easy: /easy apply/i.test(c.innerText),
    });
  }
  return out;
}
"""


async def browser_search_linkedin(keywords: list[str], location: str = "India", per_keyword: int = 25) -> list[JobDict]:
    """Search LinkedIn in the persistent browser profile (log in once with `jobpilot browser`)."""
    from jobpilot.activity import log
    from jobpilot.browser.session import BrowserSession

    rows: list[JobDict] = []
    seen: set[str] = set()
    session = BrowserSession(headless=True)
    try:
        await session.start()
        page = await session.fresh_page()
        for kw in keywords:
            await page.goto(build_linkedin_search_url(kw, location), wait_until="domcontentloaded", timeout=60_000)
            await page.wait_for_timeout(3000)
            if "authwall" in page.url or "login" in page.url:
                log("LinkedIn search needs a login: run `jobpilot browser https://www.linkedin.com/login` once", "warn")
                break
            for _ in range(3):
                await page.mouse.wheel(0, 4000)
                await page.wait_for_timeout(800)
            cards = await page.evaluate(_LINKEDIN_CARDS_JS)
            added = 0
            for c in cards or []:
                url = str(c.get("url") or "")
                if "/jobs/view/" not in url or url in seen:
                    continue
                seen.add(url)
                rows.append(
                    {
                        "title": c.get("title", "")[:200],
                        "company": c.get("company", "")[:120],
                        "location": c.get("location", "")[:120],
                        "url": url,
                        "description": "",
                        "source": "linkedin",
                        "ats": "linkedin",
                        "raw": {"easy_apply": bool(c.get("easy"))},
                    }
                )
                added += 1
                if added >= per_keyword:
                    break
            log(f"LinkedIn '{kw}': {added} jobs")
    except Exception as exc:
        log(f"LinkedIn search failed: {exc}", "warn")
    finally:
        await session.stop()
    return rows
