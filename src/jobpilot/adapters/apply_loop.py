from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from patchright.async_api import Page

from jobpilot.activity import check_cancel, log
from jobpilot.adapters.base import ApplyContext, ApplyResult

logger = logging.getLogger(__name__)

PrepareFn = Callable[[Page], Awaitable[None]]

_REVIEW_HINTS = {
    "login": "Site needs a login. Log in once with `jobpilot browser <url>` (cookies are kept), then retry.",
    "signup": "Site needs an account. Create it once with `jobpilot browser <url>`, then retry.",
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
    prev_sig: tuple[str, ...] = ()

    for step_index in range(max_steps):
        check_cancel()
        info = await inspect_page(page)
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
        if state == PageState.job_closed:
            status, error = "closed", "Job is closed or no longer available"
            step["screenshot"] = await engine.screenshot("closed")
            log(error, "warn")
            break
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
        blocking = [r for r in page_review if r["kind"] in ("required_missing", "unresolved", "fill_failed", "low_confidence")]

        sig = engine.last_signature
        if sig and sig == prev_sig:
            stuck += 1
        else:
            stuck = 0
        prev_sig = sig
        if stuck >= 2:
            status = "needs_review"
            error = "Form did not advance after filling (validation errors: " + "; ".join(fill["errors"][:3]) + ")"
            review.extend(page_review)
            log(error, "warn")
            break

        allow_submit = not ctx.dry_run and not blocking and not info.captcha_widget
        nav = await engine.advance(allow_submit=allow_submit)
        step["navigation"] = nav

        if nav == "next":
            log("Clicked Next / Continue")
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
