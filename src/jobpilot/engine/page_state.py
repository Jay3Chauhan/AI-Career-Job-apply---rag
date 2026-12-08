from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import Enum

from patchright.async_api import Page

from jobpilot.browser.dom_extract import extract_page_text
from jobpilot.llm.router import LLMRouter

logger = logging.getLogger(__name__)


class PageState(str, Enum):
    login = "login"
    signup = "signup"
    email_verify = "email_verify"
    form_step = "form_step"
    review = "review"
    job_page = "job_page"  # description page; an Apply button must be clicked first
    success = "success"
    captcha = "captcha"
    job_closed = "job_closed"
    already_applied = "already_applied"
    limit_reached = "limit_reached"  # site refuses more applications from this candidate for now
    error = "error"
    unknown = "unknown"


@dataclass
class PageInfo:
    state: PageState
    url: str
    visible_fields: int = 0
    password_fields: int = 0
    resume_inputs: int = 0
    captcha_widget: bool = False  # interactive captcha present (blocks a live submit)
    has_apply_cta: bool = False
    reason: str = ""
    banner: str = ""


_SUCCESS_PHRASES = (
    "thank you for applying",
    "thanks for applying",
    "thank you for your application",
    "thanks for your application",
    "application submitted",
    "application has been submitted",
    "application was submitted",
    "application received",
    "application has been received",
    "successfully submitted",
    "successfully applied",
    "you have successfully applied",
    "we have received your application",
    "we've received your application",
    "your application is on its way",
)
_LIMIT_PHRASES = (
    "maximum number of applications",
    "couldn't submit your application",
    "could not submit your application",
    "unable to submit your application",
    "too many applications",
    "application limit",
)
_ALREADY_PHRASES = (
    "you have already applied",
    "you've already applied",
    "already applied to this",
    "already submitted an application",
    "previously applied",
    "duplicate application",
)
_CLOSED_PHRASES = (
    "position has been filled",
    "no longer accepting applications",
    "not accepting applications",
    "job is closed",
    "job has been closed",
    "this position has been closed",
    "posting has expired",
    "job has expired",
    "this job is no longer",
    "job you are looking for is no longer",
    "this job posting is no longer",
    "position is no longer available",
    "job is no longer available",
    "job no longer exists",
    "couldn't find anything here",
    "the page you are looking for doesn't exist",
    "job not found",
)
_VERIFY_PHRASES = (
    "verify your email",
    "check your inbox",
    "enter the code",
    "enter verification code",
    "one-time password",
    "we sent a code",
    "we've sent a code",
)
_BOT_WALL_PHRASES = (
    "verify you are human",
    "verifying you are human",
    "checking your browser",
    "are you a robot",
    "press & hold",
    "unusual traffic",
)
_ERROR_PHRASES = ("access denied", "403 forbidden", "502 bad gateway", "500 internal server error")

APPLY_CTA_RE = re.compile(
    r"^(apply|apply now|apply here|apply online|apply for (this|the) (job|position|role)|"
    r"apply to (this )?(job|position|role)|easy apply|i'?m interested|start (your )?application|"
    r"apply on company (site|website)|continue to apply(lication)?)\W*$",
    re.I,
)

_PAGE_PROBE_JS = r"""
(applyRe) => {
  const vis = (el) => {
    if (!el) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2;
  };
  const re = new RegExp(applyRe, 'i');
  let fields = 0, passwords = 0, files = 0;
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const t = (el.getAttribute('type') || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'search', 'reset'].includes(t)) continue;
    if (el.closest('header, nav, footer, [role="search"], #onetrust-consent-sdk')) continue;
    if (el.getAttribute('aria-hidden') === 'true' && t !== 'radio' && t !== 'checkbox') continue;
    if (t === 'file') {
      // "Select your resume" steps hide the input behind an Upload / From Device button.
      if (/resume|cv|curriculum/i.test((el.name || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('accept') || ''))) files++;
      continue;
    }
    if (!vis(el)) continue;
    if (t === 'password') { passwords++; continue; }
    fields++;
  }
  let captcha = false;
  for (const f of document.querySelectorAll('iframe')) {
    const src = f.src || '';
    if (!vis(f)) continue;
    if (/size=invisible/.test(src)) continue;
    if (/recaptcha\/(api2|enterprise)\/(anchor|bframe)|hcaptcha\.com|challenges\.cloudflare\.com/i.test(src)) {
      const r = f.getBoundingClientRect();
      if (r.width > 60 && r.height > 40) captcha = true;
    }
  }
  if (document.querySelector('.g-recaptcha:not([data-size="invisible"]) iframe, .h-captcha iframe, .cf-turnstile iframe')) {
    const el = document.querySelector('.g-recaptcha iframe, .h-captcha iframe, .cf-turnstile iframe');
    if (vis(el)) captcha = true;
  }
  let cta = false;
  for (const el of document.querySelectorAll('button, a, [role="button"], input[type="submit"]')) {
    const t = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
    if (t && t.length < 50 && re.test(t) && vis(el)) { cta = true; break; }
  }
  // Status banners and headings: success / "couldn't submit" messages, read even when the form is still in the DOM.
  const banners = [];
  for (const el of document.querySelectorAll('[role="alert"], [role="status"], [class*="success" i], [class*="confirm" i], [class*="thank" i], [class*="error" i], [class*="warning" i], h1, h2, h3')) {
    if (!vis(el)) continue;
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (t && t.length < 400) banners.push(t);
    if (banners.length > 40) break;
  }
  return { fields, passwords, files, captcha, cta, banner: banners.join(' | ') };
}
"""


def _has(text: str, phrases: tuple[str, ...]) -> bool:
    return any(p in text for p in phrases)


async def _probe(page: Page) -> dict[str, object]:
    totals: dict[str, object] = {"fields": 0, "passwords": 0, "files": 0, "captcha": False, "cta": False, "banner": ""}
    for frame in [page.main_frame, *[f for f in page.frames if f.parent_frame == page.main_frame]]:
        url = (frame.url or "").lower()
        if frame != page.main_frame and (not url or "recaptcha" in url or "hcaptcha" in url):
            continue
        try:
            res = await frame.evaluate(_PAGE_PROBE_JS, APPLY_CTA_RE.pattern)
        except Exception:
            continue
        totals["fields"] = int(totals["fields"]) + int(res.get("fields", 0))
        totals["passwords"] = int(totals["passwords"]) + int(res.get("passwords", 0))
        totals["files"] = int(totals["files"]) + int(res.get("files", 0))
        totals["captcha"] = bool(totals["captcha"]) or bool(res.get("captcha"))
        totals["cta"] = bool(totals["cta"]) or bool(res.get("cta"))
        totals["banner"] = f"{totals['banner']} | {res.get('banner') or ''}".strip(" |")
    return totals


async def inspect_page(page: Page) -> PageInfo:
    """Heuristic page classification (no LLM): fast and deterministic."""
    url = page.url or ""
    u = url.lower()
    text = (await extract_page_text(page, body_limit=6000)).lower()
    probe = await _probe(page)
    fields = int(probe["fields"])
    passwords = int(probe["passwords"])
    info = PageInfo(
        state=PageState.unknown,
        url=url,
        visible_fields=fields,
        password_fields=passwords,
        resume_inputs=int(probe.get("files") or 0),
        captcha_widget=bool(probe["captcha"]),
        has_apply_cta=bool(probe["cta"]),
    )

    def done(state: PageState, reason: str) -> PageInfo:
        info.state = state
        info.reason = reason
        return info

    banner = str(probe.get("banner") or "").lower()
    info.banner = banner[:500]
    if _has(banner, _LIMIT_PHRASES) or (fields <= 2 and _has(text, _LIMIT_PHRASES)):
        return done(PageState.limit_reached, "site refused: application limit")
    if _has(banner, _SUCCESS_PHRASES):
        return done(PageState.success, "confirmation banner")
    if fields <= 2 and (_has(text, _SUCCESS_PHRASES) or re.search(r"/(thanks|thank-you|confirmation|submitted)\b", u)):
        return done(PageState.success, "confirmation text")
    if _has(text, _ALREADY_PHRASES):
        return done(PageState.already_applied, "already-applied text")
    if ("error=true" in u and "greenhouse" in u) or (fields == 0 and _has(text, _CLOSED_PHRASES)):
        return done(PageState.job_closed, "closed/expired text")
    if fields == 0 and (_has(text, _BOT_WALL_PHRASES) or "just a moment" in text[:200]):
        return done(PageState.captcha, "bot-check wall")
    if passwords:
        # A long form that also sets a password (Avature/Taleo "personal information") is a form step.
        if passwords >= 2 and fields <= 6:
            return done(PageState.signup, "account creation form")
        if fields <= 4:
            return done(PageState.login, "password field")
    if re.search(r"/(login|signin|sign-in|auth/|oauth|accounts/login)", u) and fields <= 4:
        return done(PageState.login, "login URL")
    if fields <= 3 and _has(text, _VERIFY_PHRASES):
        return done(PageState.email_verify, "verification code prompt")
    if fields >= 1:
        if any(p in text for p in ("review your application", "review and submit")) and fields <= 2:
            return done(PageState.review, "review page")
        return done(PageState.form_step, f"{fields} visible fields")
    if _has(text, _ERROR_PHRASES) or "page not found" in text or "404" in text[:300]:
        return done(PageState.error if "404" not in text[:300] else PageState.job_closed, "error page")
    if info.has_apply_cta:
        return done(PageState.job_page, "apply button, no form yet")
    if int(probe.get("files") or 0):
        return done(PageState.form_step, "resume upload step")
    return done(PageState.unknown, "no fields or apply button")


async def classify_page(page: Page, llm: LLMRouter | None = None) -> PageState:
    """Backward-compatible wrapper returning only the state."""
    return (await inspect_page(page)).state
