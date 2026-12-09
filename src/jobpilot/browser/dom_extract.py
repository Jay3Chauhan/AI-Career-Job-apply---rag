from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from patchright.async_api import Frame, Page

logger = logging.getLogger(__name__)


@dataclass
class FormField:
    name: str = ""
    label: str = ""
    field_type: str = "text"
    required: bool = False
    options: list[str] = field(default_factory=list)
    current_value: str = ""
    selector: str = ""
    frame_selector: str = ""
    validation_error: str = ""
    tag: str = "input"
    placeholder: str = ""
    # How to operate a non-native control: "listbox_button" (button + role=listbox popup),
    # "wd_prompt" (Workday search-and-pick), "" for native inputs.
    widget: str = ""

    @property
    def is_choice(self) -> bool:
        return self.field_type in ("select", "radio", "checkbox_group", "combobox") and bool(
            self.options
        )


@dataclass
class FileInput:
    selector: str
    label: str
    frame_selector: str = ""
    has_file: bool = False
    accept: str = ""
    required: bool = False


# Shared JS helpers: visibility, CSS escaping, stable selectors, and label discovery.
_JS_HELPERS = r"""
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/[^a-zA-Z0-9_-]/g, '\\$&');
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const textOf = (n) => clean(n ? (n.innerText || n.textContent || '') : '');
  const pathSelector = (el) => {
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && parts.length < 8) {
      if (node.id) { parts.unshift(`#${esc(node.id)}`); break; }
      const parent = node.parentElement;
      if (!parent) break;
      const same = Array.from(parent.children).filter(c => c.tagName === node.tagName);
      const idx = same.indexOf(node) + 1;
      parts.unshift(`${node.tagName.toLowerCase()}:nth-of-type(${idx})`);
      node = parent;
    }
    return parts.join(' > ');
  };
  const buildSelector = (el) => {
    const auto = el.getAttribute('data-automation-id');
    if (auto && document.querySelectorAll(`[data-automation-id="${auto}"]`).length === 1) return `[data-automation-id="${auto}"]`;
    if (el.id && document.querySelectorAll(`#${esc(el.id)}`).length === 1) return `#${esc(el.id)}`;
    const name = el.getAttribute('name');
    if (name) {
      const sel = `${el.tagName.toLowerCase()}[name="${name.replace(/"/g, '\\"')}"]`;
      if (document.querySelectorAll(sel).length === 1) return sel;
    }
    const testId = el.getAttribute('data-testid');
    if (testId && document.querySelectorAll(`[data-testid="${testId}"]`).length === 1) return `[data-testid="${testId}"]`;
    return pathSelector(el);
  };
  const stripOwn = (labelEl, el) => {
    // Label text without nested option/control text. A dedicated label child wins (Lever wraps
    // the whole question, including typeahead "no results" text, in one <label>).
    const inner = labelEl.querySelector('.application-label, [class*="label"]:not(input):not(select)');
    if (inner && !inner.contains(el) && textOf(inner)) return textOf(inner);
    const clone = labelEl.cloneNode(true);
    clone.querySelectorAll(
      'input, select, textarea, option, ul, [role="listbox"], [class*="dropdown"], [class*="error"], [aria-live], svg, style, script'
    ).forEach(n => n.remove());
    return textOf(clone);
  };
  const containerLabel = (el) => {
    const box = el.closest('.application-question, .field, .form-group, .form-field, [class*="question"], [class*="Field"], [class*="field"], [data-automation-id*="formField"], li');
    if (!box) return '';
    const cand = box.querySelector('.application-label, label, legend, [class*="label"], [class*="Label"], [class*="title"], h3, h4');
    if (cand && cand !== el && !cand.contains(el)) return textOf(cand);
    if (cand && cand.contains(el)) return stripOwn(cand, el);
    return '';
  };
  // Avature & co. put the current value in a screen-reader span inside the label ("College? *Select an option").
  const labelText = (lbl) => {
    if (!lbl.querySelector('[aria-hidden="true"], .screenReaderVisibility, .sr-only, .visually-hidden, select')) return textOf(lbl);
    const c = lbl.cloneNode(true);
    c.querySelectorAll('[id$="-labelValue"], .screenReaderVisibility, .sr-only, .visually-hidden, select, option').forEach(n => n.remove());
    return clean(c.textContent);
  };
  const labelFor = (el) => {
    const id = el.id;
    if (id) {
      const lbl = document.querySelector(`label[for="${esc(id)}"]`);
      if (lbl && labelText(lbl)) return labelText(lbl);
    }
    const labelled = el.getAttribute('aria-labelledby');
    if (labelled) {
      const parts = labelled.split(/\s+/).map(i => textOf(document.getElementById(i))).filter(Boolean);
      if (parts.length) return parts.join(' ');
    }
    const aria = el.getAttribute('aria-label');
    if (aria) return clean(aria);
    const wrap = el.closest('label');
    if (wrap) { const t = stripOwn(wrap, el); if (t) return t; }
    const fromBox = containerLabel(el);
    if (fromBox) return fromBox;
    const placeholder = el.getAttribute('placeholder');
    if (placeholder) return clean(placeholder);
    let p = el.parentElement;
    for (let i = 0; i < 3 && p; i++) {
      const prev = p.previousElementSibling;
      if (prev && /^(LABEL|SPAN|P|DIV|H[1-6]|LEGEND)$/.test(prev.tagName)) {
        const t = textOf(prev);
        if (t && t.length < 200) return t;
      }
      p = p.parentElement;
    }
    return clean(el.getAttribute('name') || el.getAttribute('id') || '');
  };
  const optionLabel = (r) => {
    if (r.id) {
      const l = document.querySelector(`label[for="${esc(r.id)}"]`);
      if (l && textOf(l)) return textOf(l);
    }
    const wrap = r.closest('label');
    if (wrap && textOf(wrap)) return textOf(wrap);
    const aria = r.getAttribute('aria-label');
    if (aria) return clean(aria);
    const sib = r.nextElementSibling;
    if (sib && textOf(sib)) return textOf(sib);
    return clean(r.value || '');
  };
  const groupQuestion = (el, fallback) => {
    const fs = el.closest('fieldset');
    if (fs) {
      const legend = fs.querySelector('legend');
      if (legend && textOf(legend)) return textOf(legend);
    }
    const rg = el.closest('[role="radiogroup"], [role="group"]');
    if (rg) {
      const lb = rg.getAttribute('aria-labelledby');
      if (lb) { const t = textOf(document.getElementById(lb)); if (t) return t; }
      if (rg.getAttribute('aria-label')) return clean(rg.getAttribute('aria-label'));
    }
    // Lever & co.: each option sits in its own <li><label>, the question is a sibling of the list.
    const name = el.getAttribute('name');
    if (name) {
      const group = Array.from(document.querySelectorAll(`input[name="${name.replace(/"/g, '\\"')}"]`));
      const optionTexts = new Set(group.map(optionLabel));
      let p = el.parentElement;
      for (let i = 0; i < 8 && p && p !== document.body; i++, p = p.parentElement) {
        if (!group.every(r => p.contains(r))) continue;
        const cands = p.querySelectorAll('.application-label, legend, label, [class*="label" i], [class*="title" i], [class*="question" i], h3, h4, h5, p');
        for (const c of cands) {
          if (group.some(r => c.contains(r))) continue;
          const t = textOf(c);
          if (t && t.length < 400 && !optionTexts.has(t)) return t;
        }
      }
    }
    const fromBox = containerLabel(el);
    if (fromBox) return fromBox;
    return fallback;
  };
"""

_EXTRACT_FIELDS_JS = (
    "() => {"
    + _JS_HELPERS
    + r"""
  const validationFor = (el) => {
    const described = el.getAttribute('aria-describedby');
    if (described) {
      for (const id of described.split(/\s+/)) {
        const n = document.getElementById(id);
        if (!n || !isVisible(n)) continue;
        const cls = String(n.className || '');
        if (/error|invalid/i.test(cls) || n.getAttribute('role') === 'alert') {
          const t = textOf(n);
          if (t) return t;
        }
      }
    }
    const box = el.closest('.field, .form-group, .application-question, [class*="field"], [class*="Field"], [class*="question"]');
    const ownBox = (b) => {
      // a wrapper around several questions would report another field's error
      const names = new Set();
      for (const c of b.querySelectorAll('input:not([type="hidden"]), select, textarea')) names.add(c.name || c.id || c);
      return names.size <= 1;
    };
    if (box && ownBox(box)) {
      const err = box.querySelector('[class*="error"]:not(input):not(select):not(textarea), [role="alert"], .invalid-feedback');
      if (err && isVisible(err) && textOf(err)) return textOf(err).slice(0, 200);
    }
    return el.getAttribute('aria-invalid') === 'true' ? 'invalid' : '';
  };

  // Bot traps (Workday "beecatcher": "This input is for robots only") — filling one gets the form rejected.
  const HONEYPOT_RE = /robots only|leave (this )?(field )?(blank|empty)|do not (fill|enter)|honeypot/i;
  const isHoneypot = (el) => /beecatcher|honeypot/i.test((el.getAttribute('data-automation-id') || '') + ' ' + (el.name || '') + ' ' + (el.className || ''));
  const PLACEHOLDER_RE = /^(select one|select|choose( one)?|please select|--.*)$/i;

  const out = [];
  const seenGroups = new Set();
  const nodes = document.querySelectorAll('input, select, textarea');
  for (const el of nodes) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'password', 'file', 'search'].includes(type)) continue;
    if (el.getAttribute('role') === 'searchbox') continue;
    if (isHoneypot(el)) continue;
    if (el.closest('header, nav, footer, [role="search"], #onetrust-consent-sdk, [class*="cookie"]')) continue;
    // Option rows inside an open Workday prompt popup are not questions.
    if (el.closest('[data-automation-id="activeListContainer"], [data-automation-id="promptOption"], [data-automation-id="promptLeafNode"]')) continue;
    if (el.disabled || el.readOnly && type !== 'radio' && type !== 'checkbox') continue;
    // react-select & co. render a hidden "required" proxy input next to the real combobox.
    if (type !== 'radio' && type !== 'checkbox' && tag === 'input' &&
        (el.getAttribute('aria-hidden') === 'true' || /requiredInput|dummy-input/i.test(el.className || ''))) continue;
    // Custom-styled radios/checkboxes hide the input; check its label instead.
    let visible = isVisible(el);
    if (!visible && (type === 'radio' || type === 'checkbox')) {
      const l = (el.id && document.querySelector(`label[for="${esc(el.id)}"]`)) || el.closest('label');
      visible = isVisible(l);
    }
    if (!visible) continue;

    let fieldType = type || tag;
    if (tag === 'select') fieldType = 'select';
    if (tag === 'textarea') fieldType = 'textarea';
    let label = labelFor(el);
    const name = el.getAttribute('name') || el.id || '';
    let required = el.required || el.getAttribute('aria-required') === 'true';
    let options = [];
    let current = '';
    let selector = buildSelector(el);

    if (tag === 'select') {
      for (const opt of el.options) {
        const t = clean(opt.label || opt.text || '');
        if (t && opt.value !== '' && !/^(select|choose|please select|--)/i.test(t)) options.push(t);
      }
      current = el.selectedIndex > 0 || (el.value && el.options[el.selectedIndex] && el.options[el.selectedIndex].value !== '') ? clean(el.options[el.selectedIndex].text) : '';
    } else if ((type === 'radio' || type === 'checkbox') && name) {
      const group = Array.from(document.querySelectorAll(`input[type="${type}"][name="${name.replace(/"/g, '\\"')}"]`));
      if (type === 'radio' || group.length > 1) {
        if (seenGroups.has(type + name)) continue;
        seenGroups.add(type + name);
        options = group.map(optionLabel).filter(Boolean);
        label = groupQuestion(el, label);
        if (options.includes(label)) label = groupQuestion(el, name.replace(/[_\[\]]+/g, ' ').trim());
        fieldType = type === 'radio' ? 'radio' : 'checkbox_group';
        selector = `input[type="${type}"][name="${name.replace(/"/g, '\\"')}"]`;
        current = group.filter(r => r.checked).map(optionLabel).join(', ');
        required = required || group.some(r => r.required);
      } else {
        current = el.checked ? 'true' : '';
      }
    } else if (type === 'radio' || type === 'checkbox') {
      current = el.checked ? 'true' : '';
    } else {
      current = el.value || '';
    }

    const role = el.getAttribute('role');
    let widget = '';
    const auto = el.getAttribute('data-automation-id') || '';
    const promptBox = el.closest('[data-automation-id="multiSelectContainer"], [data-uxi-widget-type="multiselect"]');
    if (promptBox || auto === 'searchBox' || el.getAttribute('data-uxi-widget-type') === 'selectinput') {
      // Workday search-and-pick: typed text means nothing until an option is clicked.
      fieldType = 'combobox';
      widget = 'wd_prompt';
      const box = el.closest('[data-automation-id^="formField"]') || promptBox || el.parentElement;
      current = Array.from(box.querySelectorAll('[data-automation-id="selectedItem"]')).map(textOf).filter(Boolean).join(', ');
    } else if (role === 'combobox' || el.getAttribute('aria-autocomplete') === 'list' || el.closest('[class*="select__control"]')) {
      fieldType = 'combobox';
      // react-select keeps the chosen value outside the input.
      const ctl = el.closest('[class*="select__control"], [class*="control"]');
      const single = ctl && ctl.querySelector('[class*="singleValue"], [class*="single-value"]');
      if (single) current = textOf(single);
    }
    const datePart = /^dateSection(Month|Day|Year)-input$/.exec(auto);
    if (datePart) {
      const box = el.closest('[data-automation-id^="formField"]');
      const head = box && box.querySelector('label, legend');
      label = `${head ? textOf(head) : label} (${datePart[1].toLowerCase()})`;
      fieldType = 'text';
    }
    if (HONEYPOT_RE.test(label)) continue;
    if (/\*|✱|\(required\)/i.test(label)) required = true;
    label = label.replace(/\s*[\*✱]\s*/g, ' ').replace(/\(required\)/i, '').replace(/\s+/g, ' ').trim();

    out.push({
      name, label, field_type: fieldType, required, options,
      current_value: current, selector, frame_selector: '',
      validation_error: validationFor(el), tag,
      placeholder: el.getAttribute('placeholder') || '',
      widget,
    });
  }

  // Button dropdowns (Workday "Select One", Headless UI…): a <button aria-haspopup="listbox"> whose
  // options only exist in the DOM while it is open.
  for (const el of document.querySelectorAll('button[aria-haspopup="listbox"]')) {
    if (!isVisible(el) || el.disabled) continue;
    if (el.closest('header, nav, footer, [role="search"], #onetrust-consent-sdk')) continue;
    let label = labelFor(el);
    const aria = el.getAttribute('aria-label') || '';
    const text = textOf(el);
    // Workday's aria-label is "<current value> Required" ("Select One Required", "No Required"), never the question.
    if (!label || label === clean(aria)) {
      const box = el.closest('fieldset, [data-automation-id^="formField"]');
      const head = box && box.querySelector('legend, label');
      label = head && !head.contains(el) ? textOf(head) : '';
    }
    if (!label.trim()) {
      label = aria.replace(/\s*\brequired\b.*$/i, '').trim();
      if (label.toLowerCase() === text.toLowerCase() || /^select one$/i.test(label)) label = '';
    }
    let required = el.getAttribute('aria-required') === 'true' || /\brequired\b/i.test(aria);
    if (/\*|✱|\(required\)/i.test(label)) required = true;
    label = label.replace(/\s*[\*✱]\s*/g, ' ').replace(/\(required\)/i, '').replace(/\s+/g, ' ').trim();
    if (!label) continue;
    out.push({
      name: el.getAttribute('name') || el.id || '', label, field_type: 'combobox', required, options: [],
      current_value: PLACEHOLDER_RE.test(text) ? '' : text, selector: buildSelector(el), frame_selector: '',
      validation_error: el.getAttribute('aria-invalid') === 'true' ? 'invalid' : validationFor(el), tag: 'button',
      placeholder: '', widget: 'listbox_button',
    });
  }
  return out;
}
"""
)

_FILE_INPUTS_JS = (
    "() => {"
    + _JS_HELPERS
    + r"""
  // "Autofill from resume" widgets (Ashby, Workable…) re-parse and overwrite fields we already filled.
  const isAutofill = (el) => !!el.closest('[class*="autofill"], [class*="Autofill"], [data-testid*="autofill"]');
  // Greenhouse & co. label the input "Attach"; the real name ("Resume/CV") is on the upload group.
  const generic = /^(attach|upload|browse|choose( a)? file|select( a)? file|drop|or|replace|add file)\b/i;
  return Array.from(document.querySelectorAll('input[type="file"]')).filter(el => !isAutofill(el)).map(el => {
    const parts = [];
    const own = labelFor(el);
    if (own && !generic.test(own)) parts.push(own);
    const group = el.closest('[role="group"][aria-labelledby], [aria-labelledby]');
    if (group) {
      const t = group.getAttribute('aria-labelledby').split(/\s+/).map(i => textOf(document.getElementById(i))).filter(Boolean).join(' ');
      if (t) parts.push(t);
    }
    let p = el.parentElement;
    for (let i = 0; i < 6 && p && p !== document.body && parts.length < 2; i++, p = p.parentElement) {
      const head = p.querySelector('legend, .upload-label, .application-label, [class*="label" i], label, h3, h4');
      const t = head && !head.contains(el) ? textOf(head) : '';
      if (t && !generic.test(t)) { parts.push(t); break; }
    }
    parts.push((el.id || '') + ' ' + (el.getAttribute('name') || ''));
    const required = el.required || el.getAttribute('aria-required') === 'true' ||
      !!(group && group.getAttribute('aria-required') === 'true') || /[\*✱]/.test(parts.slice(0, -1).join(' '));
    // Workday empties the input after upload and lists the file next to it (also in a saved draft).
    const box = el.closest('[data-automation-id="attachments-FileUpload"], [data-automation-id^="formField"]');
    const listed = !!(box && box.querySelector('[data-automation-id="file-upload-item"], [data-automation-id="file-upload-successful"]'));
    return {
      selector: buildSelector(el),
      label: clean(parts.join(' ')).slice(0, 200),
      has_file: !!(el.files && el.files.length) || listed,
      accept: el.getAttribute('accept') || '',
      required,
    };
  });
}
"""
)


async def _frame_selector(frame: Frame) -> str:
    try:
        el = await frame.frame_element()
        fid = await el.get_attribute("id")
        if fid:
            return f'iframe[id="{fid}"]'
        fname = await el.get_attribute("name")
        if fname:
            return f'iframe[name="{fname}"]'
    except Exception:
        pass
    url = (frame.url or "").split("?")[0]
    return f'iframe[src*="{url[-40:]}"]' if url else "iframe"


async def _iter_frames(page: Page) -> list[tuple[str, Frame]]:
    out: list[tuple[str, Frame]] = [("", page.main_frame)]
    for frame in page.frames:
        if frame == page.main_frame or frame.parent_frame != page.main_frame:
            continue
        url = (frame.url or "").lower()
        if not url or url.startswith("about:") or any(
            x in url for x in ("recaptcha", "hcaptcha", "googletagmanager", "doubleclick", "youtube")
        ):
            continue
        out.append((await _frame_selector(frame), frame))
    return out


async def extract_fields(page: Page) -> list[FormField]:
    """Extract visible form controls from the page and same-origin/child frames."""
    fields: list[FormField] = []
    seen: set[tuple[str, str]] = set()
    for frame_selector, frame in await _iter_frames(page):
        try:
            raw: list[dict[str, Any]] = await frame.evaluate(_EXTRACT_FIELDS_JS)
        except Exception as exc:
            logger.debug("extract_fields failed in frame %s: %s", frame_selector, exc)
            continue
        for item in raw:
            sel = str(item.get("selector") or "")
            key = (frame_selector, sel)
            if not sel or key in seen:
                continue
            seen.add(key)
            fields.append(
                FormField(
                    name=str(item.get("name") or ""),
                    label=str(item.get("label") or "")[:300],
                    field_type=str(item.get("field_type") or "text"),
                    required=bool(item.get("required")),
                    options=[str(o) for o in item.get("options") or []][:400],
                    current_value=str(item.get("current_value") or ""),
                    selector=sel,
                    frame_selector=frame_selector,
                    validation_error=str(item.get("validation_error") or ""),
                    tag=str(item.get("tag") or "input"),
                    placeholder=str(item.get("placeholder") or ""),
                    widget=str(item.get("widget") or ""),
                )
            )
    return fields


async def extract_file_inputs(page: Page) -> list[FileInput]:
    """All file inputs (including visually hidden ones behind 'Attach' buttons)."""
    out: list[FileInput] = []
    for frame_selector, frame in await _iter_frames(page):
        try:
            raw = await frame.evaluate(_FILE_INPUTS_JS)
        except Exception:
            continue
        for item in raw or []:
            out.append(
                FileInput(
                    selector=str(item.get("selector") or ""),
                    label=str(item.get("label") or ""),
                    frame_selector=frame_selector,
                    has_file=bool(item.get("has_file")),
                    accept=str(item.get("accept") or ""),
                    required=bool(item.get("required")),
                )
            )
    return [f for f in out if f.selector]


async def extract_page_text(page: Page, *, body_limit: int = 8000) -> str:
    try:
        title = await page.title()
    except Exception:
        title = ""
    try:
        body = await page.evaluate(
            """() => (document.body && (document.body.innerText || document.body.textContent) || '').trim()"""
        )
    except Exception:
        body = ""
    body = re.sub(r"\s+", " ", str(body))[:body_limit]
    return f"Title: {title}\n\n{body}"


_LIST_CLICKABLES_JS = (
    "(includeLinks) => {"
    + _JS_HELPERS
    + r"""
  const sel = includeLinks
    ? 'button, input[type="submit"], input[type="button"], [role="button"], a'
    : 'button, input[type="submit"], input[type="button"], [role="button"]';
  const nodes = Array.from(document.querySelectorAll(sel));
  return nodes.map((el, i) => {
    const text = clean(el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '');
    return {
      index: i,
      text: text.slice(0, 80),
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || '').toLowerCase(),
      href: el.tagName === 'A' ? (el.href || '') : '',
      target: el.getAttribute('target') || '',
      visible: isVisible(el),
      disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      in_form: !!el.closest('form'),
      in_chrome: !!el.closest('header, nav, footer, #onetrust-consent-sdk'),
    };
  }).filter(b => b.visible && b.text);
}
"""
)

CLICKABLE_SELECTOR = 'button, input[type="submit"], input[type="button"], [role="button"]'
CLICKABLE_SELECTOR_WITH_LINKS = CLICKABLE_SELECTOR + ", a"


async def list_clickables(frame: Frame, *, include_links: bool = False) -> list[dict[str, Any]]:
    try:
        raw = await frame.evaluate(_LIST_CLICKABLES_JS, include_links)
    except Exception:
        return []
    return list(raw or [])


async def find_buttons(page: Page) -> list[dict[str, str]]:
    return [
        {"text": str(b.get("text", "")), "selector": ""}
        for b in await list_clickables(page.main_frame)
    ]


def fields_to_json(fields: list[FormField]) -> str:
    return json.dumps([f.__dict__ for f in fields], ensure_ascii=False)
