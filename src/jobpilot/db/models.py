from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from sqlalchemy import Column, JSON, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, Enum):
    discovered = "discovered"
    scored = "scored"
    queued = "queued"
    applying = "applying"
    ready = "ready"  # filled in dry-run; ready for a live submit
    applied = "applied"
    skipped = "skipped"
    failed = "failed"
    needs_review = "needs_review"
    already_applied = "already_applied"
    closed = "closed"


class ApplicationStatus(str, Enum):
    pending = "pending"
    in_progress = "in_progress"
    submitted = "submitted"
    dry_run_filled = "dry_run_filled"
    needs_review = "needs_review"
    failed = "failed"
    skipped = "skipped"


class ReviewKind(str, Enum):
    low_confidence = "low_confidence"
    captcha = "captcha"
    login = "login"
    otp_sms = "otp_sms"
    unknown_question = "unknown_question"
    blocked = "blocked"
    other = "other"


class Job(SQLModel, table=True):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("url", name="uq_jobs_url"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    title: str = ""
    company: str = ""
    location: str = ""
    url: str
    source: str = "manual"  # linkedin, naukri, greenhouse, lever, ashby, manual, ...
    ats: str = ""
    description: str = Field(default="", sa_column=Column(Text))
    match_score: float = 0.0
    status: str = JobStatus.discovered.value
    raw: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Application(SQLModel, table=True):
    __tablename__ = "applications"

    id: Optional[int] = Field(default=None, primary_key=True)
    job_id: int = Field(index=True)
    status: str = ApplicationStatus.pending.value
    dry_run: bool = True
    answers: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    steps: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON))
    error: str = ""
    cover_letter: str = Field(default="", sa_column=Column(Text))
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class Account(SQLModel, table=True):
    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("site", "email", name="uq_account_site_email"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    site: str
    email: str
    password_variant: str = "base"  # base | plus_bang | plus_hash
    status: str = "active"  # active | locked | pending_verify | failed
    notes: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    last_used_at: Optional[datetime] = None


class AnswerBankEntry(SQLModel, table=True):
    __tablename__ = "answer_bank"

    id: Optional[int] = Field(default=None, primary_key=True)
    question: str
    answer: str = Field(sa_column=Column(Text))
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    source: str = "config"  # config | learned | manual
    embedding: Optional[list[float]] = Field(default=None, sa_column=Column(JSON))
    use_count: int = 0
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AtsMemory(SQLModel, table=True):
    __tablename__ = "ats_memory"

    id: Optional[int] = Field(default=None, primary_key=True)
    ats: str = Field(index=True)
    key: str
    value: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    confidence: float = 0.5
    hits: int = 0
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class ReviewItem(SQLModel, table=True):
    __tablename__ = "review_queue"

    id: Optional[int] = Field(default=None, primary_key=True)
    job_id: Optional[int] = Field(default=None, index=True)
    application_id: Optional[int] = Field(default=None, index=True)
    kind: str = ReviewKind.other.value
    question: str = ""
    context: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    suggested_answer: str = ""
    resolved_answer: str = ""
    status: str = "open"  # open | resolved | dismissed
    created_at: datetime = Field(default_factory=utcnow)
    resolved_at: Optional[datetime] = None


class LlmUsage(SQLModel, table=True):
    __tablename__ = "llm_usage"

    id: Optional[int] = Field(default=None, primary_key=True)
    provider: str
    model: str
    purpose: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    success: bool = True
    error: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class TaskRun(SQLModel, table=True):
    __tablename__ = "task_runs"

    id: Optional[int] = Field(default=None, primary_key=True)
    kind: str = Field(index=True)  # discover | match | apply | apply_one
    title: str = ""
    status: str = Field(default="running", index=True)  # running | success | failed | cancelled
    progress_current: int = 0
    progress_total: int = 0
    progress_label: str = ""
    summary: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    error: str = Field(default="", sa_column=Column(Text))
    pid: int = 0
    cancel_requested: bool = False
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: Optional[datetime] = None


class ActivityLog(SQLModel, table=True):
    __tablename__ = "activity_log"

    id: Optional[int] = Field(default=None, primary_key=True)
    task_id: Optional[int] = Field(default=None, index=True)
    job_id: Optional[int] = Field(default=None, index=True)
    level: str = "info"  # info | ok | warn | error
    message: str = Field(default="", sa_column=Column(Text))
    created_at: datetime = Field(default_factory=utcnow, index=True)


class DocumentChunk(SQLModel, table=True):
    __tablename__ = "document_chunks"

    id: Optional[int] = Field(default=None, primary_key=True)
    source: str  # resume | portfolio
    chunk_index: int = 0
    text: str = Field(sa_column=Column(Text))
    embedding: list[float] = Field(default_factory=list, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=utcnow)
