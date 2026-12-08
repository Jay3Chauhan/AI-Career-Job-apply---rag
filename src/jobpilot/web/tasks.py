"""Run long operations (discover / match / apply) in background threads with per-kind locks."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from collections.abc import Callable
from typing import Any

from jobpilot import activity

logger = logging.getLogger(__name__)

# Kinds that must not run at the same time (apply runs share one browser profile).
CONFLICTS: dict[str, tuple[str, ...]] = {
    "discover": ("discover", "match"),
    "match": ("discover", "match"),
    "apply": ("apply", "apply_one", "browser"),
    "apply_one": ("apply", "apply_one", "browser"),
    "browser": ("apply", "apply_one", "browser"),
}

_lock = threading.Lock()


class TaskBusy(Exception):
    def __init__(self, running_title: str) -> None:
        super().__init__(f"Already running: {running_title}")
        self.running_title = running_title


def launch(kind: str, title: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> int:
    """Start ``fn(*args, task_id=…, **kwargs)`` in a thread. Raises TaskBusy if a conflicting task runs."""
    with _lock:
        busy = activity.running_task(CONFLICTS.get(kind, (kind,)))
        if busy is not None:
            raise TaskBusy(busy.title or busy.kind)
        task_id = activity.start_task(kind, title)

    def _run() -> None:
        if sys.platform == "win32":
            # Playwright needs subprocess support (Proactor loop) on Windows.
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        try:
            fn(*args, task_id=task_id, **kwargs)
        except Exception as exc:
            logger.exception("Background task %s (%s) failed", task_id, kind)
            run = _get(task_id)
            if run is not None and run.status == "running":
                activity.finish_task(task_id, "failed", error=f"{type(exc).__name__}: {exc}")
            return
        # Functions that return without using activity.task() leave the run open.
        run = _get(task_id)
        if run is not None and run.status == "running":
            activity.finish_task(task_id, "success")

    threading.Thread(target=_run, name=f"jobpilot-{kind}-{task_id}", daemon=True).start()
    return task_id


def _get(task_id: int) -> Any:
    from jobpilot.db.models import TaskRun
    from jobpilot.db.session import get_session

    with get_session() as session:
        return session.get(TaskRun, task_id)
