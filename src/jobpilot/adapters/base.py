from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from patchright.async_api import Page

    from jobpilot.config_loader import Profile
    from jobpilot.db.models import Job
    from jobpilot.llm.router import LLMRouter
    from jobpilot.rag.store import AnswerBank
    from jobpilot.settings import Settings


@dataclass
class ApplyContext:
    job: Job
    profile: Profile
    resume_path: Path
    dry_run: bool
    llm: LLMRouter | None
    answer_bank: AnswerBank
    settings: Settings


@dataclass
class StepNote:
    """What an adapter's per-step hook did. ``block`` stops the run as needs_review with ``message``.

    ``form_step`` vouches that the page is an application step even with no fillable fields
    (e.g. an all-optional Workday step), so the loop fills nothing and advances instead of giving up.
    """

    message: str = ""
    block: bool = False
    kind: str = "login"
    form_step: bool = False


@dataclass
class ApplyResult:
    status: str
    answers: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    needs_review_items: list[dict[str, Any]] = field(default_factory=list)
    cover_letter: str = ""


class SiteAdapter(ABC):
    """Protocol for ATS and job-portal application flows."""

    name: str = "base"
    priority: int = 100

    @abstractmethod
    def detect(self, url: str) -> bool:
        """Return True when this adapter should handle the URL."""

    def detect_ats(self, url: str) -> str:
        """Return ATS identifier when detect matches, else empty string."""
        return self.name if self.detect(url) else ""

    def application_url(self, url: str) -> str:
        """Direct URL of the application form when the site has one (skips the Apply click)."""
        return url

    async def prepare(self, page: Page) -> None:
        """Optional site-specific step after load (e.g. open a modal)."""
        return None

    async def before_step(self, page: Page, ctx: ApplyContext) -> StepNote | None:
        """Optional hook run before each page is inspected (site-specific sign-in walls, choosers)."""
        return None

    @abstractmethod
    async def apply(self, page: Page, ctx: ApplyContext) -> ApplyResult:
        ...


class PatternSiteAdapter(SiteAdapter):
    """Adapter that matches URL substrings and uses the shared FormEngine loop."""

    name: str = "pattern"
    ats_name: str = ""
    url_patterns: tuple[str, ...] = ()
    priority: int = 50

    def detect(self, url: str) -> bool:
        lowered = url.lower()
        return any(pattern in lowered for pattern in self.url_patterns)

    def detect_ats(self, url: str) -> str:
        if self.detect(url):
            return self.ats_name or self.name
        return ""

    async def apply(self, page: Page, ctx: ApplyContext) -> ApplyResult:
        from jobpilot.adapters.apply_loop import run_form_apply_loop

        return await run_form_apply_loop(
            page, ctx, prepare=self.prepare, url=self.application_url(ctx.job.url), before_step=self.before_step
        )
