from __future__ import annotations

import pytest

from jobpilot.discovery.fit import experience_fit, stack_fit, years_required


@pytest.mark.parametrize(
    ("text", "low", "high"),
    [
        ("Requirements: 1-3 years of experience in Python.", 1, 3),
        ("Experience: 3 to 5 Years", 3, 5),
        ("You have 2+ years of hands-on experience building APIs.", 2, None),
        ("Minimum of 4 years of professional experience", 4, None),
        ("Five or more years of experience in software development", 5, None),
        ("&lt;li&gt;3–5 yrs experience with FastAPI&lt;/li&gt;", 3, 5),
        # real phrasings seen on NVIDIA, Sarvam, Intel and Bosch postings
        ("What we need to see: 5+ Years of experience with Bachelor’s, Master’s or PhD", 5, None),
        ("WHAT WE'RE LOOKING FOR - 3+ years building production backend systems", 3, None),
        ("Experience\n3–6 years in application security", 3, 6),
        ("Minimum Qualifications: BE +10 years / M.Tech +8 years in Computer Science", 10, None),
        ("B.E/B.Tech in CS/IS/AI&ML 5+ years", 5, None),
        ("Bachelor's degree and 2+ years of experience in Python", 2, None),
        # the overall bar decides, not the narrower sub-skill
        ("5+ years of software engineering experience, including 2+ years of experience with LLMs.", 5, None),
    ],
)
def test_years_required(text, low, high):
    asked = years_required(text)
    assert (asked.low, asked.high) == (low, high)


@pytest.mark.parametrize(
    "text",
    [
        "Bachelor's degree (4 years) in Computer Science.",
        "We are a 25 years old company with offices in Bengaluru.",
        "Join us for a 2 year contract. Strong Python skills.",
        "A company with 20+ years of history in payments.",
        "We grew 3x within 2 years.",
        "Experience with Python and FastAPI.",
    ],
)
def test_years_ignores_non_experience_numbers(text):
    assert years_required(text).low is None


def test_preferred_years_do_not_override_required():
    text = "<ul><li>2+ years of experience with Python</li><li>7+ years of experience preferred</li></ul>"
    assert years_required(text).low == 2


@pytest.mark.parametrize(
    ("text", "keep", "factor"),
    [
        ("1-3 years of experience", True, 1.0),
        ("3-5 years of experience", True, 1.0),
        ("2-4 years of experience", True, 1.0),
        ("3+ years of experience", True, 1.0),
        ("4+ years of experience", True, 0.9),
        ("0-2 years of experience", True, 0.95),
        ("5+ years of experience", False, 0.0),
        ("6-8 years of experience", False, 0.0),
        ("0-1 years of experience", False, 0.0),
        ("No years mentioned here", True, 1.0),
    ],
)
def test_experience_fit_for_three_years(text, keep, factor):
    f, _note, skip = experience_fit(text, 3)
    assert (not skip) is keep
    assert f == factor


def test_stack_fit():
    assert stack_fit("Senior Software Engineer - Backend (Java)", "")[2]
    assert stack_fit("Generative AI Engineer", "Python, LangChain, RAG")[0] == 1.0
    assert stack_fit("Python Developer", "")[0] >= 0.9
    java = "Spring Boot microservices in Java. Hibernate, Java 17, Spring."
    assert "Java" in stack_fit("Software Engineer", java)[2]
    py = "Build FastAPI services in Python with LLM and RAG pipelines."
    score, note, skip = stack_fit("Software Engineer", py)
    assert not skip and score >= 0.8 and "FastAPI" in note
    # AI title is kept even if the stack also names Java
    assert not stack_fit("AI Engineer (Java/Python)", java)[2]
