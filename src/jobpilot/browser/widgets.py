from __future__ import annotations

import logging
import re
from pathlib import Path

from patchright.async_api import Frame, FrameLocator, Locator, Page
from rapidfuzz import fuzz

from jobpilot.browser.dom_extract import (
    CLICKABLE_SELECTOR,
    CLICKABLE_SELECTOR_WITH_LINKS,
    FormField,
    list_clickables,
)

logger = logging.getLogger(__name__)

_YES_VALUES = frozenset({"yes", "true", "1", "y", "on", "checked", "agree", "i agree"})
_NO_VALUES = frozenset({"no", "false", "0", "n", "off", "unchecked"})

# Buttons that must never be clicked by navigation logic.
EXCLUDE_BUTTON_RE = re.compile(
    r"google|linkedin|facebook|apple|github|microsoft|indeed|seek|glassdoor|dropbox|drive|"
    r"sign ?in|log ?in|sign ?up|register|create account|cookie|preferences|"
    r"\bback\b|previous|cancel|withdraw|draft|upload|attach|\badd\b|remove|delete|search|filter|"
    r"share|print|enter manually|autofill|use my last|reject|decline",
    re.I,
)
NEXT_BUTTON_RE = re.compile(
    r"^(next|next step|next page|continue|save (and|&) continue|save (and|&) next|proceed|"
    r"continue to (next step|review|application)|review( application)?|go to review)\W*$",
    re.I,
)
FINAL_SUBMIT_RE = re.compile(
    r"^(submit|submit application|submit my application|submit your application|"
    r"apply|apply now|send|send application|finish|complete|complete application|"
    r"submit (and|&) finish|submit & apply)\W*$",
    re.I,
)
_COOKIE_RE = re.compile(
    r"^(accept( all)?( cookies)?|allow all( cookies)?|i accept|agree|i agree|got it|ok|okay|accept & close)$",
    re.I,
)


def _scope(page: Page, frame_selector: str) -> Page | FrameLocator:
    return page.frame_locator(frame_selector) if frame_selector else page


def _field_locator(page: Page, field: FormField) -> Locator:
    return _scope(page, field.frame_selector).locator(field.selector)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def choose_option(value: str, options: list[str]) -> str | None:
    """Map a free-text answer onto one of the visible options (or None)."""
    if not options:
        return None
    val = _norm(value)
    if not val:
        return None
    normed = [_norm(o) for o in options]
    for opt, n in zip(options, normed, strict=True):
        if n == val:
            return opt
    if val in _YES_VALUES or val in _NO_VALUES:
        want_yes = val in _YES_VALUES
        for opt, n in zip(options, normed, strict=True):
            first = re.split(r"[\s,.;:–-]+", n, maxsplit=1)[0]
            if (want_yes and first == "yes") or (not want_yes and first == "no"):
                return opt
        for opt, n in zip(options, normed, strict=True):
            if want_yes and re.match(r"^(i am|i do|i have|i will|i can|i agree|i acknowledge|true)\b", n) and " not" not in n:
                return opt
            if not want_yes and (re.search(r"\b(not|don't|do not|won't|cannot)\b", n)):
                return opt
        return None
    for opt, n in zip(options, normed, strict=True):
        if n.startswith(val) or (len(n) >= 2 and val.startswith(n)):
            return opt
    # Whole-word containment ("india" in "india (+91)", but not in "british indian ocean").
    word_re = re.compile(rf"(?<![a-z0-9]){re.escape(val)}(?![a-z0-9])")
    contained = [(len(n), opt) for opt, n in zip(options, normed, strict=True) if word_re.search(n)]
    if contained:
        return min(contained)[1]
    # Fuzzy last: token_sort handles reordering; plain ratio handles typos. WRatio/token_set
    # score subsets as perfect matches ("university 0" vs "gujarat technological university").
    best: tuple[float, int] | None = None
    for i, n in enumerate(normed):
        score = max(fuzz.token_sort_ratio(val, n), fuzz.ratio(val, n))
        if best is None or score > best[0]:
            best = (score, i)
    if best and best[0] >= 86:
        return options[best[1]]
    return None


UPLOAD_TRIGGER_RE = re.compile(
    r"^(from (my )?(device|computer)|upload( (a |your )?(resume|cv|file|document))?|upload from (device|computer)|"
    r"browse( files)?|choose (a )?file|select (a )?file|attach( (a |your )?(resume|cv))?|my device)\W*$",
    re.I,
)


_MARK_TRIGGER_JS = r"""
(el, pattern) => {
  const re = new RegExp(pattern, 'i');
  const vis = (n) => { const r = n.getBoundingClientRect(); const s = getComputedStyle(n); return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const sel = 'button, a, label, [role="button"], input[type="button"]';
  const pick = (root) => Array.from(root.querySelectorAll(sel)).find(b => vis(b) && re.test((b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim()));
  let found = null;
  let p = el.parentElement;
  for (let i = 0; i < 5 && p && !found; i++, p = p.parentElement) found = pick(p);
  if (!found && document.querySelectorAll('input[type="file"]').length === 1) found = pick(document);
  document.querySelectorAll('[data-jp-upload]').forEach(n => n.removeAttribute('data-jp-upload'));
  if (!found) return false;
  found.setAttribute('data-jp-upload', '1');
  return true;
}
"""


async def _upload_via_trigger(page: Page, loc: Locator, file_path: Path) -> bool:
    """Click the input's visible "From Device" / "Upload resume" button and answer the native file chooser.

    Sites that hide the <input type=file> often only reveal Continue after their own button is used.
    """
    try:
        if not await loc.evaluate(_MARK_TRIGGER_JS, UPLOAD_TRIGGER_RE.pattern):
            return False
    except Exception:
        return False
    try:
        async with page.expect_file_chooser(timeout=5000) as chooser_info:
            await page.locator("[data-jp-upload]").first.click(timeout=4000)
        chooser = await chooser_info.value
        await chooser.set_files(str(file_path))
        return True
    except Exception as exc:
        # The click may only have revealed the real input; the caller falls back to set_input_files.
        logger.debug("upload trigger gave no file chooser: %s", exc)
        return False


async def upload_file(page: Page, selector: str, path: str | Path, *, frame_selector: str = "") -> bool:
    file_path = Path(path)
    if not file_path.is_file():
        logger.warning("Upload skipped; file missing: %s", file_path)
        return False
    loc = _scope(page, frame_selector).locator(selector).first
    if not frame_selector:
        try:
            hidden = not await loc.is_visible()
        except Exception:
            hidden = False
        if hidden and await _upload_via_trigger(page, loc, file_path.resolve()):
            return True
    await loc.set_input_files(str(file_path.resolve()), timeout=15_000)
    return True


async def _option_labels(loc: Locator) -> list[str]:
    """Visible label text for every radio/checkbox matched by a group locator."""
    return await loc.evaluate_all(
        """els => els.map(r => {
            const clean = t => (t || '').replace(/\\s+/g, ' ').trim();
            if (r.id) { const l = document.querySelector(`label[for="${CSS.escape(r.id)}"]`); if (l && clean(l.innerText)) return clean(l.innerText); }
            const w = r.closest('label'); if (w && clean(w.innerText)) return clean(w.innerText);
            if (r.getAttribute('aria-label')) return clean(r.getAttribute('aria-label'));
            const s = r.nextElementSibling; if (s && clean(s.innerText)) return clean(s.innerText);
            return clean(r.value);
        })"""
    )


async def _check(loc: Locator) -> None:
    try:
        await loc.check(timeout=4000)
    except Exception:
        # Styled inputs are often covered by their label.
        await loc.check(timeout=4000, force=True)


async def fill_combobox(page: Page, field: FormField, value: str) -> bool:
    scope = _scope(page, field.frame_selector)
    loc = scope.locator(field.selector).first
    await loc.click(timeout=5000)
    try:
        await loc.fill("")
    except Exception:
        pass
    typed = value[:60]
    await loc.press_sequentially(typed, delay=35)
    options = scope.locator('[role="option"]:visible, [class*="select__option"]:visible')
    texts: list[str] = []
    for _ in range(16):
        await page.wait_for_timeout(250)
        try:
            texts = [t.strip() for t in await options.all_inner_texts() if t.strip()]
        except Exception:
            texts = []
        if texts and not all(re.search(r"no (results|options)|loading|searching", t, re.I) for t in texts):
            break
    texts = [t for t in texts if not re.search(r"^(no (results|options)|loading|searching)", t, re.I)]
    if not texts:
        await page.keyboard.press("Escape")
        return False
    best = choose_option(value, texts) or (texts[0] if len(texts) == 1 else None)
    if best is None:
        await page.keyboard.press("Escape")
        return False
    await options.nth(texts.index(best)).click(timeout=4000)
    return True


_OTHER_FALLBACK_RE = re.compile(r"school|university|college|institution|degree|discipline|major|field of study", re.I)
_OTHER_OPTION_RE = re.compile(r"^(\d+\s*-\s*)?other\b", re.I)


async def _combobox_other(page: Page, field: FormField) -> bool:
    """Searchable school/degree lists rarely contain every Indian institution; pick their 'Other'."""
    scope = _scope(page, field.frame_selector)
    loc = scope.locator(field.selector).first
    try:
        await loc.click(timeout=4000)
        await loc.fill("")
        await loc.press_sequentially("Other", delay=35)
        options = scope.locator('[role="option"]:visible, [class*="select__option"]:visible')
        for _ in range(10):
            await page.wait_for_timeout(250)
            texts = [t.strip() for t in await options.all_inner_texts() if t.strip()]
            pick = next((t for t in texts if _OTHER_OPTION_RE.search(t)), None)
            if pick:
                await options.nth(texts.index(pick)).click(timeout=4000)
                return True
        await page.keyboard.press("Escape")
    except Exception:
        pass
    return False


_TYPEAHEAD_LABEL_RE = re.compile(r"\b(location|city|where are you (based|located)|current location)\b", re.I)
_SUGGESTION_SELECTOR = (
    '.dropdown-results > *:visible, [role="option"]:visible, .pac-item:visible, '
    '[class*="suggestion"] li:visible, [class*="autocomplete"] li:visible'
)


def _is_typeahead(field: FormField) -> bool:
    if field.field_type not in ("text", "input", "search", ""):
        return False
    sel = (field.selector or "").lower()
    return "location" in sel or bool(_TYPEAHEAD_LABEL_RE.search(field.label or ""))


async def fill_typeahead(page: Page, field: FormField, value: str) -> bool:
    """Text input with a suggestion dropdown (Lever location, Google Places): type the city, pick a match."""
    scope = _scope(page, field.frame_selector)
    el = scope.locator(field.selector).first
    city = value.split(",")[0].strip() or value
    await el.click(timeout=4000)
    await el.fill("")
    await el.press_sequentially(city[:40], delay=60)
    suggestions = scope.locator(_SUGGESTION_SELECTOR)
    texts: list[str] = []
    for _ in range(12):
        await page.wait_for_timeout(250)
        try:
            texts = [t.strip() for t in await suggestions.all_inner_texts() if t.strip()]
        except Exception:
            texts = []
        if texts:
            break
    if texts:
        best = choose_option(value, texts) or next((t for t in texts if city.lower() in t.lower()), None)
        if best:
            await suggestions.nth(texts.index(best)).click(timeout=4000)
            return True
    # Plain text field (no suggestions): keep the full answer.
    await el.fill(value)
    return True


async def probe_combobox_options(page: Page, field: FormField, limit: int = 400) -> list[str]:
    """Open a react-select style dropdown and read its options without choosing one."""
    scope = _scope(page, field.frame_selector)
    loc = scope.locator(field.selector).first
    try:
        await loc.click(timeout=3000)
        options = scope.locator('[role="option"]:visible, [class*="select__option"]:visible')
        texts: list[str] = []
        for _ in range(6):
            await page.wait_for_timeout(150)
            texts = [t.strip() for t in await options.all_inner_texts() if t.strip()]
            if texts:
                break
        await page.keyboard.press("Escape")
        return texts[:limit]
    except Exception:
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass
        return []


_PLACEHOLDER_RE = re.compile(r"^(select one|select|choose( one)?|please select|--.*)$", re.I)
_NO_ITEMS_RE = re.compile(r"^(no items|no (results|matches|options)|loading|searching)", re.I)


async def _open_listbox_options(page: Page, scope: Page | FrameLocator) -> tuple[Locator, list[str]]:
    options = scope.locator('[role="listbox"]:visible [role="option"]')
    texts: list[str] = []
    for _ in range(12):
        await page.wait_for_timeout(200)
        try:
            texts = [t.strip() for t in await options.all_inner_texts()]
        except Exception:
            texts = []
        if any(texts):
            break
    return options, texts


async def probe_listbox_options(page: Page, field: FormField, limit: int = 400) -> list[str]:
    scope = _scope(page, field.frame_selector)
    btn = scope.locator(field.selector).first
    try:
        await btn.scroll_into_view_if_needed(timeout=3000)
        await btn.click(timeout=4000)
        _, texts = await _open_listbox_options(page, scope)
        await page.keyboard.press("Escape")
        return [t for t in texts if t and not _PLACEHOLDER_RE.match(t)][:limit]
    except Exception:
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass
        return []


async def fill_listbox_button(page: Page, field: FormField, value: str) -> bool:
    """<button aria-haspopup="listbox"> (Workday "Select One"): open it, click the matching option, verify."""
    scope = _scope(page, field.frame_selector)
    btn = scope.locator(field.selector).first
    await btn.scroll_into_view_if_needed(timeout=3000)
    await btn.click(timeout=5000)
    options, texts = await _open_listbox_options(page, scope)
    real = [t for t in texts if t and not _PLACEHOLDER_RE.match(t)]
    pick = choose_option(value, real) or (real[0] if len(real) == 1 else None)
    if pick is None:
        await page.keyboard.press("Escape")
        return False
    target = options.nth(texts.index(pick))
    try:
        await target.scroll_into_view_if_needed(timeout=2000)
    except Exception:
        pass
    await target.click(timeout=4000)
    await page.wait_for_timeout(400)
    shown = (await btn.inner_text()).strip()
    return bool(shown) and not _PLACEHOLDER_RE.match(shown)


_MARK_PROMPT_OPTIONS_JS = r"""
() => {
  document.querySelectorAll('[data-jp-opt]').forEach(n => n.removeAttribute('data-jp-opt'));
  const vis = (n) => { const r = n.getBoundingClientRect(); const s = getComputedStyle(n); return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const nodes = Array.from(document.querySelectorAll('[data-automation-id="promptOption"], [data-automation-id="promptLeafNode"], [role="option"]'))
    .filter(n => vis(n) && !n.closest('[data-automation-id="selectedItem"], [data-automation-id="selectedItemList"]'));
  const leaves = nodes.filter(n => !nodes.some(m => m !== n && n.contains(m)));
  return leaves.map((n, i) => {
    n.setAttribute('data-jp-opt', String(i));
    return (n.getAttribute('data-automation-label') || n.innerText || n.textContent || '').replace(/\s+/g, ' ').trim();
  });
}
"""
_SOURCE_LABEL_RE = re.compile(r"how did you (hear|find|learn)|^source\b|referral source", re.I)
_SOURCE_FALLBACKS = (
    "Company Website", "Company Career Site", "Careers Website", "Career Site", "Corporate Website",
    "LinkedIn", "Job Board", "Naukri", "Online Job Board", "Internet", "Website", "Online", "Other",
)


async def _prompt_options(page: Page) -> list[str]:
    texts: list[str] = []
    for _ in range(15):
        await page.wait_for_timeout(250)
        try:
            texts = await page.evaluate(_MARK_PROMPT_OPTIONS_JS)
        except Exception:
            texts = []
        if texts and not all(_NO_ITEMS_RE.match(t) for t in texts):
            break
    return [t for t in texts if t and not _NO_ITEMS_RE.match(t)] if texts else []


def _prompt_pick(value: str, texts: list[str], label: str, depth: int) -> str | None:
    pick = choose_option(value, texts)
    if pick:
        return pick
    if len(texts) == 1 and depth > 0:
        return texts[0]
    if _SOURCE_LABEL_RE.search(label or ""):
        for cand in _SOURCE_FALLBACKS:
            pick = choose_option(cand, texts)
            if pick:
                return pick
        return texts[0] if depth > 0 else None
    if _OTHER_FALLBACK_RE.search(label or ""):
        return next((t for t in texts if _OTHER_OPTION_RE.search(t)), None)
    return None


async def fill_wd_prompt(page: Page, field: FormField, value: str) -> bool:
    """Workday multiselect prompt: search, click an option (descending into categories), verify a chip appeared."""
    scope = _scope(page, field.frame_selector)
    inp = scope.locator(field.selector).first
    box = inp.locator('xpath=ancestor::*[starts-with(@data-automation-id,"formField")][1]')

    async def chips() -> int:
        try:
            return await box.locator('[data-automation-id="selectedItem"]').count()
        except Exception:
            return 0

    before = await chips()
    for query in dict.fromkeys([value[:40], ""]):
        try:
            await inp.scroll_into_view_if_needed(timeout=3000)
            await inp.click(timeout=4000)
            await inp.fill("")
            if query:
                await inp.press_sequentially(query, delay=30)
                await inp.press("Enter")
            for depth in range(4):
                texts = await _prompt_options(page)
                if not texts:
                    break
                pick = _prompt_pick(value, texts, field.label, depth if query else depth + 1)
                if pick is None:
                    break
                await page.locator(f'[data-jp-opt="{texts.index(pick)}"]').first.click(timeout=4000)
                await page.wait_for_timeout(700)
                if await chips() > before:
                    await page.keyboard.press("Escape")
                    return True
            await page.keyboard.press("Escape")
        except Exception as exc:
            logger.debug("workday prompt %r failed: %s", query, exc)
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
    return await chips() > before


async def fill_select2(page: Page, select: Locator, value: str) -> bool:
    """select2 search dropdowns (Avature, iCIMS…): options load only after typing; fall back to "Other"."""
    container = select.locator("xpath=following-sibling::span[contains(@class,'select2')][1]")
    for query in dict.fromkeys([value, value.split(",")[0].strip(), "Other"]):
        if not query:
            continue
        try:
            await container.locator(".select2-selection").first.click(timeout=4000)
            search = page.locator(".select2-container--open .select2-search__field").first
            if await search.count():
                await search.fill("")
                await search.type(query[:40], delay=25)
            await page.wait_for_timeout(1800)
            results = page.locator(".select2-container--open .select2-results__option:not(.select2-results__message)")
            texts = [t.strip() for t in await results.all_inner_texts()]
            pick = choose_option(query, texts) or (
                next((t for t in texts if re.match(r"^other\b", t, re.I)), None) if query == "Other" else None
            )
            if pick is None:
                await page.keyboard.press("Escape")
                continue
            await results.nth(texts.index(pick)).click(timeout=4000)
            return True
        except Exception as exc:
            logger.debug("select2 fill %r failed: %s", query, exc)
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
    return False


async def fill_field(page: Page, field: FormField, value: str) -> bool:
    """Fill a single form control. Returns True on success."""
    if not field.selector:
        return False
    val = (value or "").strip()
    ftype = (field.field_type or "text").lower()
    scope = _scope(page, field.frame_selector)
    loc = scope.locator(field.selector)
    try:
        if not await loc.count():
            return False
        if ftype == "file":
            return await upload_file(page, field.selector, val, frame_selector=field.frame_selector)
        if field.widget == "listbox_button":
            return await fill_listbox_button(page, field, val)
        if field.widget == "wd_prompt":
            return await fill_wd_prompt(page, field, val)

        if ftype == "select":
            el = loc.first
            if await el.evaluate("e => e.classList.contains('select2-hidden-accessible')"):
                return await fill_select2(page, el, val)
            picked = choose_option(val, field.options) or val
            for kwargs in ({"label": picked}, {"value": picked}):
                try:
                    await el.select_option(**kwargs, timeout=4000)
                    return True
                except Exception:
                    continue
            return False

        if ftype in ("radio", "checkbox_group"):
            labels = await _option_labels(loc)
            wanted = [val] if ftype == "radio" else [v.strip() for v in re.split(r"[,;\n]", val) if v.strip()]
            done = False
            for want in wanted:
                pick = choose_option(want, labels)
                if pick is None:
                    continue
                await _check(loc.nth(labels.index(pick)))
                done = True
            return done

        if ftype == "checkbox":
            want_on = _norm(val) in _YES_VALUES or (bool(val) and _norm(val) not in _NO_VALUES)
            el = loc.first
            if want_on:
                await _check(el)
            elif await el.is_checked():
                await el.uncheck(timeout=4000, force=True)
            return True

        if ftype == "combobox":
            if await fill_combobox(page, field, val):
                return True
            if _OTHER_FALLBACK_RE.search(field.label or "") and not _OTHER_OPTION_RE.search(val):
                return await _combobox_other(page, field)
            return False

        if _is_typeahead(field):
            ok = await fill_typeahead(page, field, val)
            try:
                await loc.first.dispatch_event("blur")
            except Exception:
                pass
            return ok

        el = loc.first
        if ftype == "date" and re.match(r"^\d{4}-\d{2}-\d{2}$", val) is None:
            return False
        try:
            await el.fill(val, timeout=5000)
        except Exception:
            await el.click(timeout=4000, force=True)
            await page.keyboard.press("Control+A")
            await page.keyboard.type(val, delay=10)
        try:
            await el.dispatch_event("change")
            await el.dispatch_event("blur")
        except Exception:
            pass
        return True
    except Exception as exc:
        logger.debug("fill_field failed %s: %s", field.selector, exc)
        return False


async def _click_nth(frame: Frame, index: int, *, include_links: bool) -> bool:
    sel = CLICKABLE_SELECTOR_WITH_LINKS if include_links else CLICKABLE_SELECTOR
    loc = frame.locator(sel).nth(index)
    try:
        await loc.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    try:
        await loc.click(timeout=6000)
    except Exception:
        await loc.click(timeout=6000, force=True)
    return True


async def dismiss_cookie_banner(page: Page) -> bool:
    for sel in ("#onetrust-accept-btn-handler", "button#accept-recommended-btn-handler", "[data-testid='cookie-accept']"):
        try:
            loc = page.locator(sel).first
            if await loc.count() and await loc.is_visible():
                await loc.click(timeout=2000)
                return True
        except Exception:
            continue
    for item in await list_clickables(page.main_frame):
        if _COOKIE_RE.match(item["text"]) and not item.get("in_form"):
            try:
                await _click_nth(page.main_frame, int(item["index"]), include_links=False)
                return True
            except Exception:
                continue
    return False


async def click_apply_cta(page: Page) -> str:
    """Click the job page's Apply button. Returns '', 'clicked', or 'navigated'.

    Links are followed with goto() so target=_blank does not open a stray tab.
    """
    from jobpilot.engine.page_state import APPLY_CTA_RE

    frames = [page.main_frame, *[f for f in page.frames if f.parent_frame == page.main_frame]]
    for frame in frames:
        items = await list_clickables(frame, include_links=True)
        candidates = [
            i for i in items
            if APPLY_CTA_RE.match(i["text"]) and not i["disabled"] and not EXCLUDE_BUTTON_RE.search(i["text"])
        ]
        # Prefer CTAs outside the header/footer chrome.
        candidates.sort(key=lambda i: (i.get("in_chrome", False), i["tag"] == "a"))
        for item in candidates:
            href = str(item.get("href") or "")
            try:
                if item["tag"] == "a" and href.startswith("http") and "#" not in href.split("/")[-1]:
                    await page.goto(href, wait_until="domcontentloaded", timeout=60_000)
                    return "navigated"
                await _click_nth(frame, int(item["index"]), include_links=True)
                return "clicked"
            except Exception as exc:
                logger.debug("apply CTA click failed: %s", exc)
                continue
    return ""


async def find_navigation(page: Page) -> tuple[list[tuple[Frame, dict]], list[tuple[Frame, dict]]]:
    """Return (next_buttons, submit_buttons) across the page and child frames."""
    nexts: list[tuple[Frame, dict]] = []
    submits: list[tuple[Frame, dict]] = []
    frames = [page.main_frame, *[f for f in page.frames if f.parent_frame == page.main_frame]]
    for frame in frames:
        for item in await list_clickables(frame):
            text = item["text"]
            if item["disabled"] or item.get("in_chrome") or EXCLUDE_BUTTON_RE.search(text):
                continue
            if NEXT_BUTTON_RE.match(text):
                nexts.append((frame, item))
            elif FINAL_SUBMIT_RE.match(text) or (item["type"] == "submit" and item.get("in_form") and len(text) < 40):
                submits.append((frame, item))
    return nexts, submits


async def click_found(frame: Frame, item: dict) -> bool:
    return await _click_nth(frame, int(item["index"]), include_links=False)


async def click_button_by_text(page: Page, texts: list[str]) -> bool:
    """Click a visible button whose text exactly matches one of ``texts`` (case-insensitive)."""
    wanted = {_norm(t) for t in texts if t.strip()}
    for item in await list_clickables(page.main_frame):
        if _norm(item["text"]) in wanted and not item["disabled"] and not EXCLUDE_BUTTON_RE.search(item["text"]):
            try:
                return await _click_nth(page.main_frame, int(item["index"]), include_links=False)
            except Exception:
                continue
    return False
