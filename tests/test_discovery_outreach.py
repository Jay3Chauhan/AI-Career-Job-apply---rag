from __future__ import annotations

import pytest

from jobpilot.browser.dom_extract import FormField
from jobpilot.config_loader import Profile
from jobpilot.discovery.ats_apis import _india_facet
from jobpilot.discovery.portal_search import clean_title, company_from_url
from jobpilot.engine.resolver import resolve_fields
from jobpilot.outreach import mailto, people_search_links


@pytest.mark.parametrize(
    ("url", "company"),
    [
        ("https://usijobs.deloitte.com/en_US/careersUSI/JobDetail/Software-Engineer/312345", "Deloitte"),
        ("https://ibegin.tcs.com/iBegin/jobs/123", "TCS"),
        ("https://job-boards.greenhouse.io/rubrik/jobs/8405589", "Rubrik"),
        ("https://jobs.lever.co/saviynt/abc-123", "Saviynt"),
    ],
)
def test_company_from_url(url: str, company: str):
    assert company_from_url(url).lower() == company.lower()


def test_clean_title_strips_share_prefix_company_and_location():
    title = "Check out this job at Deloitte, Software Engineer - Performance Engineer - Hyderabad"
    assert clean_title(title, "Deloitte", "Hyderabad") == "Software Engineer - Performance Engineer"
    assert clean_title("Backend Engineer | Okta Careers", "Okta") == "Backend Engineer"


def test_india_facet_found_in_nested_tree():
    facets = [
        {"facetParameter": "jobFamilyGroup", "values": [{"descriptor": "Engineering", "id": "e1"}]},
        {
            "facetParameter": "locationMainGroup",
            "values": [
                {
                    "facetParameter": "locationCountry",
                    "values": [{"descriptor": "United States", "id": "us"}, {"descriptor": "India", "id": "in1"}],
                }
            ],
        },
    ]
    assert _india_facet(facets) == {"locationCountry": ["in1"]}
    assert _india_facet([{"facetParameter": "jobFamilyGroup", "values": [{"descriptor": "India", "id": "x"}]}]) == {}


def test_outreach_links_never_contain_guessed_contacts():
    links = people_search_links("NVIDIA", "Senior GenAI Engineer")
    assert len(links) == 4
    assert all(link["url"].startswith(("https://www.linkedin.com/search/", "https://www.google.com/search")) for link in links)
    assert "AI+engineer" in links[1]["url"]
    assert mailto("Hi there", "a&b").startswith("mailto:?subject=Hi%20there&body=a%26b")


class _NoBank:
    def find_best(self, *_args, **_kwargs):
        return None


class _ExplodingLLM:
    def chat(self, *_args, **_kwargs):
        raise AssertionError("personal facts must never be guessed by the LLM")


def test_personal_facts_missing_from_profile_go_to_review():
    field = FormField(label="Do you hold an Indian Passport?", field_type="radio", options=["Yes", "No"], selector="#pp", required=True)
    out = resolve_fields([field], Profile(), _NoBank(), {"company": "Deloitte"}, llm=_ExplodingLLM())  # type: ignore[arg-type]
    assert not out["filled"]
    assert [r["label"] for r in out["review"]] == ["Do you hold an Indian Passport?"]


def test_declared_passport_answer_is_used():
    field = FormField(label="Do you hold an Indian Passport?", field_type="radio", options=["Yes", "No"], selector="#pp", required=True)
    profile = Profile(screening={"has_passport": True})
    out = resolve_fields([field], profile, _NoBank(), {"company": "Deloitte"}, llm=_ExplodingLLM())  # type: ignore[arg-type]
    assert out["filled"]["#pp"]["value"] == "Yes"
