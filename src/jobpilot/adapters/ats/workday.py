"""Workday (*.myworkdayjobs.com): Apply Manually, per-tenant candidate accounts, email verification.

Form pages themselves go through the shared FormEngine; Workday's button dropdowns and
search-and-pick prompts are handled by browser/widgets.py.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from jobpilot.adapters.base import PatternSiteAdapter, StepNote

if TYPE_CHECKING:
    from patchright.async_api import Locator, Page

    from jobpilot.adapters.base import ApplyContext, ApplyResult

logger = logging.getLogger(__name__)

_A = '[data-automation-id="{}"]'.format
_READY = ", ".join(_A(x) for x in ("applyFlowPage", "jobPostingPage", "signInContent", "adventureButton", "errorPage"))
_VERIFY_RE = re.compile(r"verif|activate|confirm your (email|account)", re.I)
_EXISTS_RE = re.compile(r"already (exists|in use|registered)|account with this email", re.I)
_BAD_PW_RE = re.compile(r"(wrong|invalid|incorrect).{0,30}(password|credentials|email)|does not match", re.I)
_LOCKED_RE = re.compile(r"locked|too many", re.I)


async def _visible(page: Page, selector: str) -> Locator | None:
    loc = page.locator(selector)
    try:
        for i in range(await loc.count()):
            if await loc.nth(i).is_visible():
                return loc.nth(i)
    except Exception:
        return None
    return None


async def _click(page: Page, selector: str, wait_ms: int = 1500) -> bool:
    el = await _visible(page, selector)
    if el is None:
        return False
    try:
        # Workday lays a transparent "click_filter" div over its buttons; a forced click lands on it.
        await el.click(timeout=6000, force=True)
    except Exception as exc:
        logger.debug("workday click %s failed: %s", selector, exc)
        return False
    await page.wait_for_timeout(wait_ms)
    return True


async def _alert_text(page: Page) -> str:
    sel = f'{_A("errorMessage")}, {_A("inputAlert")}, [role="alert"], {_A("formErrorBanner")}'
    try:
        texts = await page.locator(sel).all_inner_texts()
    except Exception:
        return ""
    return " ".join(t.strip() for t in texts if t.strip())[:300]


async def _flow_content(page: Page, timeout_ms: int = 12_000) -> None:
    """The flow frame and progress bar render seconds before the step's own inputs (grey skeleton meanwhile)."""
    flow = _A("applyFlowPage")
    try:
        await page.wait_for_selector(_A("applyFlowLoadingPage"), state="detached", timeout=timeout_ms)
    except Exception:
        pass
    content = ", ".join(
        [f"{flow} {x}" for x in ('input:not([type="hidden"])', "textarea", 'button[aria-haspopup="listbox"]')]
        + [_A("signInContent"), _A("reviewJobApplicationPage"), _A("pageFooterNextButton")]
    )
    try:
        await page.wait_for_selector(content, state="visible", timeout=timeout_ms)
        await page.wait_for_timeout(800)
    except Exception:
        pass


_STEP_KEY_JS = """() => {
  const active = document.querySelector('[data-automation-id="progressBarActiveStep"]');
  const pages = [...document.querySelectorAll('[data-automation-id^="applyFlow"]')]
    .map(e => e.getAttribute('data-automation-id')).filter(x => x !== 'applyFlowPage' && x !== 'applyFlowLoadingPage');
  return (active ? active.innerText.replace(/\\s+/g, ' ').trim() : '') + '|' + pages.join(',');
}"""


async def _step_key(page: Page) -> str:
    try:
        return str(await page.evaluate(_STEP_KEY_JS))
    except Exception:
        return ""


async def _left_auth(page: Page, timeout_ms: int = 15_000) -> bool:
    for _ in range(timeout_ms // 500):
        await page.wait_for_timeout(500)
        if await _visible(page, _A("signInContent")) is None:
            return True
    return False


class WorkdayAdapter(PatternSiteAdapter):
    name = "workday"
    ats_name = "workday"
    url_patterns = ("myworkdayjobs.com", "myworkdaysite.com")
    priority = 13

    def __init__(self) -> None:
        self._auth_tries = 0
        self._verified = False
        self._in_flow = False
        self._last_step = ""

    async def apply(self, page: Page, ctx: ApplyContext) -> ApplyResult:
        self._auth_tries = 0
        self._verified = False
        self._in_flow = False
        self._last_step = ""
        return await super().apply(page, ctx)

    async def prepare(self, page: Page) -> None:
        # Workday renders client-side; nothing is clickable right after DOMContentLoaded.
        try:
            await page.wait_for_selector(_READY, timeout=25_000)
        except Exception:
            pass
        await self._start_application(page)

    async def _start_application(self, page: Page) -> str:
        """Job page → Apply → "Apply Manually" (avoids resume-parse and LinkedIn autofill)."""
        try:
            targets = ", ".join(_A(x) for x in ("adventureButton", "applyManually", "applyFlowPage", "signInContent", "errorPage"))
            await page.wait_for_selector(targets, state="visible", timeout=15_000)
        except Exception:
            return ""
        if await _visible(page, _A("applyFlowPage")) is not None:
            return ""
        if await _click(page, _A("applyManually"), 3000):
            return "Workday: Apply Manually"
        after = ", ".join(_A(x) for x in ("applyManually", "applyFlowPage", "signInContent"))
        # The Apply button often ignores clicks (no menu, no navigation); its /apply link has a stable
        # /applyManually route that opens the flow directly.
        button = await _visible(page, _A("adventureButton"))
        href = (await button.get_attribute("href") or "") if button is not None else ""
        if re.search(r"/apply/?$", href.split("?")[0]):
            try:
                await page.goto(href.split("?")[0].rstrip("/") + "/applyManually", wait_until="domcontentloaded", timeout=90_000)
                await page.wait_for_selector(f'{_A("applyFlowPage")}, {_A("signInContent")}', state="visible", timeout=25_000)
                return "Workday: opened Apply Manually"
            except Exception as exc:
                logger.debug("workday applyManually link failed: %s", exc)
        for _ in range(3):
            if not await _click(page, _A("adventureButton"), 500):
                return ""
            try:
                await page.wait_for_selector(after, state="visible", timeout=6000)
            except Exception:
                continue
            if await _click(page, _A("applyManually"), 3000):
                return "Workday: Apply → Apply Manually"
            return "Workday: clicked Apply"
        return ""

    async def before_step(self, page: Page, ctx: ApplyContext) -> StepNote | None:
        if not self.detect(page.url):
            return None
        try:
            await page.wait_for_selector(_READY, timeout=12_000)
        except Exception:
            return None
        in_flow_now = await _visible(page, _A("applyFlowPage")) is not None
        if in_flow_now:
            self._in_flow = True
            await self._next_step_ready(page)
        elif not self._in_flow:
            # Never re-click Apply once inside the flow: after Submit the job page comes back.
            started = await self._start_application(page)
            if started:
                return StepNote(started)
        if await _visible(page, _A("signInContent")) is None:
            if in_flow_now and await _visible(page, _A("pageFooterNextButton")) is not None:
                return StepNote(form_step=True)
            return None
        note = await self._auth(page, ctx)
        if note is not None and not note.block:
            await self._await_flow(page)
            self._last_step = await _step_key(page)
        return note

    async def _next_step_ready(self, page: Page) -> None:
        """After Save and Continue the old step stays on screen briefly, then a skeleton, then the new step."""
        key = await _step_key(page)
        if self._last_step and key == self._last_step:
            for _ in range(16):  # stays put for good when validation fails
                await page.wait_for_timeout(500)
                key = await _step_key(page)
                if key != self._last_step and key.split("|", 1)[-1]:
                    break
        await _flow_content(page)
        self._last_step = await _step_key(page)

    async def _await_flow(self, page: Page, timeout_ms: int = 30_000) -> None:
        """After sign-in Workday shows a spinner for several seconds, sometimes landing back on the job page."""
        restarted = False
        for _ in range(timeout_ms // 500):
            await page.wait_for_timeout(500)
            if await _visible(page, _A("applyFlowPage")) is not None:
                self._in_flow = True
                await _flow_content(page)
                return
            if await _visible(page, _A("signInContent")) is not None:
                return
            if not restarted and await _visible(page, f'{_A("adventureButton")}, {_A("applyManually")}') is not None:
                restarted = bool(await self._start_application(page))

    # ------------------------------------------------------------------ accounts
    async def _auth(self, page: Page, ctx: ApplyContext) -> StepNote | None:
        from jobpilot.engine.auth import known_account, site_key

        url = page.url
        email = str((ctx.profile.personal or {}).get("email") or "").strip().lower()
        site = site_key(url)
        if not email:
            return StepNote(f"{site}: set personal.email in config/profile.yaml to sign in", block=True)
        self._auth_tries += 1
        if self._auth_tries > 4:
            return StepNote(f"Could not get past the {site} sign-in page — open the job in the JobPilot browser", block=True)

        await _click(page, _A("SignInWithEmailButton"))
        on_create = await _visible(page, _A("verifyPassword")) is not None

        if known_account(url, email):
            if on_create:
                await _click(page, _A("signInLink"))
            return await self._sign_in(page, ctx, url, email)

        if ctx.dry_run:
            return StepNote(
                f"Dry run: {site} needs a Workday account — a LIVE run creates it with your email + COMMON_PASSWORD",
                block=True,
                kind="signup",
            )
        if not on_create:
            await _click(page, _A("createAccountLink"))
        return await self._create(page, ctx, url, email)

    async def _fill_credentials(self, page: Page, email: str, password: str, *, confirm: bool) -> None:
        box = await _visible(page, _A("email"))
        if box is not None:
            await box.fill(email)
        pw = await _visible(page, _A("password"))
        if pw is not None:
            await pw.fill(password)
        if confirm:
            again = await _visible(page, _A("verifyPassword"))
            if again is not None:
                await again.fill(password)
            terms = await _visible(page, _A("createAccountCheckbox"))
            if terms is not None and not await terms.is_checked():
                await terms.check(force=True, timeout=4000)

    async def _create(self, page: Page, ctx: ApplyContext, url: str, email: str) -> StepNote | None:
        from jobpilot.engine.auth import account_password, mark_account, site_key

        site = site_key(url)
        await self._fill_credentials(page, email, account_password(url, email), confirm=True)
        await _click(page, _A("createAccountSubmitButton"), 1000)
        if await _left_auth(page):
            mark_account(url, email, "created", notes="Workday account created by JobPilot")
            return StepNote(f"Created a Workday account on {site} (your email + COMMON_PASSWORD)")
        alert = await _alert_text(page)
        if _EXISTS_RE.search(alert):
            # Made earlier (by JobPilot or by hand) with the same common password, most likely.
            mark_account(url, email, "created", notes="account already existed")
            await _click(page, _A("signInLink"))
            return await self._sign_in(page, ctx, url, email)
        if await _visible(page, _A("verifyPassword")) is None:
            # Account made; this tenant wants the email confirmed before the first sign-in.
            mark_account(url, email, "created", notes="Workday account created by JobPilot (verify email)")
            return await self._sign_in(page, ctx, url, email)
        return StepNote(f"Workday did not accept the new account on {site}: {alert or 'no error shown'}", block=True, kind="signup")

    async def _sign_in(self, page: Page, ctx: ApplyContext, url: str, email: str) -> StepNote | None:
        from jobpilot.accounts.manager import AccountManager
        from jobpilot.engine.auth import mark_account, site_key

        site = site_key(url)
        mgr = AccountManager()
        acct = mgr.get_or_create(site, email)
        first = acct.password_variant or "base"
        variants = [first, *(v for v in ("base", "plus_bang", "plus_hash") if v != first)]
        alert = ""
        for variant in variants:
            await self._fill_credentials(page, email, mgr.password_for(site, email, variant), confirm=False)  # type: ignore[arg-type]
            await _click(page, _A("signInSubmitButton"), 1000)
            if await _left_auth(page):
                self._set_variant(site, email, variant)
                mark_account(url, email, "login_ok")
                return StepNote(f"Signed in to Workday on {site}")
            alert = await _alert_text(page)
            if _VERIFY_RE.search(alert):
                return await self._verify_then_sign_in(page, ctx, url, email, variant)
            if _LOCKED_RE.search(alert):
                return StepNote(f"{site} locked the account after failed sign-ins: {alert}", block=True)
            if not _BAD_PW_RE.search(alert):
                break  # unknown error: do not burn attempts against the lockout counter
        return StepNote(
            f"Could not sign in to {site}" + (f": {alert}" if alert else "") + " — open the job in the JobPilot browser to fix it",
            block=True,
        )

    async def _verify_then_sign_in(self, page: Page, ctx: ApplyContext, url: str, email: str, variant: str) -> StepNote | None:
        from jobpilot.adapters.apply_loop import _verify_by_email
        from jobpilot.engine.auth import site_key

        site = site_key(url)
        if self._verified:
            return StepNote(f"{site} still says the email is not verified — check Gmail for the Workday link", block=True, kind="email_verify")
        self._verified = True
        msg = await _verify_by_email(page, ctx)
        if not msg:
            return StepNote(
                f"{site} wants the account email verified — open the Workday mail in Gmail, click the link, then retry",
                block=True,
                kind="email_verify",
            )
        await page.goto(ctx.job.url, wait_until="domcontentloaded", timeout=90_000)
        await self.prepare(page)
        self._set_variant(site, email, variant)
        return StepNote(f"Verified the Workday account email on {site}; signing in")

    @staticmethod
    def _set_variant(site: str, email: str, variant: str) -> None:
        from sqlmodel import select

        from jobpilot.db.models import Account
        from jobpilot.db.session import get_session

        with get_session() as db:
            acct = db.exec(select(Account).where(Account.site == site, Account.email == email)).first()
            if acct is not None and acct.password_variant != variant:
                acct.password_variant = variant
                db.add(acct)
                db.commit()
