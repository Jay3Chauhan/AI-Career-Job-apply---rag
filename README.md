# JobPilot

Automatic job discovery and apply agent: score roles against your resume, fill forms with a DOM-aware engine, and queue anything uncertain for review.

Dashboard: **http://127.0.0.1:8080**

> **Windows note:** the apply browser opens as normal Chrome. The Ubuntu Docker image runs Chrome headless and saves screenshots.

---

## Prerequisites

- Windows 10/11 (PowerShell) or Ubuntu
- Python **3.12** (managed by `uv` below)
- [Ollama](https://ollama.com) (optional local LLM) + `ollama pull qwen3:1.7b`
- Free API keys (at least Groq or Gemini) — see [SETUP.md](SETUP.md)

---

## Windows — run with venv (recommended)

Open **PowerShell** in the project folder:

```powershell
cd "C:\Users\cseja\Documents\Projects\AI Career Job apply - rag"
```

### 1. One-time install

```powershell
# Install uv (package manager) if missing
irm https://astral.sh/uv/install.ps1 | iex
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"

# Create .venv and install dependencies
uv sync
uv run patchright install chromium

# Env file
copy .env.example .env
# Edit .env — GROQ_API_KEY / GOOGLE_API_KEY, GMAIL_*, COMMON_PASSWORD

# Database
uv run jobpilot init-db
```

If `uv` is not found after install, **close and reopen PowerShell**, then retry with:

```powershell
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
```

### 2. Activate the virtual environment

Every new terminal session:

```powershell
cd "C:\Users\cseja\Documents\Projects\AI Career Job apply - rag"
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"

# Activate .venv
.\.venv\Scripts\Activate.ps1
```

If activation is blocked by execution policy:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
.\.venv\Scripts\Activate.ps1
```

You should see `(.venv)` at the start of the prompt.

### 3. Start the dashboard

**With venv activated:**

```powershell
jobpilot dashboard
```

**Or without activating** (works from any shell in the project folder):

```powershell
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
uv run jobpilot dashboard
```

Open: **http://127.0.0.1:8080**

Stop the server with `Ctrl+C`.

### 4. Other commands (venv activated)

```powershell
jobpilot init-db
jobpilot ingest          # after placing data/resume.pdf
jobpilot discover --no-portals
jobpilot match
jobpilot apply --limit 1 --dry-run
jobpilot status
```

Same commands with `uv run` if the venv is not activated:

```powershell
uv run jobpilot ingest
uv run jobpilot discover --no-portals
uv run jobpilot match
uv run jobpilot apply --limit 1 --dry-run
```

### 5. One-shot bootstrap script

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_windows.ps1
```

---

## Quick daily workflow (Windows)

```powershell
cd "C:\Users\cseja\Documents\Projects\AI Career Job apply - rag"
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
.\.venv\Scripts\Activate.ps1

jobpilot doctor        # checks profile, resume, LLM keys, Gmail, boards
jobpilot dashboard     # http://127.0.0.1:8080
```

Everything else can be done from the dashboard:

1. **Overview → Discover new jobs**: fetches company boards, keeps India / India-remote engineering roles, scores them against your resume. Good matches land in **Queued**.
2. **Dry-run apply** (next N jobs, or ▶ on a single row): opens each form, fills it, uploads the resume, and **stops before Submit**.
   - Fully filled → status **Ready to submit**
   - Unanswerable question → **Needs review** (the question shows up in **Review**)
3. **Review**: answer the questions (chips for options, or type). Answers are saved to the answer bank and the job is re-queued automatically.
4. When you're happy, switch the top-right pill from **Dry run** to **LIVE** and apply the *Ready* jobs.

**Manual links**: paste one or more job URLs (Greenhouse, Lever, Ashby, Workday, company career pages with `gh_jid=…`, LinkedIn, Naukri…) in **Add job links** → *Add to queue* or *Add & apply now*. CLI equivalent: `jobpilot queue <url> <url>` or `jobpilot apply --job-url <url>`.

`DRY_RUN=true` (default in `.env`) fills forms and takes screenshots but does **not** click final Submit.

Any company career site works as a manual link — Workday (`*.myworkdayjobs.com`), Avature (Deloitte USI), SuccessFactors, or any page with `JobPosting` structured data. The title / company / location are read from the page (e.g. `usijobs.deloitte.com/...` → *Deloitte · Hyderabad*).

**Sites that need an account** (Deloitte, Workday tenants…): a LIVE run creates it with your profile email + `COMMON_PASSWORD` (per-site variant, stored under **Accounts**) and verifies the email via Gmail. A dry run never creates accounts — it fills the registration page and stops. If a login/captcha blocks the run, the job page shows **🔑 Open in JobPilot browser** — sign in there, close the window, press Apply again.

### From your phone (Telegram bot)

1. In Telegram, open **@BotFather** → `/newbot` → copy the token into `.env` as `TELEGRAM_BOT_TOKEN=…`.
2. Restart the dashboard, open your bot and send `/start` — it replies with your chat id. Put it in `.env` as `TELEGRAM_CHAT_ID=…` and restart again.
3. Check: `jobpilot telegram --test` sends a test message.

Then, on the phone: open a job in LinkedIn / Naukri / a company site → **Share → Telegram → your bot**. The bot reads it, queues it and offers **▶ Apply now / 🧪 Dry run / ✉️ Outreach / ⏭ Skip**. After each job it messages the result (screenshot on success or when it needs you); a clean dry run gets a **🚀 Submit LIVE** button. Questions it can't answer arrive with tap-to-answer buttons — or *reply* to the question with your answer; answers go into the answer bank.

Commands: `/status` `/queue` `/review` `/apply 5` `/discover` `/mode` `/stop` `/outreach <job id>`. The bot runs inside `jobpilot dashboard` (only one process may poll a token; `jobpilot telegram` runs it alone when the dashboard is off). It only answers `TELEGRAM_CHAT_ID`.

### Referrals and cold email

Job page → **Referral & cold outreach** (or the bot's ✉️ button) writes, from your resume and the job description only:
a LinkedIn connection note (≤300 chars), the referral ask after they accept, an email to a recruiter / hiring manager, and a follow-up — plus LinkedIn/Google search links to find recruiters, engineering managers and engineers at that company. Nothing is sent automatically and no contact or email address is guessed: copy the text, or use **✉ Open in mail**.

### Tracking sheet

**Jobs → ⬇ CSV** downloads every job with its latest attempt. In Google Sheets: *File → Import → Upload* (replace sheet) to refresh.

### What the dashboard shows

- **Top bar**: a spinner chip with progress for whatever is running (discover / match / apply), and the Dry-run / LIVE mode switch.
- **Activity**: live log of every step (page opened, fields filled per source, missing questions, errors) for dashboard, CLI and scheduler runs; *Cancel* stops a running task after the current job.
- **Jobs**: status tabs with counts, instant search, source/score filters, sort, pagination, per-row ▶ apply / skip / queue, bulk actions (select rows → Apply now / Queue / Skip / Mark applied).
- **Job detail**: match score breakdown, attempts, screenshots, open questions, per-job log.
- **Applications**: each attempt with every field, the value filled and where it came from (profile / answer bank / LLM / upload), plus step screenshots.
- **Overview → Setup check / Test LLM**: verifies keys and makes one real LLM call.

---

## Configure before first real use

| Path | Purpose |
|------|---------|
| `.env` | API keys, Gmail App Password, `COMMON_PASSWORD`, `DRY_RUN` |
| `config/profile.yaml` | Name, phone, CTC, skills, locations, `experience.current_start`, `screening` facts (see below) |
| `config/answers.yaml` | Screening Q&A |
| `config/search.yaml` | Keywords, `board_queries` (searched on MNC Workday/SmartRecruiters sites), `focus_keywords` (AI / GenAI / RAG / FastAPI titles ranked first), `experience_years.stretch` (a posting whose range includes your years is kept; `stretch: 1` also keeps "4+" when you have 3, and skips "5+" and fresher-only roles), `pacing.max_per_company_30d`, match threshold |
| `config/companies.yaml` | Greenhouse / Lever / Ashby tokens, `workday_site` (NVIDIA, Citi, Accenture, Adobe, Intel, Salesforce…), `smartrecruiters_id` (Bosch…) |
| `data/photo.jpg` | Passport-style photo for forms that require one (`files.photo` in profile) |
| `config/urls.txt` | Manual job URLs |
| `data/resume.pdf` | Resume (then run `jobpilot ingest`) |

Full key/setup detail: [SETUP.md](SETUP.md)

### Screening facts (`config/profile.yaml`)

Common yes/no screening questions are answered from these declared facts instead of guessing — keep them truthful:

```yaml
experience:
  current_start: "2024-01"          # "start month/year" of current job
screening:
  relatives_at_company: false
  outside_business_activities: false
  non_compete_or_restrictions: false
  previously_employed_at: ["Arhamshare Private Limited"]
  background_check_ok: true
  was_referred: false
  government_official: false
  # conflict_of_interest: false      # uncomment with your real answer (Workday conflict-of-interest questions)
```

Anything not covered by the profile, the answer bank or the resume goes to **Review** rather than being invented.

### LLM keys

- `GROQ_API_KEY` (free): JobPilot rotates `openai/gpt-oss-20b` → `gpt-oss-120b` → `qwen/qwen3.8-27b`; each Groq model has its own daily token limit, and a model that hits it is skipped until it resets. Override with `GROQ_MODELS=model1,model2` in `.env`.
- `GOOGLE_API_KEY` (free Gemini Flash-Lite) is a strongly recommended backup.
- Ollama (`qwen3:1.7b`) is the last-resort local fallback.

---

## Features

- **LLM order**: Groq → Gemini Flash-Lite → OpenRouter free → Ollama (`qwen3:1.7b`)
- **Form engine**: profile map → answer bank → one batched LLM call per page
- **Adapters**: LinkedIn, Naukri, Instahyre, Wellfound, Cutshort, Foundit + Greenhouse, Lever, Ashby, Workday, SmartRecruiters, iCIMS, SuccessFactors, Darwinbox, Zoho, Keka + generic
- **Gmail IMAP** for email OTP / verification links
- **Dashboard** (FastAPI + HTMX) with review queue
- **Scheduler** with working hours, daily caps, ntfy/Telegram
- **Telegram bot**: share links from the phone, apply / dry-run / skip, answer review questions, results with screenshots
- **Outreach drafts**: referral note, recruiter email, follow-up (drafts only)
- **Site accounts**: auto sign-up / log-in on LIVE runs, email verification via Gmail, per-company application caps

---

## Ubuntu 24/7 host

Full walkthrough (Docker, scheduler, Telegram, Tailscale, boot, backup, desktop-without-Docker): [UBUNTU.md](UBUNTU.md).

```bash
git clone <this-repo> /opt/jobpilot && cd /opt/jobpilot
bash scripts/setup_ubuntu.sh
docker compose exec jobpilot uv run jobpilot ingest
```

- Dashboard: http://127.0.0.1:8080
- Start on boot: `sudo cp scripts/jobpilot.service /etc/systemd/system/ && sudo systemctl enable --now jobpilot` (edit `WorkingDirectory` if the repo is not in `/opt/jobpilot`)

---

## CLI reference

| Command | Purpose |
|---------|---------|
| `jobpilot init-db` | Create SQLite tables |
| `jobpilot ingest` | Resume/portfolio RAG + seed answer bank |
| `jobpilot doctor` | Check profile, resume, LLM (one test call), Gmail, boards |
| `jobpilot discover` | Company boards (Greenhouse/Lever/Ashby) + urls.txt (+ LinkedIn if enabled) |
| `jobpilot match` | Score & enqueue new jobs (`--rescore` re-scores never-applied jobs after changing keywords) |
| `jobpilot queue <url>...` | Add job links to the queue |
| `jobpilot apply` | Apply queued jobs (`--limit 5`, `--dry-run/--live`, `--job-url`, `--job-id`) |
| `jobpilot browser [url]` | Open the persistent browser profile to log in once (LinkedIn, Naukri…) |
| `jobpilot dashboard` | Admin UI at `:8080` (+ Telegram bot when configured) |
| `jobpilot telegram` | Run only the Telegram bot (`--test` sends a test message) |
| `jobpilot scheduler` | 24/7 loops |
| `jobpilot status` | Counts |

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `uv` / `jobpilot` not found | `$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"` then activate `.venv` |
| `Activate.ps1` blocked | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| Port 8080 already in use | Stop the old server (`Ctrl+C`) or kill the process using that port |
| YAML parse error in `companies.yaml` | Indent list items under `companies:` (see file comments) |
| Discovery / LLM fails | Put at least `GROQ_API_KEY` or `GOOGLE_API_KEY` in `.env`, or start Ollama; run `jobpilot doctor` |
| A job keeps going to *Needs review* | Open **Review**, answer the question once — it's saved to the answer bank and reused for every similar form |
| "Captcha" / "Login required" review item | Open the job link, solve it by hand (or `jobpilot browser <url>` to log in once), then *Retry* the job |
| LinkedIn / Naukri search returns nothing | They block anonymous automation; log in once with `jobpilot browser`, or paste their job links manually |
| "profile is already in use" / "Waiting for the browser" | The JobPilot login window is open — close it; the apply continues by itself (it waits up to 15 min) |
| "maximum number of applications" | The company caps applications (e.g. Sarvam: 60 days); JobPilot skips its other jobs automatically |
| Telegram bot silent | `jobpilot doctor` → *Telegram bot*; only one process can poll a token (close other `jobpilot telegram` windows) |
| Nothing happens after a button click | Check the top bar / **Activity** — another task of the same type may already be running |

---

## Safety

- Captchas / SMS OTP → review queue; never invent experience not in resume/profile.
- Keep portal daily caps low (LinkedIn/Naukri rate-limit automation).
- Do not reuse Gmail/bank passwords as `COMMON_PASSWORD`.
- Start with `--dry-run` / `DRY_RUN=true`.

## Layout

```
config/          # profile, answers, search, companies, urls
data/            # resume.pdf, DB, screenshots, browser profile
src/jobpilot/    # app code
.venv/           # local virtualenv (created by uv sync)
scripts/         # Windows + Ubuntu setup
```
