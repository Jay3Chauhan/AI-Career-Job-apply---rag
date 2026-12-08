from __future__ import annotations

import logging
import re

from patchright.async_api import Page

from jobpilot.accounts.email_watcher import EmailWatcher
from jobpilot.db.models import utcnow
from jobpilot.llm.router import LLMRouter

logger = logging.getLogger(__name__)

_OTP_SELECTORS = (
    'input[name*="otp" i]',
    'input[name*="code" i]',
    'input[name*="token" i]',
    'input[id*="otp" i]',
    'input[id*="code" i]',
    'input[autocomplete="one-time-code"]',
    'input[inputmode="numeric"]',
    'input[type="tel"]',
    'input[type="text"][maxlength="8"]',
    'input[type="text"][maxlength="6"]',
)


async def _fill_otp_on_page(page: Page, otp: str) -> bool:
    digits = re.sub(r"\D", "", otp)
    if not digits:
        return False

    for selector in _OTP_SELECTORS:
        loc = page.locator(selector)
        try:
            count = await loc.count()
        except Exception:
            continue
        if count == 0:
            continue
        try:
            if count == 1:
                await loc.first.fill(digits)
                await _try_submit_otp(page)
                return True
            if count <= len(digits):
                for i in range(count):
                    await loc.nth(i).fill(digits[i] if i < len(digits) else "")
                await _try_submit_otp(page)
                return True
            await loc.first.fill(digits)
            await _try_submit_otp(page)
            return True
        except Exception as exc:
            logger.debug("OTP fill failed for %s: %s", selector, exc)
    return False


async def _try_submit_otp(page: Page) -> None:
    for selector in (
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("Verify")',
        'button:has-text("Continue")',
        'button:has-text("Submit")',
    ):
        try:
            btn = page.locator(selector).first
            if await btn.count() and await btn.is_visible():
                await btn.click(timeout=5000)
                return
        except Exception:
            continue


async def handle_email_verification(
    page: Page,
    watcher: EmailWatcher,
    llm: LLMRouter | None = None,
    *,
    timeout_seconds: int = 180,
    senders: list[str] | None = None,
    subject_hints: list[str] | None = None,
) -> bool:
    """
    Wait for a verification email, then enter an OTP on the page or open a magic link.
    Returns True when an action was taken successfully.
    """
    after = utcnow()
    result = watcher.wait_for_otp(
        after,
        timeout_seconds=timeout_seconds,
        senders=senders,
        subject_hints=subject_hints,
        llm=llm,
    )

    link = result.get("link")
    if link:
        try:
            await page.goto(str(link), wait_until="domcontentloaded", timeout=90_000)
            return True
        except Exception as exc:
            logger.warning("Failed to open verification link: %s", exc)

    otp = result.get("otp")
    if otp:
        if await _fill_otp_on_page(page, str(otp)):
            return True

    return False