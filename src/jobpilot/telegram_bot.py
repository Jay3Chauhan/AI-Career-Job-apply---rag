"""Telegram bot: share job links from your phone, watch progress, answer review questions.

Long polling (no public URL needed). Runs inside the dashboard process so it shares task locks;
`jobpilot telegram` runs it alone. Only TELEGRAM_CHAT_ID is answered.
"""

from __future__ import annotations

import html
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func
from sqlmodel import col, select

from jobpilot.db.models import Application, Job, JobStatus, ReviewItem, TaskRun, utcnow
from jobpilot.db.session import get_session
from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_REVIEW_TAG_RE = re.compile(r"#R(\d+)")
_ACTION_KINDS = {"captcha", "login", "otp_sms", "blocked"}

HELP = (
    "<b>JobPilot</b>\n"
    "Share or paste a job link → I queue it and ask what to do.\n\n"
    "/status – today's numbers + running task\n"
    "/queue – next jobs in the queue\n"
    "/review – answer pending questions\n"
    "/apply 5 – apply to the next 5 queued jobs\n"
    "/discover – find new jobs now\n"
    "/mode – dry run / LIVE\n"
    "/stop – stop the running task\n"
    "/outreach 123 – referral / HR message drafts for job #123"
)


def _esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=False)


class Telegram:
    """Thin Bot API client (sync; used from threads)."""

    def __init__(self, token: str, chat_id: str) -> None:
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = str(chat_id or "").strip()
        self.client = httpx.Client(timeout=70.0)

    def call(self, method: str, **params: Any) -> Any:
        resp = self.client.post(f"{self.base}/{method}", json={k: v for k, v in params.items() if v is not None})
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method}: {data.get('description')}")
        return data.get("result")

    def send(
        self,
        text: str,
        *,
        buttons: list[list[tuple[str, str]]] | None = None,
        chat_id: str | None = None,
        force_reply: bool = False,
    ) -> int | None:
        markup: dict[str, Any] | None = None
        if buttons:
            markup = {"inline_keyboard": [[{"text": t, "callback_data": d[:64]} for t, d in row] for row in buttons]}
        elif force_reply:
            markup = {"force_reply": True, "input_field_placeholder": "Type your answer"}
        try:
            msg = self.call(
                "sendMessage",
                chat_id=chat_id or self.chat_id,
                text=text[:4000],
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=markup,
            )
            return int(msg.get("message_id")) if msg else None
        except Exception as exc:
            logger.warning("Telegram send failed: %s", exc)
            return None

    def send_photo(self, path: str | Path, caption: str = "") -> None:
        p = Path(path)
        if not p.is_file():
            return
        try:
            with p.open("rb") as fh:
                self.client.post(
                    f"{self.base}/sendPhoto",
                    data={"chat_id": self.chat_id, "caption": caption[:1000], "parse_mode": "HTML"},
                    files={"photo": (p.name, fh, "image/png")},
                    timeout=60.0,
                )
        except Exception as exc:
            logger.warning("Telegram photo failed: %s", exc)


def client() -> Telegram | None:
    s = get_settings()
    if not (s.telegram_bot_token and s.telegram_chat_id):
        return None
    return Telegram(s.telegram_bot_token, s.telegram_chat_id)


# ---------------------------------------------------------------- notifications


def _job_line(job: Job) -> str:
    where = f" · {_esc(job.location)}" if job.location else ""
    return f"<b>{_esc(job.title or job.url)}</b>\n{_esc(job.company)}{where} · #{job.id}"


def notify_apply_result(job_id: int, status: str, error: str, dry_run: bool, screenshot: str = "") -> None:
    """Called by the runner after each job."""
    tg = client()
    if tg is None:
        return
    with get_session() as db:
        job = db.get(Job, job_id)
        if job is None:
            return
        open_q = db.exec(
            select(func.count()).select_from(ReviewItem).where(ReviewItem.job_id == job_id, ReviewItem.status == "open")
        ).one()
    head = {
        "applied": "✅ Applied",
        "already_applied": "☑️ Already applied",
        "dry_run_filled": "🧪 Dry run OK — form fully filled",
        "needs_review": "✋ Needs you",
        "limit_reached": "⛔ Company limit reached",
        "closed": "🚫 Job closed",
        "job_closed": "🚫 Job closed",
        "failed": "❌ Failed",
    }.get(status, status)
    text = f"{head}\n{_job_line(job)}"
    if error:
        text += f"\n<i>{_esc(error[:300])}</i>"
    buttons: list[list[tuple[str, str]]] = []
    if status == "dry_run_filled":
        buttons.append([("🚀 Submit LIVE", f"live:{job_id}"), ("⏭ Skip", f"skip:{job_id}")])
    elif status == "needs_review" and open_q:
        buttons.append([(f"✍️ Answer {open_q} question(s)", f"rv:{job_id}"), ("⏭ Skip job", f"skip:{job_id}")])
    elif status == "failed":
        buttons.append([("🔁 Retry (dry run)", f"dry:{job_id}"), ("⏭ Skip", f"skip:{job_id}")])
    tg.send(text, buttons=buttons or None)
    if screenshot and status in ("applied", "needs_review"):
        tg.send_photo(screenshot, caption=f"#{job_id} {_esc(job.company)}")


def notify_task_done(title: str, summary: dict[str, Any], status: str) -> None:
    tg = client()
    if tg is None:
        return
    keys = ("processed", "submitted", "dry_run_filled", "needs_review", "failed", "skipped", "new", "scored", "queued")
    parts = [f"{k.replace('_', ' ')}: {summary[k]}" for k in keys if summary.get(k)]
    icon = {"success": "✔", "failed": "✖", "cancelled": "■"}.get(status, "•")
    tg.send(f"{icon} <b>{_esc(title)}</b> {status}\n" + (" · ".join(parts) or ""))


# ---------------------------------------------------------------- bot


class JobPilotBot:
    def __init__(self, tg: Telegram) -> None:
        self.tg = tg
        self.offset = 0
        self._stop = threading.Event()

    # ---- plumbing
    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        logger.info("Telegram bot polling started")
        backoff = 2.0
        while not self._stop.is_set():
            try:
                updates = self.tg.call(
                    "getUpdates", offset=self.offset, timeout=50, allowed_updates=["message", "callback_query"]
                )
                backoff = 2.0
            except Exception as exc:
                logger.warning("Telegram polling error: %s", exc)
                if "Conflict" in str(exc):
                    logger.error("Another JobPilot bot instance is polling this token; stopping this one")
                    return
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            for upd in updates or []:
                self.offset = int(upd["update_id"]) + 1
                try:
                    if "callback_query" in upd:
                        self.on_callback(upd["callback_query"])
                    elif "message" in upd:
                        self.on_message(upd["message"])
                except Exception as exc:
                    logger.exception("Telegram update failed")
                    self.tg.send(f"⚠️ Error: {_esc(exc)}")

    def _authorized(self, chat_id: Any) -> bool:
        if not self.tg.chat_id:
            self.tg.send(
                f"Your chat id is <code>{chat_id}</code>.\nAdd <code>TELEGRAM_CHAT_ID={chat_id}</code> to .env and restart JobPilot.",
                chat_id=str(chat_id),
            )
            return False
        return str(chat_id) == self.tg.chat_id

    # ---- messages
    def on_message(self, msg: dict[str, Any]) -> None:
        chat_id = (msg.get("chat") or {}).get("id")
        if not self._authorized(chat_id):
            return
        text = str(msg.get("text") or msg.get("caption") or "").strip()
        reply_to = msg.get("reply_to_message") or {}
        tag = _REVIEW_TAG_RE.search(str(reply_to.get("text") or ""))
        if tag and text and not text.startswith("/"):
            self.answer_review(int(tag.group(1)), text)
            return
        if text.startswith("/"):
            cmd, _, arg = text[1:].partition(" ")
            handler = getattr(self, f"cmd_{cmd.split('@')[0].lower()}", None)
            if handler is None:
                self.tg.send(HELP)
            else:
                handler(arg.strip())
            return
        urls = list(dict.fromkeys(u.rstrip(".,);") for u in _URL_RE.findall(text)))
        for ent in msg.get("entities") or []:
            if ent.get("type") == "text_link" and ent.get("url"):
                urls.append(ent["url"])
        if urls:
            self.add_links(urls[:10])
            return
        self.tg.send(HELP)

    def add_links(self, urls: list[str]) -> None:
        from jobpilot.engine.runner import queue_url

        self.tg.send(f"⏳ Reading {len(urls)} link(s)…")
        for url in urls:
            try:
                job = queue_url(url)
            except Exception as exc:
                self.tg.send(f"❌ Could not add {_esc(url[:80])}\n{_esc(exc)}")
                continue
            mode = "dry run" if _dry() else "LIVE"
            self.tg.send(
                f"📥 Queued\n{_job_line(job)}",
                buttons=[
                    [(f"▶ Apply now ({mode})", f"go:{job.id}"), ("🧪 Dry run", f"dry:{job.id}")],
                    [("✉️ Outreach drafts", f"out:{job.id}"), ("⏭ Skip", f"skip:{job.id}")],
                ],
            )

    # ---- commands
    def cmd_start(self, _: str) -> None:
        self.tg.send(HELP)

    cmd_help = cmd_start

    def cmd_status(self, _: str) -> None:
        with get_session() as db:
            counts = dict(db.exec(select(Job.status, func.count()).group_by(Job.status)).all())
            today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            sent_today = db.exec(
                select(func.count()).select_from(Application).where(
                    Application.status == "submitted", Application.created_at >= today
                )
            ).one()
            open_q = db.exec(select(func.count()).select_from(ReviewItem).where(ReviewItem.status == "open")).one()
            run = db.exec(select(TaskRun).where(TaskRun.status == "running").order_by(col(TaskRun.id).desc())).first()
        lines = [
            f"<b>Mode:</b> {'🧪 dry run' if _dry() else '🚀 LIVE'}",
            f"<b>Applied today:</b> {sent_today} · total {counts.get('applied', 0)}",
            f"<b>Queue:</b> {counts.get('queued', 0)} queued · {counts.get('ready', 0)} ready",
            f"<b>Needs you:</b> {counts.get('needs_review', 0)} jobs · {open_q} questions",
            f"<b>Failed:</b> {counts.get('failed', 0)}",
        ]
        buttons: list[list[tuple[str, str]]] = []
        if run is not None:
            prog = f" {run.progress_current}/{run.progress_total}" if run.progress_total else ""
            lines.append(f"\n⏳ <b>{_esc(run.title)}</b>{prog}\n{_esc(run.progress_label or '')}")
            buttons.append([("■ Stop", f"stop:{run.id}")])
        if open_q:
            buttons.append([("✍️ Answer questions", "rv:0")])
        self.tg.send("\n".join(lines), buttons=buttons or None)

    def cmd_queue(self, _: str) -> None:
        with get_session() as db:
            jobs = db.exec(
                select(Job)
                .where(col(Job.status).in_([JobStatus.queued.value, JobStatus.ready.value]))
                .order_by(col(Job.match_score).desc())
                .limit(8)
            ).all()
        if not jobs:
            self.tg.send("Queue is empty. Share a job link or /discover.")
            return
        for job in jobs:
            self.tg.send(
                f"{_job_line(job)} · score {job.match_score:.2f}",
                buttons=[[("▶ Apply", f"go:{job.id}"), ("🧪 Dry", f"dry:{job.id}"), ("⏭ Skip", f"skip:{job.id}")]],
            )

    def cmd_apply(self, arg: str) -> None:
        from jobpilot.web.routes.controls import start_apply
        from jobpilot.web.tasks import TaskBusy

        n = int(arg) if arg.isdigit() else 5
        try:
            start_apply(limit=max(1, min(n, 30)))
        except TaskBusy as busy:
            self.tg.send(f"Busy: {_esc(busy.running_title)}")
            return
        self.tg.send(f"▶ Applying ({'dry run' if _dry() else 'LIVE'}) to up to {n} queued job(s). I'll report each result.")

    def cmd_discover(self, _: str) -> None:
        from jobpilot.discovery.pipeline import run_discovery_task
        from jobpilot.web.tasks import TaskBusy, launch

        try:
            launch("discover", "Discover + match jobs", run_discovery_task)
        except TaskBusy as busy:
            self.tg.send(f"Busy: {_esc(busy.running_title)}")
            return
        self.tg.send("🔎 Discovery started (company boards + MNC career sites). I'll send a summary.")

    def cmd_mode(self, _: str) -> None:
        self.tg.send(
            f"Mode: {'🧪 dry run (forms filled, never submitted)' if _dry() else '🚀 LIVE (applications are submitted)'}",
            buttons=[[("🧪 Dry run", "mode:dry"), ("🚀 LIVE", "mode:live")]],
        )

    def cmd_stop(self, _: str) -> None:
        from jobpilot import activity

        run = activity.running_task()
        if run is None:
            self.tg.send("Nothing is running.")
            return
        activity.request_cancel(int(run.id or 0))
        self.tg.send(f"■ Stopping {_esc(run.title)} after the current step…")

    def cmd_review(self, _: str) -> None:
        self.next_review(0)

    def cmd_outreach(self, arg: str) -> None:
        if not arg.isdigit():
            self.tg.send("Usage: /outreach &lt;job id&gt;")
            return
        self.outreach(int(arg))

    # ---- callbacks
    def on_callback(self, cb: dict[str, Any]) -> None:
        chat_id = ((cb.get("message") or {}).get("chat") or {}).get("id")
        try:
            self.tg.call("answerCallbackQuery", callback_query_id=cb.get("id"))
        except Exception:
            pass
        if not self._authorized(chat_id):
            return
        action, _, arg = str(cb.get("data") or "").partition(":")
        if action in ("go", "dry", "live"):
            self.apply_job(int(arg), {"go": None, "dry": True, "live": False}[action])
        elif action == "skip":
            self.set_status(int(arg), JobStatus.skipped.value, "⏭ Skipped")
        elif action == "rv":
            self.next_review(int(arg))
        elif action == "ans":
            item_id, _, idx = arg.partition(":")
            self.answer_review_option(int(item_id), int(idx))
        elif action == "sug":
            self.answer_review(int(arg), "", use_suggestion=True)
        elif action == "dis":
            self.dismiss_review(int(arg))
        elif action == "stop":
            from jobpilot import activity

            activity.request_cancel(int(arg))
            self.tg.send("■ Stopping after the current step…")
        elif action == "mode":
            from jobpilot.web.state import set_dry_run_override

            set_dry_run_override(arg != "live")
            self.tg.send("🧪 Dry run ON" if arg != "live" else "🚀 LIVE mode ON — applications will be submitted")
        elif action == "out":
            self.outreach(int(arg))

    # ---- actions
    def apply_job(self, job_id: int, dry: bool | None) -> None:
        from jobpilot.web.routes.controls import start_apply
        from jobpilot.web.tasks import TaskBusy

        self.set_status(job_id, JobStatus.queued.value, "")
        try:
            start_apply(job_ids=[job_id], dry=dry)
        except TaskBusy as busy:
            self.tg.send(f"Queued #{job_id}; {_esc(busy.running_title)} is running — it will be picked up next.")
            return
        mode = "dry run" if (dry if dry is not None else _dry()) else "LIVE"
        self.tg.send(f"▶ Applying ({mode}) to #{job_id}… I'll message the result.")

    def set_status(self, job_id: int, status: str, note: str) -> None:
        with get_session() as db:
            job = db.get(Job, job_id)
            if job is None:
                self.tg.send(f"Job #{job_id} not found")
                return
            job.status = status
            job.updated_at = utcnow()
            db.add(job)
            db.commit()
        if note:
            self.tg.send(f"{note} #{job_id}")

    def next_review(self, job_id: int) -> None:
        with get_session() as db:
            stmt = select(ReviewItem).where(ReviewItem.status == "open")
            if job_id:
                stmt = stmt.where(ReviewItem.job_id == job_id)
            item = db.exec(stmt.order_by(col(ReviewItem.job_id), col(ReviewItem.id))).first()
            job = db.get(Job, item.job_id) if item is not None and item.job_id else None
        if item is None:
            self.tg.send("🎉 No open questions.")
            return
        ctx = item.context or {}
        head = f"{_job_line(job)}\n\n" if job else ""
        text = f"{head}❓ <b>{_esc(item.question)}</b>  #R{item.id}"
        if item.kind in _ACTION_KINDS or ctx.get("kind") in _ACTION_KINDS:
            text += "\nThis needs you on the site (captcha / login). Open the job on the PC, then press Done."
            self.tg.send(text, buttons=[[("✅ Done", f"dis:{item.id}"), ("⏭ Skip job", f"skip:{item.job_id}")]])
            if ctx.get("screenshot"):
                self.tg.send_photo(ctx["screenshot"], caption=f"#R{item.id}")
            return
        options = [str(o) for o in ctx.get("options") or []]
        buttons: list[list[tuple[str, str]]] = []
        if 0 < len(options) <= 10:
            buttons = [[(o[:40], f"ans:{item.id}:{i}")] for i, o in enumerate(options)]
        if item.suggested_answer:
            buttons.append([(f"👍 Use: {item.suggested_answer[:30]}", f"sug:{item.id}")])
        buttons.append([("🙈 Skip question", f"dis:{item.id}"), ("⏭ Skip job", f"skip:{item.job_id}")])
        text += "\n\n<i>Reply to this message with your answer" + (" or tap an option" if options else "") + ".</i>"
        self.tg.send(text, buttons=buttons)

    def answer_review_option(self, item_id: int, idx: int) -> None:
        with get_session() as db:
            item = db.get(ReviewItem, item_id)
            options = list((item.context or {}).get("options") or []) if item else []
        if item is None or idx >= len(options):
            self.tg.send("That question is gone.")
            return
        self.answer_review(item_id, str(options[idx]))

    def answer_review(self, item_id: int, answer: str, *, use_suggestion: bool = False) -> None:
        from jobpilot.rag.store import AnswerBank
        from jobpilot.web.routes.review import _maybe_requeue

        with get_session() as db:
            item = db.get(ReviewItem, item_id)
            if item is None or item.status != "open":
                self.tg.send("Already answered.")
                return
            resolved = (item.suggested_answer if use_suggestion else answer).strip()
            item.resolved_answer = resolved
            item.status = "resolved"
            item.resolved_at = utcnow()
            db.add(item)
            db.commit()
            learned = ""
            if resolved and item.question and item.kind not in _ACTION_KINDS:
                try:
                    AnswerBank().learn(item.question, resolved, source="learned")
                    learned = " (saved to answer bank)"
                except Exception as exc:
                    logger.warning("answer bank learn failed: %s", exc)
            requeued = _maybe_requeue(db, item.job_id)
            job_id = item.job_id or 0
        self.tg.send(f"✔ Saved{learned}: {_esc(resolved[:80])}")
        self._after_answer(job_id, requeued)

    def dismiss_review(self, item_id: int) -> None:
        from jobpilot.web.routes.review import _maybe_requeue

        with get_session() as db:
            item = db.get(ReviewItem, item_id)
            if item is None or item.status != "open":
                return
            item.status = "dismissed"
            item.resolved_at = utcnow()
            db.add(item)
            db.commit()
            requeued = _maybe_requeue(db, item.job_id)
            job_id = item.job_id or 0
        self._after_answer(job_id, requeued)

    def _after_answer(self, job_id: int, requeued: str) -> None:
        if requeued and job_id:
            mode = "dry run" if _dry() else "LIVE"
            self.tg.send(
                "All questions for this job answered.",
                buttons=[[(f"▶ Apply now ({mode})", f"go:{job_id}"), ("🧪 Dry run", f"dry:{job_id}")]],
            )
        else:
            self.next_review(job_id)

    def outreach(self, job_id: int) -> None:
        try:
            from jobpilot.outreach import drafts_for_job
        except ImportError:
            self.tg.send("Outreach drafts are not available.")
            return
        self.tg.send("✍️ Writing drafts…")
        try:
            drafts = drafts_for_job(job_id)
        except Exception as exc:
            self.tg.send(f"❌ {_esc(exc)}")
            return
        for d in drafts:
            body = _esc(d["text"]) if d["text"].startswith(("http", "Recruiters")) else f"<code>{_esc(d['text'])}</code>"
            self.tg.send(f"<b>{_esc(d['title'])}</b>\n\n{body}")


def _dry() -> bool:
    from jobpilot.web.state import effective_dry_run

    return effective_dry_run()


_bot: JobPilotBot | None = None


def start_in_background() -> JobPilotBot | None:
    """Start polling in a daemon thread (dashboard startup). No-op without a bot token."""
    global _bot
    s = get_settings()
    if _bot is not None or not s.telegram_bot_token:
        return _bot
    _bot = JobPilotBot(Telegram(s.telegram_bot_token, s.telegram_chat_id))
    threading.Thread(target=_bot.run, name="jobpilot-telegram", daemon=True).start()
    return _bot


def stop_background() -> None:
    global _bot
    if _bot is not None:
        _bot.stop()
        _bot = None
