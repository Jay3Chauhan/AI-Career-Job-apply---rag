from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from patchright.async_api import Page

from jobpilot.activity import check_cancel, log
from jobpilot.adapters.base import ApplyContext, ApplyResult, StepNote

logger = logging.getLogger(__name__)

PrepareFn = Callable[[Page], Awaitable[None]]
StepHook = Callable[[Page, ApplyContext], Awaitable[StepNote | None]]

_REVIEW_HINTS = {
    "login": "Site needs a login. Use \"Open in JobPilot browser\" on the job page to log in once (cookies are kept), then retry.",
    "signup": "Site needs an account. Use \"Open in JobPilot browser\" on the job page to create it once, then retry.",
    "email_verify": "Site is asking for an email/OTP code.",
    "captcha": "A captcha must be solved by a human.",
    "unknown": "No application form was found on the page.",
}


def _job_context(ctx: ApplyContext) -> dict[str, Any]:
    job = ctx.job
    return {
        "job_id": job.id,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "url": job.url,
        "description": job.description,
        "source": job.source,
        "ats": job.ats,
    }


async def _verify_by_email(page: Page, ctx: ApplyContext) -> str:
    """Read the verification code / link from Gmail (IMAP) and use it. '' when not possible."""
    from jobpilot.accounts.email_watcher import EmailWatcher, EmailWatcherError
    from jobpilot.accounts.verify import _fill_otp_on_page
    from jobpilot.db.models import utcnow

    try:
        watcher = EmailWatcher()
    except EmailWatcherError:
        return ""
    log("Waiting for the verification email in Gmail (up to 2.5 min)…")
    after = utcnow() - timedelta(minutes=10)
    try:
        found = await asyncio.to_thread(watcher.wait_for_otp, after, timeout_seconds=150, llm=ctx.llm)
    except Exception as exc:
        logger.warning("email verification failed: %s", exc)
        return ""
    if found.get("link"):
        await page.goto(str(found["link"]), wait_until="domcontentloaded", timeout=90_000)
        return "Opened the verification link from Gmail"
    if found.get("otp") and await _fill_otp_on_page(page, str(found["otp"])):
        return "Entered the email verification code from Gmail"
    return ""


def _review_from_fill(items: list[dict[str, Any]], url: str, shot: str) -> list[dict[str, Any]]:
    out = []
    seen: set[str] = set()
    for item in items:
        label = str(item.get("label") or "")
        if label in seen:
            continue
        seen.add(label)
        field = item.get("field")
        out.append(
            {
                "kind": item.get("reason", "unknown_question"),
                "label": label,
                "suggested": item.get("suggested", ""),
                "confidence": item.get("confidence", 0),
                "selector": getattr(field, "selector", "") if field else "",
                "options": list(getattr(field, "options", []) or [])[:40] if field else [],
                "context": {"url": url, "screenshot": shot},
                "held": bool(item.get("prefilled")),
            }
        )
    return out


async def run_form_apply_loop(
    page: Page,
    ctx: ApplyContext,
    *,
    prepare: PrepareFn | None = None,
    max_steps: int = 14,
    navigate: bool = True,
    url: str | None = None,
    before_step: StepHook | None = None,
) -> ApplyResult:
    """Drive a job application from the job URL to the final submit (or dry-run stop)."""
    from jobpilot.browser.widgets import click_apply_cta, dismiss_cookie_banner
    from jobpilot.engine.form_engine import FormEngine
    from jobpilot.engine.page_state import PageState, inspect_page

    job = ctx.job
    target = url or job.url
    engine = FormEngine(
        page,
        ctx.profile,
        ctx.llm,
        ctx.answer_bank,
        ctx.dry_run,
        ctx.settings.screenshots_dir,
        resume_path=ctx.resume_path,
        tag=f"job{job.id}",
    )
    job_ctx = _job_context(ctx)

    if navigate:
        log(f"Opening {target}")
        await page.goto(target, wait_until="domcontentloaded", timeout=90_000)
    await engine.settle()
    await dismiss_cookie_banner(page)
    if prepare is not None:
        await prepare(page)
        await engine.settle(4000)

    answers: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    status, error = "failed", ""
    apply_clicks = 0
    submitted = False
    stuck = 0
    auth_tries = 0
    verify_tried = False
    email = str((ctx.profile.personal or {}).get("email") or "")
    prev_sig: tuple[str, ...] = ()
    held: list[dict[str, Any]] = []

    for step_index in range(max_steps):
        check_cancel()
        note = None
        if before_step is not None:
            note = await before_step(page, ctx)
            if note is not None and note.block:
                shot = await engine.screenshot(note.kind)
                steps.append({"index": step_index, "page_state": note.kind, "reason": note.message, "url": page.url, "screenshot": shot})
                status, error = "needs_review", note.message
                review.append({"kind": note.kind, "label": error, "context": {"url": page.url, "screenshot": shot}})
                log(error, "warn")
                break
            if note is not None and note.message:
                log(note.message)
                await engine.settle()
        info = await inspect_page(page)
        if note is not None and note.form_step and info.state in (PageState.unknown, PageState.job_page):
            info.state, info.reason = PageState.form_step, "adapter: application step without fields"
        step: dict[str, Any] = {
            "index": step_index,
            "page_state": info.state.value,
            "reason": info.reason,
            "url": page.url,
            "fields": info.visible_fields,
        }
        steps.append(step)
        state = info.state

        if state == PageState.success:
            status = "applied" if submitted else "already_applied"
            step["screenshot"] = await engine.screenshot("success")
            log("Application confirmation page detected", "ok")
            break
        if state == PageState.already_applied:
            status = "already_applied"
            log("Already applied to this job", "warn")
            break
        if state == PageState.limit_reached:
            status, error = "limit_reached", f"{job.company or 'Site'} refused the application (application limit reached) — skipping this company for now"
            step["screenshot"] = await engine.screenshot("limit")
            log(error, "warn")
            break
        if submitted and info.captcha_widget:
            shot = await engine.screenshot("captcha_after_submit")
            step["screenshot"] = shot
            status, error = "needs_review", "Captcha appeared after Submit — open the job link and finish it by hand"
            review.append({"kind": "captcha", "label": error, "context": {"url": page.url, "screenshot": shot}})
            log(error, "warn")
            break
        if state == PageState.job_closed:
            status, error = "closed", "Job is closed or no longer available"
            step["screenshot"] = await engine.screenshot("closed")
            log(error, "warn")
            break
        if state in (PageState.login, PageState.signup) and auth_tries < 2:
            from jobpilot.engine.auth import pass_auth_wall

            auth_tries += 1
            msg = await pass_auth_wall(page, email, allow_create=not ctx.dry_run)
            if msg:
                step["outcome"] = "auth"
                log(msg)
                await engine.settle()
                continue
            if ctx.dry_run and info.password_fields >= 2:
                status, error = "needs_review", "Dry run: this site needs an account — a LIVE run creates it with your email + COMMON_PASSWORD"
                step["screenshot"] = await engine.screenshot("signup")
                log(error, "warn")
                break
        if state == PageState.email_verify and not verify_tried:
            verify_tried = True
            msg = await _verify_by_email(page, ctx)
            if msg:
                step["outcome"] = "email_verified"
                log(msg, "ok")
                await engine.settle()
                continue
        if state in (PageState.login, PageState.signup, PageState.email_verify, PageState.captcha):
            shot = await engine.screenshot(state.value)
            step["screenshot"] = shot
            status = "needs_review"
            error = _REVIEW_HINTS.get(state.value, state.value)
            review.append({"kind": state.value, "label": error, "context": {"url": page.url, "screenshot": shot}})
            log(f"Blocked: {error}", "warn")
            break
        if state == PageState.error:
            status, error = "failed", f"Site error page ({info.reason})"
            step["screenshot"] = await engine.screenshot("error")
            log(error, "error")
            break

        if state in (PageState.job_page, PageState.unknown):
            if apply_clicks < 3:
                clicked = await click_apply_cta(page)
                if clicked:
                    apply_clicks += 1
                    step["outcome"] = f"apply_cta_{clicked}"
                    log("Clicked the Apply button")
                    await engine.settle()
                    # Some sites open the form in a new tab.
                    pages = page.context.pages
                    if len(pages) > 1 and pages[-1] is not page:
                        new_page = pages[-1]
                        await new_page.wait_for_load_state("domcontentloaded")
                        await page.goto(new_page.url, wait_until="domcontentloaded")
                        await new_page.close()
                        await engine.settle()
                    continue
            shot = await engine.screenshot("no_form")
            step["screenshot"] = shot
            status, error = "needs_review", _REVIEW_HINTS["unknown"]
            review.append({"kind": "unknown", "label": error, "context": {"url": page.url, "screenshot": shot}})
            log(error, "warn")
            break

        # form_step / review: fill and move on
        page_creates_account = info.password_fields >= 1
        if page_creates_account:
            from jobpilot.engine.auth import account_password

            engine.account_password = account_password(page.url, email)
        fill = await engine.fill_page(job_ctx)
        answers.update(fill["answers"])
        shot = await engine.screenshot(f"step{step_index}")
        step.update(
            {
                "screenshot": shot,
                "filled": fill["filled"],
                "missing": fill["missing"],
                "errors": fill["errors"],
                "review_count": len(fill["review"]),
            }
        )
        ok_count = sum(1 for x in fill["filled"] if x.get("ok"))
        src = ", ".join(f"{v} {k}" for k, v in sorted(fill["sources"].items()))
        log(
            f"Page {step_index + 1}: filled {ok_count}/{len(fill['filled'])} fields"
            + (f" ({src})" if src else "")
            + (f"; still missing: {', '.join(fill['missing'][:5])}" if fill["missing"] else "")
            + (f"; failed: {', '.join(fill['failed_fills'][:4])}" if fill["failed_fills"] else ""),
            "warn" if fill["missing"] else "info",
        )
        page_review = _review_from_fill(fill["review"], page.url, shot)
        # Answers already on an earlier page that nobody confirmed: Next went through, but Submit must not.
        blocking = held + [r for r in page_review if r["kind"] in ("required_missing", "unresolved", "fill_failed", "low_confidence")]

        sig = engine.last_signature
        if sig and sig == prev_sig:
            stuck += 1
        else:
            stuck = 0
        prev_sig = sig
        if stuck >= 2:
            status = "needs_review"
            if blocking:
                error = f"Not submitted: {len(blocking)} required question(s) need your answer"
            else:
                error = "Form did not advance after filling (validation errors: " + "; ".join(fill["errors"][:3]) + ")"
            review.extend(page_review)
            log(error, "warn")
            break

        if page_creates_account and ctx.dry_run:
            # Continuing would register an account on the site with your email — a live-only action.
            review.extend(page_review)
            if blocking:
                status, error = "needs_review", f"{len(blocking)} required question(s) need your answer (account-creation page)"
            else:
                status, error = "dry_run_filled", ""
            log("Dry run: stopped before creating the site account" + (f"; {error}" if error else ""), "warn" if blocking else "ok")
            break

        allow_submit = not ctx.dry_run and not blocking and not info.captcha_widget
        if page_creates_account and blocking:
            nav = "blocked_final_submit"
        else:
            nav = await engine.advance(allow_submit=allow_submit)
        step["navigation"] = nav
        if page_creates_account and nav in ("next", "submit"):
            from jobpilot.engine.auth import mark_account

            mark_account(page.url, email, "created", notes="created during an application")
            log("Created a site account with your email + COMMON_PASSWORD")

        if nav == "next":
            log("Clicked Next / Continue")
            carried = [r for r in page_review if r.get("held")]
            if carried:
                review.extend(carried)
                held.extend(carried)
                log(f"{len(carried)} saved answer(s) need your confirmation before Submit: " + ", ".join(r["label"][:60] for r in carried), "warn")
            await engine.settle()
            continue
        if nav == "submit":
            submitted = True
            log("Clicked final Submit", "ok")
            await engine.settle(10_000)
            await page.wait_for_timeout(1500)
            continue
        if nav == "blocked_final_submit":
            review.extend(page_review)
            if ctx.dry_run:
                if blocking:
                    status = "needs_review"
                    error = f"{len(blocking)} required question(s) need your answer"
                    log(f"Dry run: stopped before Submit; {error}", "warn")
                else:
                    status = "dry_run_filled"
                    note = " (captcha on page: live submit will need you)" if info.captcha_widget else ""
                    log(f"Dry run: form complete, stopped before Submit{note}", "ok")
                    if info.captcha_widget:
                        review.append({"kind": "captcha", "label": "Captcha present on final page", "context": {"url": page.url, "screenshot": shot}})
            else:
                status = "needs_review"
                if info.captcha_widget:
                    error = "Captcha must be solved before submitting"
                    review.append({"kind": "captcha", "label": error, "context": {"url": page.url, "screenshot": shot}})
                else:
                    error = f"Not submitted: {len(blocking)} required question(s) need your answer"
                log(error, "warn")
            break
        # nav == "none"
        if submitted:
            # Confirmation pages can take a moment to render after the submit request.
            await page.wait_for_timeout(4000)
            again = await inspect_page(page)
            if again.state in (PageState.success, PageState.limit_reached) or again.captcha_widget:
                continue
        review.extend(page_review)
        status = "needs_review"
        error = "Could not find a Next or Submit button"
        log(error, "warn")
        break
    else:
        status = "needs_review"
        error = f"Stopped after {max_steps} steps"
        log(error, "warn")

    if status == "failed" and not error:
        error = "Unknown failure"
    return ApplyResult(
        status=status,
        answers=answers,
        steps=steps,
        error=error,
        needs_review_items=review,
        cover_letter=engine.cover_letter,
    )
