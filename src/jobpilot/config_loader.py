from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from jobpilot.settings import get_settings


class Profile(BaseModel):
    personal: dict[str, Any] = Field(default_factory=dict)
    compensation: dict[str, Any] = Field(default_factory=dict)
    experience: dict[str, Any] = Field(default_factory=dict)
    education: dict[str, Any] = Field(default_factory=dict)
    work_authorization: dict[str, Any] = Field(default_factory=dict)
    preferences: dict[str, Any] = Field(default_factory=dict)
    diversity: dict[str, Any] = Field(default_factory=dict)
    screening: dict[str, Any] = Field(default_factory=dict)
    files: dict[str, Any] = Field(default_factory=dict)

    def flat_map(self) -> dict[str, str]:
        """Flatten nested profile into string values for form filling."""
        out: dict[str, str] = {}

        def walk(prefix: str, node: Any) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    walk(f"{prefix}.{k}" if prefix else k, v)
            elif isinstance(node, list):
                out[prefix] = ", ".join(str(x) for x in node)
            elif node is None:
                out[prefix] = ""
            else:
                out[prefix] = str(node)

        walk("", self.model_dump())
        # Convenient aliases for common form labels
        p = self.personal
        c = self.compensation
        e = self.experience
        aliases = {
            "full_name": p.get("full_name", ""),
            "first_name": p.get("first_name", ""),
            "last_name": p.get("last_name", ""),
            "email": p.get("email", ""),
            "phone": p.get("phone", ""),
            "mobile": p.get("phone", ""),
            "city": p.get("city", ""),
            "location": p.get("city", ""),
            "country": p.get("country", ""),
            "linkedin": p.get("linkedin_url", ""),
            "github": p.get("github_url", ""),
            "website": p.get("website", "") or p.get("portfolio_url", ""),
            "current_ctc": str(c.get("current_ctc_lpa", "")),
            "expected_ctc": str(c.get("expected_ctc_lpa", "")),
            "notice_period": str(c.get("notice_period_days", "")),
            "total_experience": str(e.get("total_years", "")),
            "current_title": e.get("current_title", ""),
            "current_company": e.get("current_company", ""),
        }
        for k, v in aliases.items():
            out[k] = "" if v is None else str(v)
        return out


class AnswerItem(BaseModel):
    question: str
    answer: str
    tags: list[str] = Field(default_factory=list)


class AnswersConfig(BaseModel):
    answers: list[AnswerItem] = Field(default_factory=list)


class SearchConfig(BaseModel):
    keywords: list[str] = Field(default_factory=list)
    board_queries: list[str] = Field(default_factory=list)
    focus_keywords: list[str] = Field(default_factory=list)
    focus_boost: float = 0.1
    locations: list[str] = Field(default_factory=list)
    experience_years: dict[str, float] = Field(default_factory=dict)
    exclude_companies: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    match_threshold: float = 0.55
    borderline_band: float = 0.10
    portals: dict[str, Any] = Field(default_factory=dict)
    ats_discovery: dict[str, bool] = Field(default_factory=dict)
    working_hours: dict[str, Any] = Field(default_factory=dict)
    pacing: dict[str, Any] = Field(default_factory=dict)
    cover_letter: dict[str, Any] = Field(default_factory=dict)


class CompaniesConfig(BaseModel):
    companies: list[dict[str, Any]] = Field(default_factory=list)


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in {path}")
    return data


def load_profile(path: Path | None = None) -> Profile:
    settings = get_settings()
    return Profile.model_validate(_load_yaml(path or settings.config_dir / "profile.yaml"))


def load_answers(path: Path | None = None) -> AnswersConfig:
    settings = get_settings()
    return AnswersConfig.model_validate(_load_yaml(path or settings.config_dir / "answers.yaml"))


def load_search(path: Path | None = None) -> SearchConfig:
    settings = get_settings()
    return SearchConfig.model_validate(_load_yaml(path or settings.config_dir / "search.yaml"))


def load_companies(path: Path | None = None) -> CompaniesConfig:
    settings = get_settings()
    return CompaniesConfig.model_validate(
        _load_yaml(path or settings.config_dir / "companies.yaml")
    )


def load_cover_letter_template(path: Path | None = None) -> str:
    settings = get_settings()
    p = path or settings.config_dir / "cover_letter.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def load_manual_urls(path: Path | None = None) -> list[str]:
    settings = get_settings()
    p = path or settings.config_dir / "urls.txt"
    if not p.exists():
        return []
    urls: list[str] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            urls.append(line)
    return urls


def render_answer_template(answer: str, profile: Profile) -> str:
    """Replace {{path.to.value}} tokens from the profile."""
    flat = profile.flat_map()
    result = answer
    for key, value in flat.items():
        result = result.replace("{{" + key + "}}", value)
        # also support dotted keys as written in yaml templates
        result = result.replace("{{" + key.replace(".", ".") + "}}", value)
    # nested style used in answers.yaml e.g. {{compensation.current_ctc_lpa}}
    dump = profile.model_dump()
    import re

    def repl(match: re.Match[str]) -> str:
        path = match.group(1).strip()
        node: Any = dump
        for part in path.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return match.group(0)
        return "" if node is None else str(node)

    return re.sub(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}", repl, result)
