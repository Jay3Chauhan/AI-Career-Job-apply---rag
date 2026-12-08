---
name: debug-apply-adapter
description: Debug a failing JobPilot job application on a specific ATS or portal. Use when an apply run fails, a form field is not filled, a site layout changed, or the user asks to fix LinkedIn/Naukri/Greenhouse/Workday/generic apply behavior.
---

# Debug apply adapter

## Goal

Reproduce a failing application, capture evidence, then fix the smallest layer (widget → resolver synonym → adapter quirk → page_state heuristic). Prefer deterministic fixes over more LLM calls.

## Workflow

1. **Reproduce in dry-run**
   ```powershell
   uv run jobpilot apply --job-url "URL" --dry-run
   ```
   Or enqueue via dashboard Jobs → then Apply limit 1.

2. **Collect evidence**
   - Latest files in `data/screenshots/`
   - Application row `steps` / `error` / `answers` in SQLite or dashboard Applications detail
   - Note URL host → which adapter `get_adapter(url)` selected (`adapters/registry.py`)

3. **Classify the failure**
   - Wrong `PageState` → edit `engine/page_state.py` heuristics
   - Field not detected → improve `browser/dom_extract.py` (iframe/shadow/label)
   - Field detected, wrong value → `engine/resolver.py` synonyms or `config/answers.yaml` / AnswerBank
   - Control not fillable (React select, etc.) → `browser/widgets.py`
   - Site-specific navigation (Easy Apply modal, Workday “Apply Manually”) → adapter under `adapters/ats/` or `adapters/portals/`
   - Email OTP → `accounts/email_watcher.py` / `accounts/verify.py`

4. **Capture a DOM fixture (optional but valuable)**
   - Use browser tools or a short Patchright script to dump `input,select,textarea` with labels into `tests/fixtures/<site>.json`
   - Keep PII out of fixtures; redact values

5. **Implement the fix**
   - Keep adapters thin; do not duplicate FormEngine logic
   - Add/adjust PROFILE_SYNONYMS rather than hardcoding company-specific profile fields
   - If confidence is inherently low, route to review queue instead of guessing

6. **Verify**
   ```powershell
   uv run jobpilot apply --job-url "URL" --dry-run
   ```
   Confirm screenshots show filled fields and status is `dry_run_filled` or a clear `needs_review` with a useful question.

## Adapter checklist

- `detect(url)` regex/host accurate and registered before `generic`
- `prepare(page)` clicks Apply / expands drawer once
- Works with iframes (Greenhouse embeds)
- Respects `dry_run` (no final submit)
- Saves step screenshots via FormEngine

## Do not

- Add paid captcha solvers
- Bypass SMS OTP automatically
- Raise LinkedIn/Naukri daily caps without user request
- Call browser-use / multi-step LLM agents except as last resort on `generic` with a hard call budget
