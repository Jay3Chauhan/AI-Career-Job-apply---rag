from __future__ import annotations

import asyncio
from datetime import date, timedelta
from pathlib import Path

import pytest

from jobpilot.browser.dom_extract import FormField, extract_fields
from jobpilot.config_loader import Profile
from jobpilot.engine.resolver import SKIP, Facts, _apply_rule

FIXTURES = Path(__file__).parent / "fixtures"


async def _on_fixture(fixture: str, fn):
    from patchright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, channel="chrome")
        try:
            page = await browser.new_page()
            await page.route("**/*", lambda route: route.abort())
            await page.set_content((FIXTURES / fixture).read_text(encoding="utf-8"), wait_until="domcontentloaded")
            return await fn(page)
        finally:
            await browser.close()


def _run(fixture: str, fn):
    try:
        return asyncio.run(_on_fixture(fixture, fn))
    except Exception as exc:
        if "Executable" in str(exc) or "browser" in str(exc).lower() and "launch" in str(exc).lower():
            pytest.skip(f"browser unavailable: {exc}")
        raise


def _by_label(fields: list[FormField]) -> dict[str, FormField]:
    return {f.label: f for f in fields}


def test_workday_honeypot_is_never_a_field():
    fields = _run("workday_create_account.html", extract_fields)
    labels = [f.label.lower() for f in fields]
    assert not any("robots" in x for x in labels), labels
    assert not any("beecatcher" in f.selector for f in fields)
    assert "email address" in labels


def test_workday_saved_draft_resume_counts_as_uploaded():
    from jobpilot.browser.dom_extract import extract_file_inputs

    files = _run("workday_my_experience_uploaded.html", extract_file_inputs)
    assert len(files) == 1 and files[0].has_file


def test_workday_controls_are_extracted():
    fields = _by_label(_run("workday_my_information.html", extract_fields))
    assert fields["How Did You Hear About Us?"].widget == "wd_prompt"
    assert fields["How Did You Hear About Us?"].required
    assert fields["How Did You Hear About Us?"].current_value == ""
    # an already-picked prompt chip counts as filled
    assert fields["Country Phone Code"].current_value == "India (+91)"
    phone = fields["Phone Device Type"]
    assert (phone.widget, phone.field_type, phone.required, phone.current_value) == ("listbox_button", "combobox", True, "")
    assert fields["Country"].current_value == "India"
    q = next(f for f in fields.values() if f.label.startswith("Are you NOW legally authorized"))
    assert (q.widget, q.required, q.current_value) == ("listbox_button", True, "")
    saved = fields["Do you now, or will you in the future, require sponsorship for an employment visa?"]
    assert (saved.required, saved.current_value) == (True, "No")
    assert "No" not in fields
    assert not any(f.selector.startswith("input") and not f.label for f in fields.values())
    assert {"Date (month)", "Date (day)", "Date (year)"} <= set(fields)
    assert not any("robots" in label.lower() for label in fields)


def test_workday_listbox_and_prompt_fill():
    from jobpilot.browser.widgets import fill_field, probe_listbox_options

    async def scenario(page):
        fields = _by_label(await extract_fields(page))
        options = await probe_listbox_options(page, fields["Phone Device Type"])
        ok_phone = await fill_field(page, fields["Phone Device Type"], "Mobile")
        # resolver fallback text that matches nothing: must browse categories and still pick a real option
        ok_source = await fill_field(page, fields["How Did You Hear About Us?"], "Company careers page")
        after = _by_label(await extract_fields(page))
        return options, ok_phone, ok_source, after

    options, ok_phone, ok_source, after = _run("workday_my_information.html", scenario)
    assert options == ["Landline", "Mobile", "Fax"]
    assert ok_phone and after["Phone Device Type"].current_value == "Mobile"
    assert ok_source and after["How Did You Hear About Us?"].current_value == "Company Website"


def test_workday_prompt_descends_into_category():
    from jobpilot.browser.widgets import fill_field

    async def scenario(page):
        f = _by_label(await extract_fields(page))["How Did You Hear About Us?"]
        ok = await fill_field(page, f, "LinkedIn")
        return ok, _by_label(await extract_fields(page))["How Did You Hear About Us?"].current_value

    ok, value = _run("workday_my_information.html", scenario)
    assert ok and value == "LinkedIn"


def _rule(label: str, field_type: str = "text", options: list[str] | None = None, screening: dict | None = None):
    field = FormField(label=label, field_type=field_type, options=options or [], selector="#x")
    profile = Profile(personal={"phone": "8849782280"}, screening=screening or {})
    return _apply_rule(field, Facts(profile, {"company": "Mastercard", "location": "Pune"}))


def test_workday_conflict_of_interest_questions_are_never_guessed():
    declared = {"relatives_at_company": False, "government_official": False}
    yn = ["Yes", "No"]
    # Mastercard "Application Questions 2 of 2" wording
    q_role = "In your current role, do you engage with Mastercard employees to negotiate, influence and/or sign commercial contracts or agreements?"
    q_rel_contracts = "Are you related to anyone who has the authority to influence and/or sign commercial contracts or government contracts with Mastercard?"
    q_gov = "Are you or were you recently (in the last six months) an employee of a government office or agency that has oversight over Mastercard?"
    q_rel_gov = "Are you related to anyone who is an employee of a government office or agency that has oversight over Mastercard?"
    q_close = "Do you have a close personal relationship with a current Mastercard employee?"
    assert _rule(q_role, "combobox", yn, declared) == ("conflict_of_interest", "")
    assert _rule(q_rel_contracts, "combobox", yn, declared) == ("conflict_of_interest", "")
    assert _rule(q_gov, "combobox", yn, declared) == ("gov_official", "No")
    assert _rule(q_rel_gov, "combobox", yn, declared) == ("gov_official", "No")
    assert _rule(q_close, "combobox", yn, declared) == ("relatives", "No")
    assert _rule(q_role, "combobox", yn, {**declared, "conflict_of_interest": False}) == ("conflict_of_interest", "No")
    # HP wording (labels arrive cut at ~300 characters)
    hp1 = ("Conflict of Interest Question 1: HP Policy prohibits employees from engaging in activities that pose a conflict(s) of "
           "interest for HP such as: - Outside employment with or receiving compensation from a customer")
    hp2 = ("Conflict of Interest Question 2: Certain Legal and ethical restrictions may apply with respect to relationships with "
           "government officials. In order to avoid even the appearance of a conflict of interest, please advise: Whether you have "
           "served or are serving in a government or public body that has re")
    hp_fed = "1. Within the past 5 years, have you been employed by the federal or any state or local government or public institution"
    assert _rule(hp1, "combobox", yn, declared) == ("conflict_of_interest", "")
    assert _rule(hp2, "combobox", yn, declared) == ("gov_official", "No")
    assert _rule(hp_fed, "combobox", yn, declared) == ("gov_official", "No")
    export = "In order to comply with the U.S. Export Control regulations, HP must conduct specific, pre-interview screenings of candidates"
    assert _rule(export, "combobox", yn, declared) == ("export_control", "")
    # ordinary former-employer question still goes to the employment-history rule
    assert _rule("Have you previously been employed by Mastercard?", "radio", yn, {"previously_employed_at": []})[0] == "previous_employee"


class _NoBank:
    def find_best(self, *_a, **_k):
        return None


def test_saved_draft_answers_are_rechecked():
    from jobpilot.engine.resolver import resolve_fields

    profile = Profile(personal={"phone": "1"}, compensation={"expected_ctc_lpa": 10, "currency": "INR"}, screening={"government_official": False})
    q_role = FormField(
        label="In your current role, do you engage with Mastercard employees to negotiate, influence and/or sign commercial contracts?",
        field_type="combobox", options=["Yes", "No"], selector="#q1", required=True, current_value="No",
    )
    q_gov = FormField(
        label="Are you related to anyone who is an employee of a government office or agency that has oversight over Mastercard?",
        field_type="combobox", options=["Yes", "No"], selector="#q2", required=True, current_value="No",
    )
    salary = FormField(label="What is your minimum annual salary requirement?", field_type="textarea", selector="#q3", current_value="10")
    out = resolve_fields([q_role, q_gov, salary], profile, _NoBank(), {"company": "Mastercard"}, llm=None)
    # an older run's guess on an undeclared personal fact is not trusted
    assert [r["field"].selector for r in out["review"]] == ["#q1"]
    # declared facts stay as they are
    assert "#q2" not in out["filled"]
    # "10" alone would read as ₹10
    assert "LPA" in out["filled"]["#q3"]["value"]


def test_workday_split_dates():
    profile = Profile(
        personal={"phone": "1"},
        experience={"current_start": "2024-01"},
        education={"graduation_year": 2024},
        compensation={"notice_period_days": 30},
    )
    facts = Facts(profile, {"company": "HP"})

    def ask(label: str, selector: str) -> tuple[str, str] | None:
        return _apply_rule(FormField(label=label, field_type="text", selector=selector), facts)

    assert ask("From (month)", "#workExperience-22--startDate-dateSectionMonth-input") == ("history_date", "01")
    assert ask("From (year)", "#workExperience-22--startDate-dateSectionYear-input") == ("history_date", "2024")
    # current job: "I currently work here" removes the end date, never invent one
    assert ask("To (month)", "#workExperience-22--endDate-dateSectionMonth-input") == ("history_date", SKIP)
    assert ask("To (year)", "#education-23--lastYearAttended-dateSectionYear-input") == ("history_date", "2024")
    assert ask("From (year)", "#education-23--firstYearAttended-dateSectionYear-input") == ("history_date", "")
    start = date.today() + timedelta(days=30)
    assert ask("When are you available to start? (month)", "#q-dateSectionMonth-input") == ("start_date", f"{start.month:02d}")
    assert ask("When are you available to start? (day)", "#q-dateSectionDay-input") == ("start_date", f"{start.day:02d}")
    assert ask("When are you available to start? (year)", "#q-dateSectionYear-input") == ("start_date", str(start.year))


def test_workday_rules():
    assert _rule("Phone Device Type", "combobox", ["Landline", "Mobile", "Fax"])[1] == "Mobile"
    assert _rule("What is your minimum annual salary requirement?", "textarea")[0] == "expected_ctc"
    assert _rule("What is your desired salary?", "textarea")[0] == "expected_ctc"
    today = date.today()
    assert _rule("Date (month)")[1] == f"{today.month:02d}"
    assert _rule("Date (year)")[1] == str(today.year)
