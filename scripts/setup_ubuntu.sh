#!/usr/bin/env bash
# One-shot setup for Ubuntu 24.04+ 24/7 host (Intel i3 / 16GB OK).
set -euo pipefail

echo "==> JobPilot Ubuntu setup"

if ! command -v docker >/dev/null 2>&1; then
  echo "Installing Docker..."
  curl -fsSL https://get.docker.com | sh
  sudo usermod -aG docker "$USER" || true
fi

if ! command -v docker compose >/dev/null 2>&1 && ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose plugin missing; install docker-compose-plugin"
  sudo apt-get update && sudo apt-get install -y docker-compose-plugin
fi

if ! command -v tailscale >/dev/null 2>&1; then
  echo "Installing Tailscale (optional remote access)..."
  curl -fsSL https://tailscale.com/install.sh | sh
  echo "Run: sudo tailscale up"
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env — edit API keys, Gmail App Password, COMMON_PASSWORD"
fi

mkdir -p data/screenshots data/browser_profile
touch data/screenshots/.gitkeep data/browser_profile/.gitkeep

echo "==> Building and starting containers"
docker compose up -d --build

echo "==> Pulling local LLM (qwen3:1.7b) via ollama-init"
docker compose logs -f ollama-init || true

echo ""
echo "Dashboard: http://127.0.0.1:8080"
echo "Live browser (noVNC): http://127.0.0.1:6080"
echo "Put resume at data/resume.pdf and portfolio at data/portfolio.pdf"
echo "Then: docker compose exec jobpilot uv run jobpilot ingest"
echo "Done."
