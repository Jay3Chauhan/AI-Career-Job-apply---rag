"""Task runs + activity log shared by the CLI, scheduler, and dashboard.

Long operations call ``task(...)`` and then ``log``/``progress`` from anywhere
below it; the current task id travels via a context variable, so deep code
(form engine, discovery) does not need it passed explicitly.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from typing import Any

from sqlmodel import select

from jobpilot.db.models import ActivityLog, TaskRun, utcnow
from jobpilot.db.session import get_session, init_db

logger = logging.getLogger(__name__)

_current_task: ContextVar[int | None] = ContextVar("jobpilot_task_id", default=None)
_current_job: ContextVar[int | None] = ContextVar("jobpilot_job_id", default=None)

TERMINAL = ("success", "failed", "cancelled")


class TaskCancelled(Exception):
    pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def current_task_id() -> int | None:
    return _current_task.get()


def log(message: str, level: str = "info", *, job_id: int | None = None) -> None:
    """Append a line to the activity feed (and the Python log)."""
    py_level = {"error": logging.ERROR, "warn": logging.WARNING}.get(level, logging.INFO)
    logger.log(py_level, message)
    try:
        with get_session() as session:
            session.add(
                ActivityLog(
                    task_id=_current_task.get(),
                    job_id=job_id if job_id is not None else _current_job.get(),
                    level=level,
                    message=message[:2000],
                )
            )
            session.commit()
    except Exception as exc:  # activity must never break the pipeline
        logger.debug("activity log write failed: %s", exc)


def progress(current: int, total: int | None = None, label: str = "") -> None:
    task_id = _current_task.get()
    if task_id is None:
        return
    with get_session() as session:
        run = session.get(TaskRun, task_id)
        if run is None:
            return
        run.progress_current = current
        if total is not None:
            run.progress_total = total
        if label:
            run.progress_label = label[:300]
        session.add(run)
        session.commit()


def check_cancel() -> None:
    """Raise TaskCancelled if the dashboard asked this task to stop."""
    task_id = _current_task.get()
    if task_id is None:
        return
    with get_session() as session:
        run = session.get(TaskRun, task_id)
        if run is not None and run.cancel_requested:
            raise TaskCancelled()


@contextmanager
def job_scope(job_id: int | None) -> Iterator[None]:
    token = _current_job.set(job_id)
    try:
        yield
    finally:
        _current_job.reset(token)


def recover_stale() -> None:
    """Mark runs whose process died (crash, Ctrl+C, killed terminal) as failed."""
    with get_session() as session:
        rows = session.exec(select(TaskRun).where(TaskRun.status == "running")).all()
        for run in rows:
            if not _pid_alive(run.pid):
                run.status = "failed"
                run.error = run.error or "Process exited before finishing"
                run.finished_at = utcnow()
                session.add(run)
        session.commit()


def running_task(kinds: tuple[str, ...] | None = None) -> TaskRun | None:
    recover_stale()
    with get_session() as session:
        stmt = select(TaskRun).where(TaskRun.status == "running")
        if kinds:
            stmt = stmt.where(TaskRun.kind.in_(kinds))  # type: ignore[attr-defined]
        return session.exec(stmt.order_by(TaskRun.id.desc())).first()


def request_cancel(task_id: int) -> bool:
    with get_session() as session:
        run = session.get(TaskRun, task_id)
        if run is None or run.status != "running":
            return False
        run.cancel_requested = True
        session.add(run)
        session.commit()
        return True


def start_task(kind: str, title: str = "") -> int:
    init_db()
    with get_session() as session:
        run = TaskRun(kind=kind, title=title or kind, pid=os.getpid())
        session.add(run)
        session.commit()
        session.refresh(run)
        return int(run.id or 0)


def finish_task(
    task_id: int,
    status: str,
    *,
    summary: dict[str, Any] | None = None,
    error: str = "",
) -> None:
    with get_session() as session:
        run = session.get(TaskRun, task_id)
        if run is None:
            return
        run.status = status
        run.summary = summary or run.summary or {}
        run.error = error[:4000]
        run.finished_at = utcnow()
        session.add(run)
        session.commit()


@contextmanager
def task(kind: str, title: str = "", *, task_id: int | None = None) -> Iterator[dict[str, Any]]:
    """Run a block as a tracked task. Put results in the yielded dict to store a summary."""
    tid = task_id or start_task(kind, title)
    token = _current_task.set(tid)
    summary: dict[str, Any] = {}
    log(f"▶ {title or kind} started")
    try:
        yield summary
    except TaskCancelled:
        log(f"■ {title or kind} stopped by user", "warn")
        finish_task(tid, "cancelled", summary=summary)
        _notify_done(kind, title, summary, "cancelled")
    except Exception as exc:
        log(f"✖ {title or kind} failed: {exc}", "error")
        finish_task(tid, "failed", summary=summary, error=f"{type(exc).__name__}: {exc}")
        _notify_done(kind, title, {**summary, "error": str(exc)[:200]}, "failed")
        raise
    else:
        log(f"✔ {title or kind} finished", "ok")
        finish_task(tid, "success", summary=summary)
        _notify_done(kind, title, summary, "success")
    finally:
        _current_task.reset(token)


def _notify_done(kind: str, title: str, summary: dict[str, Any], status: str) -> None:
    """Phone summary for long tasks (single-job applies already report per job)."""
    if kind not in ("discover", "apply", "match"):
        return
    try:
        from jobpilot.telegram_bot import notify_task_done

        notify_task_done(title or kind, summary, status)
    except Exception as exc:
        logger.warning("Telegram task notification failed: %s", exc)


def recent_tasks(limit: int = 8) -> list[TaskRun]:
    with get_session() as session:
        return list(session.exec(select(TaskRun).order_by(TaskRun.id.desc()).limit(limit)).all())


def recent_logs(limit: int = 60, *, task_id: int | None = None, job_id: int | None = None) -> list[ActivityLog]:
    with get_session() as session:
        stmt = select(ActivityLog)
        if task_id is not None:
            stmt = stmt.where(ActivityLog.task_id == task_id)
        if job_id is not None:
            stmt = stmt.where(ActivityLog.job_id == job_id)
        rows = session.exec(stmt.order_by(ActivityLog.id.desc()).limit(limit)).all()
        return list(rows)


def prune(days: int = 14) -> None:
    cutoff = utcnow() - timedelta(days=days)
    with get_session() as session:
        for row in session.exec(select(ActivityLog).where(ActivityLog.created_at < cutoff)).all():
            session.delete(row)
        session.commit()
