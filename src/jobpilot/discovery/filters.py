"""Cheap title/seniority/location relevance checks used before embedding or applying."""

from __future__ import annotations

import re
from functools import lru_cache

from rapidfuzz import fuzz

from jobpilot.config_loader import load_profile, load_search
from jobpilot.discovery.fit import AI_RE, OTHER_STACK_TITLE_RE, PY_RE
from jobpilot.geo import is_india, location_fit, title_names_foreign_place

TECH_TITLE_RE = re.compile(
    r"engineer|developer|\bsde\b|programmer|scientist|\bml\b|\bai\b|machine learning|backend|"
    r"back-end|full ?stack|python|platform|software|\bdata\b|devops|\bsre\b|llm|genai|"
    r"generative|research|applied",
    re.I,
)
NON_TECH_RE = re.compile(
    r"\b(sales|account executive|account manager|business development|recruit|talent|marketing|"
    r"legal|counsel|finance|accountant|payroll|designer|customer success|support specialist|"
    r"collection|campaign|hr\b|human resources|office|executive assistant|partner manager|"
    r"solutions consultant|sales engineer|pre-?sales|seller|industry executive|geotechnical|"
    r"manufacturing|mechanical|civil|electrical|field service|power generation|construction|"
    r"facilities|controls engineer|hardware quality|data center (?:development|equipment|modular)|"
    r"technical support|support engineer|salesforce developer|servicenow developer|boomi|sap\b|"
    r"layout|cad\b|physical design|rtl|analog|verification engineer|design engineer|"
    r"in test|sdet|qa engineer|quality assurance|test engineer|cyber detection)\b",
    re.I,
)
TOO_SENIOR_RE = re.compile(
    r"\b(staff|principal|director|vp|vice president|head of|distinguished|fellow|chief|"
    r"manager|management|architect|lead|senior staff|sr\.? staff)\b",
    re.I,
)
SENIOR_RE = re.compile(r"\b(senior|sr\.?|iii|level 3|l5)\b", re.I)
JUNIOR_ONLY_RE = re.compile(r"\b(intern|internship|trainee|apprentice)\b", re.I)


@lru_cache(maxsize=1)
def _targets() -> tuple[str, ...]:
    search = load_search()
    profile = load_profile()
    roles = [*search.keywords, *(profile.preferences or {}).get("preferred_roles", [])]
    return tuple(sorted({r.strip().lower() for r in roles if str(r).strip()}))


@lru_cache(maxsize=1)
def _years() -> float:
    try:
        mine = load_search().experience_years.get("mine")
        return float(mine if mine is not None else (load_profile().experience or {}).get("total_years") or 0)
    except (TypeError, ValueError):
        return 0.0


def my_years() -> float:
    return _years()


def stretch_years() -> float:
    try:
        return float(load_search().experience_years.get("stretch", 1))
    except (TypeError, ValueError):
        return 1.0


def clear_caches() -> None:
    _targets.cache_clear()
    _years.cache_clear()
    _focus.cache_clear()


def title_relevance(title: str) -> tuple[float, str]:
    """0..1 relevance of a job title to the target roles, plus a skip reason when 0."""
    t = (title or "").strip()
    if not t:
        return 0.5, ""
    if NON_TECH_RE.search(t):
        return 0.0, "non_tech_title"
    if not TECH_TITLE_RE.search(t):
        return 0.0, "non_tech_title"
    if OTHER_STACK_TITLE_RE.search(t) and not (AI_RE.search(t) or PY_RE.search(t)):
        return 0.0, "other_stack_title"
    years = _years()
    if years < 7 and TOO_SENIOR_RE.search(t):
        return 0.0, "too_senior"
    if years >= 2 and JUNIOR_ONLY_RE.search(t):
        return 0.0, "internship"
    best = max((fuzz.token_set_ratio(t.lower(), role) for role in _targets()), default=60) / 100.0
    if SENIOR_RE.search(t) and years < 4:
        best -= 0.1
    focus, boost = _focus()
    if focus is not None and focus.search(t):
        best += boost
    return max(0.05, min(1.0, best)), ""


@lru_cache(maxsize=1)
def _focus() -> tuple[re.Pattern[str] | None, float]:
    search = load_search()
    terms = [re.escape(str(k).strip()) for k in search.focus_keywords if str(k).strip()]
    if not terms:
        return None, 0.0
    return re.compile(r"(?<![a-z])(" + "|".join(terms) + r")(?![a-z])", re.I), float(search.focus_boost)


def board_prefilter(title: str, location: str) -> tuple[bool, str]:
    """Whether a board listing is worth storing at all."""
    if location_fit(location) < 0.6 or (not is_india(location) and title_names_foreign_place(title)):
        return False, "location"
    rel, reason = title_relevance(title)
    if rel <= 0:
        return False, reason
    return True, ""
