from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

app = typer.Typer(help="JobPilot — automatic job application agent", no_args_is_help=True)
console = Console()


@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v", help="Debug logging")) -> None:
    """JobPilot CLI."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-5s %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("httpx", "httpcore", "openai", "urllib3", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@app.command("init-db")
def init_db_cmd() -> None:
    """Create SQLite tables."""
    from jobpilot.db import init_db

    init_db()
    console.print("[green]Database initialized.[/green]")


@app.command("ingest")
def ingest_cmd(
    resume: Optional[Path] = typer.Option(None, help="Path to resume PDF"),
    portfolio: Optional[Path] = typer.Option(None, help="Path to portfolio PDF"),
) -> None:
    """Ingest resume/portfolio into the RAG store and seed the answer bank."""
    from jobpilot.db import init_db
    from jobpilot.rag.ingest import ingest_documents, seed_answer_bank
    from jobpilot.settings import get_settings

    init_db()
    settings = get_settings()
    counts = ingest_documents(resume_path=resume or settings.resume_path, portfolio_path=portfolio or settings.portfolio_path)
    seeded = seed_answer_bank()
    console.print(f"[green]Ingested chunks:[/green] {counts}")
    console.print(f"[green]Answer bank seeded:[/green] {seeded} entries")


@app.command("discover")
def discover_cmd(
    portals: bool = typer.Option(True, help="LinkedIn browser search (only if enabled in search.yaml)"),
    ats: bool = typer.Option(True, help="Company job boards (Greenhouse/Lever/Ashby)"),
    urls: bool = typer.Option(True, help="Queue config/urls.txt"),
) -> None:
    """Discover jobs from company boards and the manual URL list, then score them."""
    from jobpilot.discovery.pipeline import run_discovery_task

    result = run_discovery_task(use_portals=portals, use_ats=ats, use_urls=urls)
    result.pop("boards", None)
    console.print(f"[green]Discovery complete:[/green] {result}")


@app.command("match")
def match_cmd(
    rescore: bool = typer.Option(False, "--rescore", help="Also re-score queued/scored/skipped jobs never applied"),
) -> None:
    """Score discovered jobs against the resume and queue good matches."""
    from jobpilot.discovery.matcher import run_match_task

    console.print(f"[green]Matching complete:[/green] {run_match_task(rescore=rescore)}")


@app.command("queue")
def queue_cmd(urls: list[str] = typer.Argument(..., help="One or more job URLs")) -> None:
    """Add job URLs to the apply queue (they are applied next)."""
    from jobpilot.engine.runner import queue_url

    for url in urls:
        job = queue_url(url.strip())
        console.print(f"[green]Queued[/green] #{job.id}: {job.title or url} @ {job.company}")


@app.command("apply")
def apply_cmd(
    limit: int = typer.Option(5, help="Max applications this run"),
    dry_run: Optional[bool] = typer.Option(None, "--dry-run/--live", help="Override DRY_RUN from .env"),
    job_url: Optional[str] = typer.Option(None, help="Apply to a single URL now"),
    job_id: Optional[int] = typer.Option(None, help="Apply to a specific job id"),
) -> None:
    """Apply to queued jobs (or a single URL / job id)."""
    from jobpilot.engine.runner import apply_jobs, apply_single_url
    from jobpilot.web.state import set_dry_run_override

    if dry_run is not None:
        set_dry_run_override(dry_run)
    if job_url:
        result = apply_single_url(job_url, dry_run=dry_run)
    elif job_id:
        result = apply_jobs(limit=1, dry_run=dry_run, job_ids=[job_id])
    else:
        result = apply_jobs(limit=limit, dry_run=dry_run)
    console.print(f"[green]Apply run complete:[/green] {result}")


@app.command("browser")
def browser_cmd(url: str = typer.Argument("https://www.linkedin.com/login", help="Page to open")) -> None:
    """Open the JobPilot browser profile to log in manually (LinkedIn, Naukri, Workday...).

    Cookies are saved in data/browser_profile and reused by apply runs. Close the window when done.
    """
    import asyncio

    from jobpilot.browser.session import BrowserSession

    async def _run() -> None:
        session = BrowserSession(headless=False)
        await session.start()
        page = await session.fresh_page()
        await page.goto(url)
        console.print("[cyan]Log in in the opened window, then close it to save the session.[/cyan]")
        await session.wait_closed()
        await session.stop()

    asyncio.run(_run())
    console.print("[green]Browser closed; session saved.[/green]")


@app.command("telegram")
def telegram_cmd(test: bool = typer.Option(False, "--test", help="Send a test message and exit")) -> None:
    """Run the Telegram bot alone (the dashboard already runs it when TELEGRAM_BOT_TOKEN is set)."""
    from jobpilot.db.session import init_db
    from jobpilot.settings import get_settings
    from jobpilot.telegram_bot import HELP, JobPilotBot, Telegram

    s = get_settings()
    if not s.telegram_bot_token:
        console.print("[red]Set TELEGRAM_BOT_TOKEN in .env first (create a bot with @BotFather).[/red]")
        raise typer.Exit(1)
    init_db()
    tg = Telegram(s.telegram_bot_token, s.telegram_chat_id)
    if test:
        if not s.telegram_chat_id:
            console.print("[yellow]TELEGRAM_CHAT_ID is empty: send any message to your bot, then run without --test; it replies with your id.[/yellow]")
            raise typer.Exit(1)
        ok = tg.send("✅ JobPilot is connected.\n\n" + HELP)
        console.print("[green]Sent.[/green]" if ok else "[red]Send failed — check token / chat id.[/red]")
        return
    console.print("[cyan]Telegram bot running — message your bot. Ctrl+C to stop.[/cyan]")
    JobPilotBot(tg).run()


@app.command("doctor")
def doctor_cmd(llm: bool = typer.Option(True, help="Make one test LLM call")) -> None:
    """Check setup: profile, resume, LLM, Gmail, boards."""
    from jobpilot.health import run_checks

    table = Table(title="JobPilot health")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Detail")
    table.add_column("Fix")
    colors = {"ok": "green", "warn": "yellow", "error": "red"}
    for c in run_checks(test_llm=llm):
        table.add_row(c.name, f"[{colors[c.level]}]{c.level}[/]", c.detail, c.fix)
    console.print(table)


@app.command("dashboard")
def dashboard_cmd(
    host: Optional[str] = None,
    port: Optional[int] = None,
) -> None:
    """Start the admin dashboard."""
    from jobpilot.db import init_db
    from jobpilot.settings import get_settings

    init_db()
    settings = get_settings()
    console.print(f"[green]Dashboard:[/green] http://{host or settings.dashboard_host}:{port or settings.dashboard_port}")
    uvicorn.run(
        "jobpilot.web.app:app",
        host=host or settings.dashboard_host,
        port=port or settings.dashboard_port,
        reload=False,
        log_level="warning",
    )


@app.command("status")
def status_cmd() -> None:
    """Show job counts by status."""
    from sqlmodel import func, select

    from jobpilot.db import Application, Job, ReviewItem, get_session, init_db

    init_db()
    table = Table(title="JobPilot status")
    table.add_column("Metric")
    table.add_column("Value")
    with get_session() as session:
        for status, count in session.exec(select(Job.status, func.count()).group_by(Job.status)).all():
            table.add_row(f"Jobs: {status}", str(count))
        apps = session.exec(select(func.count()).select_from(Application)).one()
        open_reviews = session.exec(select(func.count()).select_from(ReviewItem).where(ReviewItem.status == "open")).one()
        table.add_row("Applications", str(apps))
        table.add_row("Open reviews", str(open_reviews))
    console.print(table)


@app.command("scheduler")
def scheduler_cmd() -> None:
    """Run the 24/7 scheduler (discovery + match + apply loops)."""
    from jobpilot.db import init_db
    from jobpilot.scheduler.jobs import start_scheduler

    init_db()
    console.print("[cyan]Starting JobPilot scheduler...[/cyan]")
    start_scheduler(blocking=True)


if __name__ == "__main__":
    app()
