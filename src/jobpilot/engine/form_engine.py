from __future__ import annotations

import logging
import random
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from patchright.async_api import Page

from jobpilot.browser.dom_extract import FormField, extract_fields, extract_file_inputs
from jobpilot.browser.session import BrowserSession
from jobpilot.browser.widgets import (
    click_found,
    fill_field,
    find_navigation,
    probe_combobox_options,
    probe_listbox_options,
    upload_file,
)
from jobpilot.config_loader import Profile
from jobpilot.engine.resolver import resolve_fields
from jobpilot.llm.router import LLMRouter
from jobpilot.rag.store import AnswerBank

logger = logging.getLogger(__name__)

_RESUME_RE = re.compile(r"resume|résumé|\bcv\b|curriculum", re.I)
_COVER_RE = re.compile(r"cover|motivation", re.I)
_PHOTO_RE = re.compile(r"photo|picture|headshot|passport size|selfie", re.I)
_OTHER_DOC_RE = re.compile(r"transcript|portfolio|certificate|photo|picture|id proof|other|additional", re.I)


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]


def _safe_name(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", text)[:40]


class FormEngine:
    """Fills one application page at a time and decides how to move forward."""

    def __init__(
        self,
        page: Page,
        profile: Profile,
        llm: LLMRouter | None,
        answer_bank: AnswerBank,
        dry_run: bool = True,
        screenshots_dir: Path | None = None,
        *,
        session: BrowserSession | None = None,
        resume_path: Path | None = None,
        tag: str = "",
    ) -> None:
        self.page = page
        self.profile = profile
        self.llm = llm
        self.answer_bank = answer_bank
        self.dry_run = dry_run
        self.screenshots_dir = screenshots_dir or Path("data/screenshots")
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        self._session = session
        self.resume_path = resume_path
        self.tag = _safe_name(tag)
        self.cover_letter = ""
        self.resume_attached = False
        # Workday & co. empty the <input type=file> after upload; re-filling a page that failed
        # validation must not attach the same document twice.
        self._uploaded: set[tuple[str, str, str]] = set()
        self.account_password = ""  # set by the apply loop when a page creates/uses a site account
        self.last_signature: tuple[str, ...] = ()

    async def screenshot(self, step_name: str) -> str:
        path = self.screenshots_dir / f"{_utc_stamp()}_{self.tag}_{_safe_name(step_name)}.png"
        try:
            await self.page.screenshot(path=str(path), full_page=True, timeout=20_000)
        except Exception:
            try:
                await self.page.screenshot(path=str(path), timeout=10_000)
            except Exception as exc:
                logger.debug("screenshot failed: %s", exc)
                return ""
        return str(path)

    def _resume(self) -> Path | None:
        candidates = [self.resume_path, Path(str((self.profile.files or {}).get("resume_pdf") or ""))]
        for c in candidates:
            if c and str(c) and Path(c).is_file():
                return Path(c).resolve()
        return None

    def _photo(self) -> Path | None:
        p = str((self.profile.files or {}).get("photo") or "")
        return Path(p).resolve() if p and Path(p).is_file() else None

    async def fill_passwords(self) -> int:
        """Fill empty visible password / confirm-password inputs with the site account password."""
        if not self.account_password:
            return 0
        n = 0
        loc = self.page.locator('input[type="password"]')
        for i in range(await loc.count()):
            el = loc.nth(i)
            try:
                if await el.is_visible() and not await el.input_value():
                    await el.fill(self.account_password)
                    n += 1
            except Exception as exc:
                logger.debug("password fill failed: %s", exc)
        return n

    async def _probe_options(self, fields: list[FormField]) -> None:
        probed = 0
        for f in fields:
            # Workday prompts list categories, not answers; they are searched while filling instead.
            if f.field_type != "combobox" or f.widget == "wd_prompt" or f.options or f.current_value or probed >= 20:
                continue
            if f.widget == "listbox_button":
                f.options = await probe_listbox_options(self.page, f)
            else:
                f.options = await probe_combobox_options(self.page, f)
            probed += 1

    def _cover_letter_text(self, job: dict[str, Any]) -> str:
        if self.cover_letter:
            return self.cover_letter
        from jobpilot.rag.cover_letter import generate_cover_letter

        self.cover_letter = generate_cover_letter(
            profile=self.profile,
            job_title=str(job.get("title", "")),
            company=str(job.get("company", "")),
            description=str(job.get("description", "")),
            llm=self.llm,
        )
        return self.cover_letter

    async def upload_documents(self) -> list[dict[str, Any]]:
        resume = self._resume()
        inputs = await extract_file_inputs(self.page)
        log: list[dict[str, Any]] = []
        if not inputs:
            return log
        for i, fi in enumerate(inputs):
            key = (self.page.url.split("#")[0], fi.selector, fi.label or "")
            if fi.has_file or key in self._uploaded:
                continue
            label = fi.label or ""
            is_resume = bool(_RESUME_RE.search(label))
            photo = self._photo()
            if not is_resume and _PHOTO_RE.search(label) and photo is not None:
                ok = await upload_file(self.page, fi.selector, photo, frame_selector=fi.frame_selector)
                if ok:
                    self._uploaded.add(key)
                log.append({"label": label[:80], "value": photo.name, "source": "photo_upload", "ok": ok, "confidence": 1.0})
                continue
            if not is_resume and (_COVER_RE.search(label) or _OTHER_DOC_RE.search(label)):
                continue
            # A single unlabeled upload on an application form is almost always the resume.
            if not is_resume and not (len(inputs) == 1 or i == 0 and not label.strip()):
                continue
            if resume is None:
                log.append({"label": label or "resume", "value": "", "source": "resume_upload", "ok": False, "error": "data/resume.pdf missing"})
                continue
            try:
                ok = await upload_file(self.page, fi.selector, resume, frame_selector=fi.frame_selector)
            except Exception as exc:
                logger.debug("resume upload failed: %s", exc)
                ok = False
            log.append({"label": label[:80] or "resume", "value": resume.name, "source": "resume_upload", "ok": ok, "confidence": 1.0})
            if ok:
                self.resume_attached = True
                self._uploaded.add(key)
                await self.page.wait_for_timeout(1200)  # parsers often re-render the form after upload
        return log

    async def resume_missing(self) -> bool:
        """True when the page has a resume upload that is still empty."""
        if self.resume_attached:
            return False
        for fi in await extract_file_inputs(self.page):
            if _RESUME_RE.search(fi.label or "") and not _COVER_RE.search(fi.label or "") and not fi.has_file:
                return True
        return False

    async def fill_page(self, job: dict[str, Any]) -> dict[str, Any]:
        """Fill every answerable field on the current page."""
        uploads = await self.upload_documents()
        if self.account_password:
            await self.fill_passwords()
        fields = await extract_fields(self.page)
        await self._probe_options(fields)
        fill_log: list[dict[str, Any]] = list(uploads)
        answers: dict[str, Any] = {}
        review_items: list[dict[str, Any]] = []
        skipped: list[Any] = []
        await self._fill_round(fields, job, fill_log, answers, review_items, skipped)

        # Answers can reveal follow-up questions (e.g. a signature after a disability answer).
        seen = {f.selector for f in fields}
        total_found = len(fields)
        for _ in range(2):
            await self.page.wait_for_timeout(500)
            revealed = [f for f in await extract_fields(self.page) if f.selector not in seen and not f.current_value.strip()]
            if not revealed:
                break
            seen.update(f.selector for f in revealed)
            total_found += len(revealed)
            await self._probe_options(revealed)
            await self._fill_round(revealed, job, fill_log, answers, review_items, skipped)

        # Uploading a resume can reveal/auto-fill more fields; re-check what's still missing.
        await self.page.wait_for_timeout(400)
        after = await extract_fields(self.page)
        self.last_signature = tuple([self.page.url.split("#")[0], *sorted(f.selector for f in after)])
        review_labels = {str(r.get("label", "")) for r in review_items}
        missing = [f for f in after if f.required and not f.current_value.strip()]
        for f in missing:
            if (f.label or f.name) not in review_labels:
                review_items.append({"field": f, "label": f.label or f.name, "suggested": "", "confidence": 0.0, "reason": "required_missing"})
        # Required questions that ended up filled (e.g. via a later round) are no longer blocking.
        missing_labels = {f.label or f.name for f in missing}
        review_items = [
            r for r in review_items
            if r.get("reason") not in ("required_missing", "fill_failed") or r.get("label") in missing_labels
        ]
        errors = [f"{f.label}: {f.validation_error}" for f in after if f.validation_error]
        missing_names = [f.label or f.name for f in missing]
        if await self.resume_missing():
            missing_names.insert(0, "Resume/CV upload")
            review_items.append(
                {"field": None, "label": "Resume/CV upload failed — attach data/resume.pdf", "suggested": "", "confidence": 0.0, "reason": "required_missing"}
            )
        for fi in await extract_file_inputs(self.page):
            label = fi.label or ""
            if fi.required and not fi.has_file and not _RESUME_RE.search(label):
                name = re.split(r"\s*[*✱]\s*", label)[0].strip() or "file"
                hint = " — set files.photo in config/profile.yaml" if _PHOTO_RE.search(label) else ""
                missing_names.append(f"Upload: {name}")
                review_items.append(
                    {"field": None, "label": f"Required upload: {name}{hint}", "suggested": "", "confidence": 0.0, "reason": "required_missing"}
                )
        if self.account_password:
            await self.fill_passwords()

        sources = Counter(str(x.get("source", "")).split(":")[0] for x in fill_log if x.get("ok"))
        return {
            "fields_found": total_found,
            "filled": fill_log,
            "answers": answers,
            "review": review_items,
            "missing": missing_names,
            "errors": errors,
            "skipped": skipped,
            "sources": dict(sources),
            "failed_fills": [x["label"] for x in fill_log if not x.get("ok")],
        }

    async def _fill_round(
        self,
        fields: list[FormField],
        job: dict[str, Any],
        fill_log: list[dict[str, Any]],
        answers: dict[str, Any],
        review_items: list[dict[str, Any]],
        skipped: list[Any],
    ) -> None:
        order = {f.selector: i for i, f in enumerate(fields)}
        resolution = resolve_fields(fields, self.profile, self.answer_bank, job, llm=self.llm)
        filled_map: dict[str, dict[str, Any]] = resolution.get("filled") or {}
        review_items.extend(resolution.get("review") or [])
        skipped.extend(resolution.get("skipped") or [])

        for selector, meta in sorted(filled_map.items(), key=lambda kv: order.get(kv[0], 10_000)):
            field: FormField = meta["field"]
            value = str(meta.get("value", ""))
            if value == "__cover_letter__":
                value = self._cover_letter_text(job)
                if not value:
                    continue
            ok = await fill_field(self.page, field, value)
            if not ok and field.field_type == "combobox" and field.options:
                ok = await fill_field(self.page, field, value)
            fill_log.append(
                {
                    "label": (field.label or field.name)[:120],
                    "selector": selector,
                    "type": field.field_type,
                    "value": value[:300],
                    "source": meta.get("source"),
                    "confidence": meta.get("confidence"),
                    "ok": ok,
                }
            )
            answers[selector] = {
                "label": (field.label or field.name)[:200],
                "value": value,
                "source": meta.get("source"),
                "confidence": meta.get("confidence"),
                "ok": ok,
            }
            if not ok and field.required:
                review_items.append(
                    {"field": field, "label": field.label or field.name, "suggested": value, "confidence": meta.get("confidence") or 0, "reason": "fill_failed"}
                )
            await self.page.wait_for_timeout(random.randint(60, 180))

    async def advance(self, *, allow_submit: bool) -> str:
        """Click Next/Continue, or the final submit when allowed.

        Returns 'next', 'submit', 'blocked_final_submit', or 'none'.
        """
        before = self.page.url
        for attempt in range(2):
            nexts, submits = await find_navigation(self.page)
            try:
                if nexts:
                    frame, item = nexts[0]
                    await click_found(frame, item)
                    return "next"
                if submits:
                    if not allow_submit:
                        return "blocked_final_submit"
                    frame, item = submits[-1]
                    await click_found(frame, item)
                    return "submit"
                return "none"
            except Exception as exc:
                # The page re-rendered (or navigated by itself) between finding and clicking.
                logger.debug("navigation click failed (attempt %s): %s", attempt + 1, exc)
                await self.settle(3000)
                if self.page.url != before:
                    return "next"
        return "none"

    async def settle(self, timeout_ms: int = 6000) -> None:
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=20_000)
        except Exception:
            pass
        try:
            await self.page.wait_for_load_state("networkidle", timeout=timeout_ms)
        except Exception:
            pass
        await self.page.wait_for_timeout(500)

    async def current_signature(self) -> tuple[str, ...]:
        fields = await extract_fields(self.page)
        return tuple([self.page.url.split("#")[0], *sorted(f.selector for f in fields)])
