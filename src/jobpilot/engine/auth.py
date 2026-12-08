"""Get past career-portal login walls (Avature, Taleo, SuccessFactors, Workday, iCIMS...).

Known account (created earlier by JobPilot) -> log in with COMMON_PASSWORD.
Unknown -> take the site's "Create profile" / "apply as guest" path; the password is set later
on the application's personal-information page.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

from patchright.async_api import Page

from jobpilot.accounts.manager import AccountManager
from jobpilot.browser.dom_extract import list_clickables

logger = logging.getLogger(__name__)

GUEST_CTA_RE = re.compile(
    r"^(create (a |your |new )?(candidate )?(profile|account)!?|register( now| here)?|sign ?up( now)?|"
    r"new (user|candidate)\??|first[- ]time (applicant|user)\??|i'?m new( here)?|"
    r"apply (as (a )?guest|without (an )?account|without registering)|continue as (a )?guest|guest apply)\W*$",
    re.I,
)
_LOGIN_ERROR_RE = re.compile(
    r"(invalid|incorrect|wrong|not recogni[sz]ed|does not match|unable to log ?in|login failed)", re.I
)
_KNOWN = ("created", "login_ok")
_SIGNIN_SELECTORS = ('[data-automation-id="signInSubmitButton"]', 'button[type="submit"]')
_SIGNIN_TEXT_RE = re.compile(r"^(sign ?in|log ?in|continue|submit|next)$", re.I)
_CREATE_SELECTORS = ('[data-automation-id="createAccountSubmitButton"]',)
_CREATE_TEXT_RE = re.compile(r"^(create (my )?(account|profile)|register|sign ?up|create|submit|continue|next)$", re.I)


async def _click_button(page: Page, selectors: tuple[str, ...], text_re: re.Pattern[str]) -> bool:
    for sel in selectors:
        el = await _visible(page, sel)
        if el is not None:
            try:
                await el.click(timeout=5000, force=True)
                return True
            except Exception:
                continue
    buttons = page.locator('button, input[type="submit"], [role="button"]')
    for i in range(min(await buttons.count(), 60)):
        el = buttons.nth(i)
        try:
            if not await el.is_visible():
                continue
            text = ((await el.inner_text()) or (await el.get_attribute("value")) or "").strip()
            if text_re.match(text):
                await el.click(timeout=5000, force=True)
                return True
        except Exception:
            continue
    return False


def site_key(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _email(profile_email: str) -> str:
    return (profile_email or "").strip().lower()


def account_password(url: str, email: str) -> str:
    mgr = AccountManager()
    return mgr.password_for_account(mgr.get_or_create(site_key(url), _email(email)))


def mark_account(url: str, email: str, status: str, notes: str | None = None) -> None:
    mgr = AccountManager()
    mgr.get_or_create(site_key(url), _email(email))
    mgr.mark_status(site_key(url), _email(email), status, notes=notes)


def known_account(url: str, email: str) -> bool:
    from sqlmodel import select

    from jobpilot.db.models import Account
    from jobpilot.db.session import get_session

    with get_session() as db:
        acct = db.exec(
            select(Account).where(Account.site == site_key(url), Account.email == _email(email))
        ).first()
        return bool(acct and acct.status in _KNOWN)


async def _visible(page: Page, selector: str):  # type: ignore[no-untyped-def]
    loc = page.locator(selector)
    for i in range(await loc.count()):
        el = loc.nth(i)
        try:
            if await el.is_visible():
                return el
        except Exception:
            continue
    return None


async def log_in(page: Page, url: str, email: str) -> bool:
    """Fill a visible email + password login form and submit it."""
    pw_box = await _visible(page, 'input[type="password"]')
    user_box = await _visible(
        page,
        'input[type="email"], input[autocomplete="username"], input[name*="user" i], input[name*="email" i], '
        'input[id*="user" i], input[id*="email" i], input[name*="login" i]',
    )
    if pw_box is None or user_box is None:
        return False
    await user_box.fill(email)
    await pw_box.fill(account_password(url, email))
    before = page.url
    await pw_box.press("Enter")
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=20_000)
    except Exception:
        pass
    await page.wait_for_timeout(3000)
    still = await _visible(page, 'input[type="password"]')
    if still is not None and page.url == before:
        # Enter did nothing (Workday & co. need their own button).
        if await _click_button(page, _SIGNIN_SELECTORS, _SIGNIN_TEXT_RE):
            await page.wait_for_timeout(4000)
            still = await _visible(page, 'input[type="password"]')
    body = (await page.inner_text("body"))[:4000] if still is not None else ""
    if still is not None and (page.url == before or _LOGIN_ERROR_RE.search(body)):
        return False
    mark_account(url, email, "login_ok")
    return True


async def click_guest_path(page: Page) -> str:
    """Click "Create profile" / "Apply as guest". Returns the clicked text or ''."""
    for frame in [page.main_frame, *[f for f in page.frames if f.parent_frame == page.main_frame]]:
        items = await list_clickables(frame, include_links=True)
        for item in items:
            if item.get("disabled") or not GUEST_CTA_RE.match(item.get("text") or ""):
                continue
            from jobpilot.browser.widgets import _click_nth

            href = str(item.get("href") or "")
            try:
                if item.get("tag") == "a" and href.startswith("http"):
                    await page.goto(href, wait_until="domcontentloaded", timeout=60_000)
                else:
                    await _click_nth(frame, int(item["index"]), include_links=True)
                return str(item.get("text"))
            except Exception as exc:
                logger.debug("guest CTA click failed: %s", exc)
    return ""


async def _password_boxes(page: Page) -> list:  # type: ignore[type-arg]
    loc = page.locator('input[type="password"]')
    return [loc.nth(i) for i in range(await loc.count()) if await loc.nth(i).is_visible()]


async def create_account(page: Page, url: str, email: str) -> bool:
    """Fill a short "create account" form (email + password + confirm + terms) and submit it."""
    boxes = await _password_boxes(page)
    if len(boxes) < 2:
        return False
    emails = page.locator(
        'input[type="email"], input[name*="email" i], input[id*="email" i], input[data-automation-id="email"]'
    )
    for i in range(await emails.count()):
        el = emails.nth(i)
        if await el.is_visible() and not await el.input_value():
            await el.fill(email)
    password = account_password(url, email)
    for box in boxes:
        await box.fill(password)
    checks = page.locator('input[type="checkbox"]')
    for i in range(await checks.count()):
        el = checks.nth(i)
        try:
            label = (await el.evaluate("e => (e.labels && e.labels[0] ? e.labels[0].innerText : e.getAttribute('aria-label')) || ''")).lower()
            if re.search(r"agree|accept|terms|privacy|consent|acknowledg", label) and not await el.is_checked():
                await el.check(force=True, timeout=3000)
        except Exception:
            continue
    if not await _click_button(page, _CREATE_SELECTORS, _CREATE_TEXT_RE):
        return False
    await page.wait_for_timeout(5000)
    if len(await _password_boxes(page)) >= 2:
        return False  # still on the form: validation error / email already registered
    mark_account(url, email, "created", notes="created by JobPilot")
    return True


async def pass_auth_wall(page: Page, email: str, *, allow_create: bool = True) -> str:
    """Try to get past a login/signup wall. Returns a log message, or '' when a human is needed."""
    url = page.url
    if len(await _password_boxes(page)) >= 2:
        if not allow_create:
            return ""
        if await create_account(page, url, email):
            return f"Created an account on {site_key(url)} (your email + COMMON_PASSWORD)"
        return ""
    if known_account(url, email):
        if await log_in(page, url, email):
            return f"Logged in to {site_key(url)}"
        mgr = AccountManager()
        if mgr.try_next_variant(site_key(url), _email(email)) and await log_in(page, url, email):
            return f"Logged in to {site_key(url)} (password variant)"
        return ""
    clicked = await click_guest_path(page)
    if clicked:
        return f'No saved account for {site_key(url)}: clicked "{clicked}"'
    if await log_in(page, url, email):
        return f"Logged in to {site_key(url)} with the common password"
    return ""
