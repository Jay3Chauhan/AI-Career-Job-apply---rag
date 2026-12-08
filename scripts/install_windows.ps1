# JobPilot Windows bootstrap
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "==> Ensuring uv on PATH"
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  irm https://astral.sh/uv/install.ps1 | iex
  $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "==> Syncing Python deps (3.12)"
uv sync --extra dev
uv run patchright install chromium

if (-not (Test-Path .env)) {
  Copy-Item .env.example .env
  Write-Host "Created .env — fill API keys and Gmail App Password"
}

New-Item -ItemType Directory -Force -Path data/screenshots, data/browser_profile | Out-Null

Write-Host "==> Ollama (optional local LLM)"
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
  Write-Host "Install Ollama from https://ollama.com then run: ollama pull qwen3:1.7b"
} else {
  ollama pull qwen3:1.7b
}

uv run jobpilot init-db
Write-Host "Done. Next: edit config/profile.yaml, add data/resume.pdf, then:"
Write-Host "  uv run jobpilot ingest"
Write-Host "  uv run jobpilot dashboard"
