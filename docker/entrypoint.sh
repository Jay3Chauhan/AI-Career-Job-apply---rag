#!/usr/bin/env bash
set -euo pipefail

cd /app
uv run jobpilot init-db || true

case "${1:-dashboard}" in
  dashboard)
    exec uv run jobpilot dashboard --host 0.0.0.0 --port 8080
    ;;
  scheduler)
    # Run dashboard in background + blocking scheduler
    uv run jobpilot dashboard --host 0.0.0.0 --port 8080 &
    exec uv run jobpilot scheduler
    ;;
  apply|discover|match|ingest|status)
    exec uv run jobpilot "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
