from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from jobpilot.adapters.ats.greenhouse import GreenhouseAdapter
from jobpilot.browser.dom_extract import FormField, extract_fields
from jobpilot.browser.widgets import choose_option
from jobpilot.config_loader import Profile
from jobpilot.engine.resolver import SKIP, Facts, _apply_rule, _fit_to_field

FIXTURES = Path(__file__).parent / "fixtures"

PROFILE = Profile(
    personal={"full_name": "Jay Chauhan", "city": "Surat", "state": "Gujarat", "country": "India"},
    experience={"current_title": "Software Engineer", "current_start": "2024-01", "total_years": 3},
    work_authorization={"authorized_to_work_in_india": True, "needs_visa_sponsorship": False},
    screening={
        "relatives_at_company": False,
        "outside_business_activities": False,
        "previously_employed_at": ["Arhamshare Private Limited"],
        "was_referred": False,
    },
)


def _rule(label: str, field_type: str = "text", options: list[str] | None = None, company: str = "Okta") -> tuple[str, str] | None:
    field = FormField(label=label, field_type=field_type, options=options or [], selector="#x")
    return _apply_rule(field, Facts(PROFILE, {"company": company, "location": "Bengaluru, India"}))


def test_choose_option_prefers_whole_word_match():
    assert choose_option("India", ["British Indian Ocean Territory +246", "India +91"]) == "India +91"
    assert choose_option("No", ["Yes", "No"]) == "No"
    assert choose_option("Male", ["Female", "Male", "Decline"]) == "Male"
    assert choose_option("Bachelor of Technology", ["Master's Degree", "PhD"]) is None


def test_long_searchable_list_passes_value_through():
    options = [f"University {i}" for i in range(400)]
    field = FormField(label="School", field_type="combobox", options=options)
    assert _fit_to_field("Gujarat Technological University", field) == "Gujarat Technological University"


def test_school_falls_back_to_other():
    field = FormField(label="School", field_type="combobox", options=["0 - Other", "Aalto University"])
    assert _fit_to_field("Gujarat Technological University", field) == "0 - Other"


def test_screening_rules_use_declared_answers():
    assert _rule("Have you been employed by Okta, Inc. or any of its subsidiaries in the past?")[1] == "No"
    assert _rule("Have you previously worked at Arhamshare?", company="Arhamshare Private Limited")[1] == "Yes"
    assert _rule("Do you have any family members / relatives at Okta?")[1] == "No"
    assert _rule("Do you have any outside business activity(ies) (advisory, consulting, or board roles)?")[1] == "No"
    assert _rule("To your knowledge, were you referred to this position by a senior leader?", "combobox")[1] == "No"


def test_employment_history_rules():
    assert _rule("Start date month", "combobox")[1] == "January"
    assert _rule("Start date year")[1] == "2024"
    assert _rule("End date year")[1] == SKIP
    assert _rule("Current role", "checkbox")[1] == "Yes"
    assert _rule("What is your current country of residence?", "combobox")[1] == "India"


def test_greenhouse_uses_embed_form():
    url = GreenhouseAdapter().application_url("https://job-boards.greenhouse.io/rubrik/jobs/8405589")
    assert url == "https://job-boards.greenhouse.io/embed/job_app?for=rubrik&token=8405589"
    assert GreenhouseAdapter().application_url("https://www.okta.com/x?gh_jid=1") == "https://www.okta.com/x?gh_jid=1"


async def _on_fixture(fixture: str, fn):
    from patchright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, channel="chrome")
        try:
            page = await browser.new_page()
            html = (FIXTURES / fixture).read_text(encoding="utf-8")
            await page.route("**/*", lambda route: route.abort())  # offline: no external CSS/JS
            await page.set_content(html, wait_until="domcontentloaded")
            return await fn(page)
        finally:
            await browser.close()


async def _extract(fixture: str) -> list[FormField]:
    return await _on_fixture(fixture, extract_fields)


@pytest.mark.parametrize("fixture", ["greenhouse_gitlab.html", "lever_saviynt.html", "ashby_sarvam.html"])
def test_resume_file_input_detected(fixture: str):
    from jobpilot.browser.dom_extract import extract_file_inputs
    from jobpilot.engine.form_engine import _RESUME_RE

    try:
        inputs = asyncio.run(_on_fixture(fixture, extract_file_inputs))
    except Exception as exc:  # no Chrome available
        pytest.skip(f"browser unavailable: {exc}")
    labels = [fi.label for fi in inputs]
    assert any(_RESUME_RE.search(label or "") for label in labels), labels
    assert not any((label or "").strip().lower() in ("attach", "attach attach", "upload") for label in labels), labels


@pytest.mark.parametrize(
    ("title", "location", "keep"),
    [
        ("Software Engineer", "Bengaluru, India", True),
        ("Software Engineer", "Remote - India", True),
        ("Software Engineer - Pipelines", "Remote, Global", True),
        ("Backend Engineer", "Remote", True),
        ("AI Support Engineer - Toronto (Weekend Shift)", "Ontario - Remote", False),
        ("Software Engineer", "Remote, Americas", False),
        ("Software Engineer", "San Francisco, CA", False),
        ("Software Engineer, London", "Remote", False),
    ],
)
def test_board_prefilter_location(title: str, location: str, keep: bool):
    from jobpilot.discovery.filters import board_prefilter

    _, reason = board_prefilter(title, location)
    assert (reason != "location") is keep


def test_lives_in_rule():
    yn = ["Yes", "No"]
    assert _rule("Are you currently living in Hyderabad?", "radio", yn) == ("lives_in", "No")
    assert _rule("Do you currently reside in Surat?", "radio", yn) == ("lives_in", "Yes")
    assert _rule("If not, will you be comfortable relocating to Hyderabad?", "radio", yn)[0] == "relocate"


def test_lever_radio_group_label():
    try:
        fields = asyncio.run(_extract("lever_zeta.html"))
    except Exception as exc:  # no Chrome available
        pytest.skip(f"browser unavailable: {exc}")
    radios = [f for f in fields if f.field_type == "radio"]
    labels = [f.label for f in radios]
    assert any("currently living in Hyderabad" in label for label in labels), labels
    assert not any(label.strip() in ("Yes", "No") for label in labels), labels


@pytest.mark.parametrize("fixture", ["greenhouse_gitlab.html", "lever_saviynt.html"])
def test_fixture_extraction(fixture: str):
    try:
        fields = asyncio.run(_extract(fixture))
    except Exception as exc:  # no Chrome available
        pytest.skip(f"browser unavailable: {exc}")
    labels = [f.label for f in fields]
    assert fields, "no fields extracted"
    # react-select hidden "required" proxies must not be counted as fields
    assert not any(f.field_type == "input" and "nth-of-type" in f.selector for f in fields)
    # labels never leak typeahead helper text
    assert not any("No location found" in label for label in labels)
