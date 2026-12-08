# JobPilot setup guide

## 1. Free API keys

| Provider | Where | Env var | Role |
|----------|-------|---------|------|
| Groq | https://console.groq.com | `GROQ_API_KEY` | Primary brain (~1000 req/day) |
| Google AI Studio | https://aistudio.google.com/apikey | `GOOGLE_API_KEY` | Fallback (Flash-Lite) |
| OpenRouter | https://openrouter.ai/keys | `OPENROUTER_API_KEY` | Extra free models |

You need **at least Groq or Gemini**. Ollama is the offline fallback.

## 2. Gmail App Password (IMAP OTP)

1. Google Account → **Security** → enable **2-Step Verification**
2. **App passwords** → create one for “Mail”
3. Put the 16-character password in `.env`:
   - `GMAIL_ADDRESS=you@gmail.com`
   - `GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx` (spaces optional)

## 3. Common signup password

Set `COMMON_PASSWORD` in `.env` to a password you do **not** use for Gmail or banking. JobPilot reuses it for new company portal accounts (with `!` / `#` variants if a site rejects the base password).

## 4. Config files to edit

| File | What to change |
|------|----------------|
| `config/profile.yaml` | Name, phone, CTC, notice, skills, locations |
| `config/answers.yaml` | Screening Q&A |
| `config/search.yaml` | Keywords, portals, daily caps, match threshold |
| `config/companies.yaml` | Greenhouse/Lever/Ashby board tokens |
| `config/urls.txt` | Manual job URLs |
| `config/cover_letter.md` | Tone for AI cover letters |

## 5. Resume files

```
data/resume.pdf
data/portfolio.pdf   # optional
```

Then: `uv run jobpilot ingest`

## 6. Portal logins

Either set `LINKEDIN_*` / `NAUKRI_*` in `.env`, or once open a headed browser profile under `data/browser_profile` and log in manually — cookies persist.

## 7. Notifications (optional)

- **ntfy**: install the ntfy app, create a topic, set `NTFY_TOPIC`
- **Telegram**: create a bot via BotFather, set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`

## 8. First safe test

```powershell
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
copy .env.example .env   # then edit
uv sync
uv run patchright install chromium
uv run jobpilot init-db
uv run jobpilot ingest
# put a Greenhouse/Lever URL in config/urls.txt
uv run jobpilot discover --no-portals
uv run jobpilot match
uv run jobpilot apply --limit 1 --dry-run
uv run jobpilot dashboard
```

Only set `DRY_RUN=false` after dry-run screenshots look correct.
