from __future__ import annotations

import html
import json
import logging
import re
from typing import Any
from urllib.parse import quote_plus, urlparse

import httpx

from jobpilot.adapters.registry import get_adapter
from jobpilot.geo import is_india, is_remote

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


def _jsonld_job(page: str) -> JobDict:
    """Title/company/location/description from a schema.org JobPosting block."""
    for m in re.finditer(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", page, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        stack: list[Any] = [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
                continue
            if not isinstance(d, dict):
                continue
            stack.extend(d.get("@graph") or [])
            kind = d.get("@type")
            if kind != "JobPosting" and not (isinstance(kind, list) and "JobPosting" in kind):
                continue
            org = d.get("hiringOrganization")
            company = org.get("name", "") if isinstance(org, dict) else str(org or "")
            places = d.get("jobLocation") or []
            places = places if isinstance(places, list) else [places]
            locs: list[str] = []
            for p in places:
                addr = (p or {}).get("address") if isinstance(p, dict) else None
                if isinstance(addr, dict):
                    country = addr.get("addressCountry")
                    country = country.get("name", "") if isinstance(country, dict) else str(country or "")
                    parts = [str(addr.get("addressLocality") or ""), str(addr.get("addressRegion") or ""), country]
                    locs.append(", ".join(dict.fromkeys(x for x in parts if x)))
            if str(d.get("jobLocationType") or "").upper() == "TELECOMMUTE":
                locs.append("Remote")
            return {
                "title": html.unescape(str(d.get("title") or ""))[:200],
                "company": html.unescape(company)[:120],
                "location": " / ".join(dict.fromkeys(x for x in locs if x))[:200],
                "description": _strip(str(d.get("description") or ""))[:6000],
            }
    return {}


# ATS hosts where the first hostname label is the employer (deloitte.wd1.myworkdayjobs.com).
_TENANT_HOSTS = ("myworkdayjobs.com", "icims.com", "taleo.net", "avature.net", "eightfold.ai", "darwinbox.in",
                 "keka.com", "zohorecruit.com", "zohorecruit.in", "freshteam.com", "recruitee.com", "breezy.hr",
                 "successfactors.com", "successfactors.eu", "oraclecloud.com", "phenompeople.com")
# ATS hosts where the first path segment is the employer (jobs.smartrecruiters.com/Visa/...).
_PATH_HOSTS = ("smartrecruiters.com", "workable.com", "jobvite.com", "greenhouse.io", "lever.co", "ashbyhq.com")
_COMPANY_CASE = {"ibm": "IBM", "ey": "EY", "kpmg": "KPMG", "pwc": "PwC", "tcs": "TCS", "hcl": "HCL", "ltimindtree": "LTIMindtree",
                 "jpmorgan": "JPMorgan", "jpmorganchase": "JPMorgan Chase", "sap": "SAP", "nvidia": "NVIDIA", "amd": "AMD"}
_GENERIC_LABELS = {"www", "careers", "career", "jobs", "job", "apply", "join", "work", "hiring", "talent", "recruit"}


def company_from_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    labels = [x for x in host.split(".") if x]
    name = ""
    if any(host.endswith(h) for h in _PATH_HOSTS):
        seg = [s for s in parsed.path.split("/") if s]
        name = seg[0] if seg else ""
        if name == "embed":
            name = (re.search(r"for=([^&]+)", parsed.query or "") or [None, ""])[1]
    elif any(host.endswith(h) for h in _TENANT_HOSTS) and labels:
        name = re.sub(r"^(careers?|jobs?)-|-(careers?|jobs?)$", "", labels[0])
    elif len(labels) >= 2:
        # registrable label: usijobs.deloitte.com -> deloitte, careers.tcs.co.in -> tcs
        core = labels[:-1]
        if len(core) >= 2 and core[-1] in {"co", "com", "ac", "org", "net", "gov"}:
            core = core[:-1]
        name = core[-1] if core else labels[0]
    name = re.sub(r"(careers?|jobs?)$", "", name) or name
    if name in _GENERIC_LABELS:
        return ""
    return _COMPANY_CASE.get(name.lower(), name.replace("-", " ").title())


_REQ_CODE_RE = re.compile(r"\b[A-Z]{2,}\d*-[A-Z0-9]{2,}-|\bL\d{2}\b|\bREQ\d+|\bJR\d{4,}", re.I)
_TITLE_PREFIX_RE = re.compile(
    r"^(check out this job at|job (opening|opportunity) at|apply (now )?(for|to)|careers? at|jobs? at)\s+[^,:|–—-]{2,60}[,:|–—-]\s*",
    re.I,
)


def clean_title(title: str, company: str, location: str = "") -> str:
    """'Check out this job at Deloitte, SWE - Hyderabad' -> 'SWE' ; 'Backend Engineer | Okta Careers' -> 'Backend Engineer'."""
    t = _TITLE_PREFIX_RE.sub("", (title or "").strip())
    if company:
        t = re.sub(rf"\s*[|\-–—@,]\s*(at\s+)?{re.escape(company)}(\s+(careers|jobs))?\s*$", "", t, flags=re.I).strip() or t
        t = re.sub(rf"^{re.escape(company)}\s*[|\-–—:]\s*", "", t, flags=re.I).strip() or t
    for place in [p.strip() for p in re.split(r"[,/]", location or "") if len(p.strip()) > 2][:2]:
        t = re.sub(rf"\s*[-–—|,(]\s*{re.escape(place)}\)?\s*$", "", t, flags=re.I).strip() or t
    return re.sub(r"\s+", " ", t).strip()[:200]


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
            m = re.search(r"https?://([^/]+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)/job/(.+)$", u)
            if m:
                host, site, path = m.groups()
                r = client.get(
                    f"https://{host}/wday/cxs/{host.split('.')[0]}/{site}/job/{path}", headers={"Accept": "application/json"}
                )
                if r.status_code == 200:
                    d = r.json()
                    info = d.get("jobPostingInfo") or {}
                    return {
                        "title": info.get("title", ""),
                        "company": (d.get("hiringOrganization") or {}).get("name") or "",
                        "location": info.get("location", ""),
                        "description": _strip(info.get("jobDescription", ""))[:6000],
                    }
            # Any other site: schema.org JobPosting (most corporate career sites), then OpenGraph.
            r = client.get(url)
            if r.status_code < 400:
                page = r.text[:600_000]

                def meta(prop: str) -> str:
                    mm = re.search(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']+)', page, re.I)
                    return html.unescape(mm.group(1)).strip() if mm else ""

                posting = _jsonld_job(page)
                if posting:
                    og = meta("og:title")
                    # Some sites put the internal requisition name in JSON-LD ("USI-EH27-DTTL ... L35 Engineer").
                    if og and (_REQ_CODE_RE.search(posting["title"]) or len(posting["title"]) > 80):
                        posting["title"] = og
                    return posting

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
        m = re.search(r"check out this job at\s+([^,:|]{2,60})[,:|]", title, re.I)
        company = m.group(1).strip() if m else company_from_url(url)
    company = re.split(r"\s+[|–—]\s+", company)[0]
    company = re.sub(r"\s+(careers|jobs|hiring)\s*$", "", company, flags=re.I).strip() or company
    title = clean_title(title, company, meta.get("location", ""))
    location = meta.get("location", "")
    if not location:
        # "Software Engineer - Hyderabad" → location from the title's last segment
        head, sep, tail = title.rpartition(" - ")
        if sep and len(tail.split()) <= 3 and (is_india(tail) or is_remote(tail)):
            title, location = head.strip(), tail.strip()
    return {
        "title": title[:200],
        "company": company[:120],
        "location": location,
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
