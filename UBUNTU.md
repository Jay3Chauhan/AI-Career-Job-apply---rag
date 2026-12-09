# JobPilot on Ubuntu — A to Z

This is the 24/7 setup. Ubuntu runs JobPilot in Docker: the dashboard, the scheduler, and a local Ollama model. Chrome runs headless. Your phone talks to the same Telegram bot.

Use this on Ubuntu 24.04 (a desktop or a small always-on PC). 16 GB RAM is enough. The machine needs to stay on for the bot and the scheduler to work.

Windows steps stay in [README.md](README.md). Keys and profile fields are in [SETUP.md](SETUP.md).

---

## What you get

| Piece | Where | What it does |
|-------|--------|----------------|
| Dashboard | http://127.0.0.1:8080 | Jobs, review, apply buttons, CSV export |
| Screenshots | `data/screenshots/` and the application page | What Chrome did on each step |
| Scheduler | inside the same container | Discover every 2 hours, score every 30 minutes, apply every 15 minutes inside working hours |
| Ollama | http://127.0.0.1:11434 | Local fallback model `qwen3:1.7b` |
| Telegram bot | your phone | Share a job link, answer questions, get results |

Chrome does not open on the physical monitor. The container runs it headless (`HEADLESS=true` in `docker-compose.yml`). Each step is saved as a screenshot.

---

## 0. Collect these before you install

1. **Groq key** (primary): https://console.groq.com → `GROQ_API_KEY`
2. **Gemini key** (backup, recommended): https://aistudio.google.com/apikey → `GOOGLE_API_KEY`
3. **Gmail App Password** for email verification codes:
   - Google Account → Security → turn on 2-Step Verification
   - App passwords → Mail → copy the 16-character password
4. **A signup password** you do not use for Gmail or banking → `COMMON_PASSWORD`. LIVE runs create company-site accounts with your profile email and this password.
5. **Resume PDF** (and portfolio PDF if you have one).
6. **Telegram** (optional, for the phone): in Telegram open `@BotFather`, send `/newbot`, keep the token.

Leave `DRY_RUN=true` until a dry run's screenshots show the form filled the way you want.

---

## 1. Install Docker

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER"
```

Log out and back in (or reboot) so the `docker` group applies. Check:

```bash
docker version
docker compose version
```

If `docker compose` is missing:

```bash
sudo apt-get install -y docker-compose-plugin
```

---

## 2. Get the code

```bash
sudo mkdir -p /opt/jobpilot
sudo chown "$USER":"$USER" /opt/jobpilot
git clone <your-repo-url> /opt/jobpilot
cd /opt/jobpilot
```

The systemd unit in this repo expects the project at `/opt/jobpilot`. Another folder works if you edit `WorkingDirectory` in the unit later.

If you already have the project on a Windows PC, clone the same git repo here. Copy these files across with `scp` after the clone (the database can move; the Windows Chrome profile cannot):

- `.env` (then re-check paths; they are relative and already fine)
- `config/profile.yaml`, `config/answers.yaml`, `config/search.yaml`, `config/companies.yaml`
- `data/resume.pdf`, `data/portfolio.pdf`, `data/photo.jpg` if you use a photo
- `data/jobpilot.db` only while JobPilot is stopped on both machines

Leave `data/browser_profile` behind. A Windows Chrome profile will not work inside the Linux container. Sites that need a one-time login are easier from the Windows dashboard (`jobpilot browser`). On the server, a blocked login or captcha lands in Review.

---

## 3. Configure `.env`

```bash
cp .env.example .env
nano .env
```

Minimum:

```env
GROQ_API_KEY=gsk_...
GOOGLE_API_KEY=...

GMAIL_ADDRESS=you@gmail.com
GMAIL_APP_PASSWORD=xxxxxxxxxxxxxxxx

COMMON_PASSWORD=a-password-you-do-not-use-elsewhere

DRY_RUN=true
HEADLESS=true
OLLAMA_MODEL=qwen3:1.7b

TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

Docker overrides a few values for you (`DASHBOARD_HOST=0.0.0.0`, `OLLAMA_BASE_URL=http://ollama:11434/v1`). You do not need to change those in `.env`.

Docker Compose forces `HEADLESS=true`, so a `HEADLESS=false` line in `.env` does not open a window inside the container. `DRY_RUN=true` fills forms and never clicks the final Submit, and it never creates site accounts.

---

## 4. Profile, search, and the resume

Edit on the host. These folders are mounted into the container, so the files you edit are the ones JobPilot reads.

| File | What to set |
|------|-------------|
| `config/profile.yaml` | Name, phone, email, city, CTC, notice period, skills, `experience.current_start` (`YYYY-MM`), screening facts |
| `config/answers.yaml` | Answers you want reused (work authorization, notice period, “why this company”) |
| `config/search.yaml` | Keywords, locations, working hours, daily caps |
| `config/companies.yaml` | Boards to search. AI / GenAI / Python boards are already listed |
| `data/resume.pdf` | Your resume |
| `data/portfolio.pdf` | Optional |
| `data/photo.jpg` | Only if a form asks for a photo (Deloitte does) |

Working hours default to Asia/Kolkata, 09:00–22:00, Monday–Saturday. The scheduler only **submits** inside that window. Change `working_hours` in `config/search.yaml` if you want different hours.

Skills in `profile.yaml` should list what is actually on the resume (Python, FastAPI, RAG, and so on). Forms and outreach drafts use that list. JobPilot will not invent experience that is not in the profile or the resume.

```bash
mkdir -p data/screenshots data/browser_profile
cp /path/to/your/resume.pdf data/resume.pdf
```

---

## 5. Start it

From `/opt/jobpilot`:

```bash
bash scripts/setup_ubuntu.sh
```

That script installs Docker and Tailscale if they are missing, creates `.env` if you skipped step 3, builds the image, starts the containers, and pulls `qwen3:1.7b`. The first build and the model download can take several minutes. The script follows the model-download log until it finishes.

If it stops with `permission denied` on the Docker socket, you have not picked up the `docker` group yet. Log out, log in, then:

```bash
cd /opt/jobpilot
docker compose up -d --build
```

Check:

```bash
docker compose ps
```

You want `jobpilot` and `jobpilot-ollama` up. `ollama-init` exits on purpose after the model is pulled.

Open:

- Dashboard: http://127.0.0.1:8080

---

## 6. Health check and ingest

Run commands inside the container:

```bash
docker compose exec jobpilot uv run jobpilot doctor
docker compose exec jobpilot uv run jobpilot ingest
docker compose exec jobpilot uv run jobpilot status
```

`doctor` should show the profile, the resume, at least one LLM key, Gmail, and the company boards. Telegram stays a warning until step 10.

`ingest` reads `data/resume.pdf` into the answer store. Run it again whenever you replace the resume.

---

## 7. First dry run (do this before LIVE)

1. On the dashboard, **Overview → Discover new jobs**, or:

   ```bash
   docker compose exec jobpilot uv run jobpilot discover --no-portals
   ```

   `--no-portals` skips LinkedIn browser search. Company boards (Greenhouse, Lever, Ashby, Workday, SmartRecruiters) do not need a login.

2. Open **Jobs**. Filter to queued. Scores near the top are the AI / Python / FastAPI titles.

3. Press **Dry-run apply now** on one job, or:

   ```bash
   docker compose exec jobpilot uv run jobpilot apply --limit 1 --dry-run
   ```

4. Open the application page for the screenshots of each step. The files are also in `data/screenshots/`.

A clean dry run ends as **Ready to submit** (`dry_run_filled`). A question the profile cannot answer ends as **Needs review**.

Answer those under **Review**. The answer is saved and the job goes back to the queue. Personal facts that are not in `profile.yaml` (passport, college city, graduation month) always wait for you. They are never guessed.

To add a link by hand:

```bash
docker compose exec jobpilot uv run jobpilot queue "https://usijobs.deloitte.com/...."
```

Or paste it into **Add job links** on the dashboard.

---

## 8. Log in once (LinkedIn, Naukri, a company site)

Cookies live in `data/browser_profile` and are reused by later applies.

The container has no screen, so a one-time LinkedIn or Naukri login is done on a machine where Chrome can open (the Windows dashboard: `jobpilot browser https://www.linkedin.com/login`). Copying that Windows profile into the container will not work. On the server, a login wall or captcha stops the job and puts it in Review.

---

## 9. Telegram from your phone

The bot runs inside the dashboard process. Only one process may poll a token. If the Windows dashboard is also running with the same token, stop it.

1. Put the BotFather token in `.env`:

   ```env
   TELEGRAM_BOT_TOKEN=123456:ABC...
   ```

2. Recreate the container so it reads the new env:

   ```bash
   docker compose up -d --force-recreate jobpilot
   ```

3. In Telegram, open your bot and send `/start`. It replies with your chat id.
4. Put that id in `.env` as `TELEGRAM_CHAT_ID=...` and recreate again:

   ```bash
   docker compose up -d --force-recreate jobpilot
   ```

5. Test:

   ```bash
   docker compose exec jobpilot uv run jobpilot telegram --test
   ```

From the phone: open a job → Share → Telegram → your bot. Buttons: **Apply now**, **Dry run**, **Outreach**, **Skip**.

After each job the bot sends the result. A clean dry run gets **Submit LIVE**. Questions arrive with buttons; you can also reply to the question message. Commands: `/status` `/queue` `/review` `/apply 5` `/discover` `/mode` `/stop` `/outreach <job id>`.

The bot only answers `TELEGRAM_CHAT_ID`.

---

## 10. Referral and cold email

On a job page, **Referral & cold outreach** writes four drafts from your resume and that job description: a LinkedIn connection note, a referral ask, an email to a recruiter or hiring manager, and a follow-up. It also gives LinkedIn and Google search links so you can find the person.

Nothing is sent by itself, and no email address is invented. Copy the text, or use **Open in mail**. The bot’s outreach button sends the same drafts to Telegram.

**Jobs → CSV** downloads the tracker. In Google Sheets: File → Import → Upload.

---

## 11. How the scheduler behaves

`docker compose` starts the container with `scheduler`. That process:

- serves the dashboard on port 8080
- discovers jobs every 2 hours
- scores them every 30 minutes
- applies to up to 5 queued jobs every 15 minutes, only inside `working_hours`, and only while the daily caps in `config/search.yaml` still have room

While `DRY_RUN=true`, those scheduled applies are dry runs.

The dashboard **Dry run / LIVE** pill changes the dashboard process only. The scheduler keeps using `DRY_RUN` from `.env`. To change what the scheduler does, edit `.env` and recreate:

```bash
docker compose up -d --force-recreate jobpilot
```

---

## 12. Turn on LIVE

Do this only after a dry run’s screenshots show the right resume, the right answers, and a stop before Submit.

1. Set `DRY_RUN=false` in `.env`.
2. `docker compose up -d --force-recreate jobpilot`
3. Apply one job you are willing to send:

   ```bash
   docker compose exec jobpilot uv run jobpilot apply --job-id 123 --live
   ```

LIVE clicks Submit. It also creates a site account when the form requires one (Deloitte, many Workday sites), using your profile email and `COMMON_PASSWORD`, then reads the confirmation mail from Gmail.

Caps that still apply: working hours, each portal’s `daily_cap`, and `pacing.max_per_company_30d` (default 3 submitted applications per company per 30 days). A site that says you hit its own limit gets its remaining jobs skipped.

Set `DRY_RUN=true` again the same way when you want to stop real submissions.

---

## 13. Start on boot

```bash
sudo cp /opt/jobpilot/scripts/jobpilot.service /etc/systemd/system/jobpilot.service
```

If the repo is not in `/opt/jobpilot`, edit `WorkingDirectory=` in that unit first.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now jobpilot
sudo systemctl status jobpilot
```

Docker’s own restart policy (`unless-stopped`) also brings the containers back after a reboot once they have been started.

Logs:

```bash
cd /opt/jobpilot
docker compose logs -f jobpilot
docker compose logs --tail 100 jobpilot-ollama
```

---

## 14. Open it from your laptop or phone

Do not forward port 8080 on your router.

Tailscale keeps both ports on your private network:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
tailscale ip -4
```

On the laptop, open `http://100.x.x.x:8080`.

If `ufw` is on, allow those ports only on the Tailscale interface:

```bash
sudo ufw allow in on tailscale0 to any port 8080 proto tcp
```

---

## 15. Desktop Ubuntu without Docker

Use this when you are sitting at the machine and want Chrome on the real screen. For an always-on server, use Docker (sections 1–14) instead.

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
curl -LsSf https://astral.sh/uv/install.sh | sh
source "$HOME/.local/bin/env"

cd /opt/jobpilot
uv sync
uv run patchright install chromium
cp .env.example .env   # then edit, same as section 3
# OLLAMA_BASE_URL stays http://localhost:11434/v1
```

Install Ollama from https://ollama.com and pull the fallback model:

```bash
ollama pull qwen3:1.7b
```

```bash
uv run jobpilot init-db
uv run jobpilot ingest
uv run jobpilot doctor
uv run jobpilot dashboard
```

Dashboard: http://127.0.0.1:8080. Chrome opens on the desktop because `HEADLESS=false`.

A second terminal can run the scheduler:

```bash
uv run jobpilot scheduler
```

Run only one of `jobpilot dashboard` or `jobpilot telegram`. Both poll the bot. The dashboard already starts the bot when `TELEGRAM_BOT_TOKEN` is set.

To keep the native install running after logout, a user systemd unit is enough:

```ini
# ~/.config/systemd/user/jobpilot.service
[Unit]
Description=JobPilot dashboard

[Service]
WorkingDirectory=/opt/jobpilot
Environment=PATH=%h/.local/bin:/usr/bin
ExecStart=/opt/jobpilot/.venv/bin/jobpilot dashboard --host 0.0.0.0 --port 8080
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now jobpilot
loginctl enable-linger "$USER"
```

`--host 0.0.0.0` is only so Tailscale can reach it. Keep the firewall closed to the public internet.

---

## 16. Update, backup, stop

Update:

```bash
cd /opt/jobpilot
git pull
docker compose up -d --build
docker compose exec jobpilot uv run jobpilot ingest
```

Back up while the stack is stopped (`docker compose stop`), or copy live files if you accept a small risk of a half-written SQLite file:

- `data/jobpilot.db`
- `data/browser_profile/`
- `data/resume.pdf`, `data/portfolio.pdf`, `data/photo.jpg`
- `config/`
- `.env` (secrets — store it somewhere private)

Stop and start:

```bash
docker compose stop
docker compose start
docker compose down          # stops and removes containers; volumes and ./data stay
```

`docker compose down` does not delete `./data` or the Ollama volume. Add `-v` only when you mean to delete the downloaded model.

---

## 17. Troubleshooting

| What you see | What to do |
|--------------|------------|
| `Unable to find lockfile at uv.lock` or `tokenizers` / PyPI timed out | Rebuild from the project root after pulling. The image needs `uv.lock` next to `pyproject.toml`. From the repo: `docker compose build --no-cache jobpilot` then `docker compose up -d` |
| `permission denied` while talking to Docker | Log out and back in after `usermod -aG docker` |
| Dashboard connection refused | `docker compose ps`. Then `docker compose logs --tail 80 jobpilot` |
| Chrome crashes or “target closed” | The compose file sets `shm_size: 1gb`. Recreate with `docker compose up -d` |
| `profile is already in use` | Another apply or login is still using `data/browser_profile`. Wait for it to finish |
| Discovery finds nothing | `docker compose exec jobpilot uv run jobpilot doctor`. Check `GROQ_API_KEY` / `GOOGLE_API_KEY` and `config/companies.yaml` |
| Every job lands in Needs review | Open Review and answer once. The answer is reused. Add permanent facts to `config/profile.yaml` |
| Gmail code never arrives | App Password, not your normal Gmail password. `GMAIL_ADDRESS` must be the mailbox that receives the site’s mail |
| Telegram is silent | `TELEGRAM_CHAT_ID` set, container recreated, and no second JobPilot (Windows or `jobpilot telegram`) polling the same token |
| Scheduler submitted while you thought you were in dry run | The scheduler reads `DRY_RUN` in `.env`, not the dashboard pill. Set `DRY_RUN=true` and recreate |
| Port 8080 already in use | `sudo ss -ltnp | grep 8080` and stop the other process, or change the host port in `docker-compose.yml` (`"8081:8080"`) |
| After editing `.env`, nothing changed | `docker compose up -d --force-recreate jobpilot` |
| Model missing / slow LLM | `docker compose logs ollama-init`. Re-pull: `docker compose exec ollama ollama pull qwen3:1.7b` |

---

## 18. Safety rules that still apply

- Start on `DRY_RUN=true`. LIVE sends real applications.
- Captchas and SMS codes wait for you in the review queue.
- JobPilot does not invent employers, degrees, or metrics. If a fact is missing, it asks.
- Outreach drafts are drafts. You send them.
- `COMMON_PASSWORD` is for new career-site accounts only.
- Keep portal daily caps low. LinkedIn and Naukri block aggressive automation.
- Do not publish port 8080 on the open internet.
