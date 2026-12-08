#!/usr/bin/env bash
set -euo pipefail

export DISPLAY="${DISPLAY:-:99}"

# Start virtual framebuffer for headful Chrome
if ! pgrep -x Xvfb >/dev/null 2>&1; then
  Xvfb "$DISPLAY" -screen 0 1920x1080x24 -ac +extension GLX +render -noreset &
  sleep 1
fi

# VNC + noVNC for live browser takeover
if ! pgrep -x x11vnc >/dev/null 2>&1; then
  x11vnc -display "$DISPLAY" -forever -shared -rfbport 5900 -nopw -quiet &
fi
if ! pgrep -f "websockify.*6080" >/dev/null 2>&1; then
  websockify --web=/usr/share/novnc 6080 localhost:5900 &
fi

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
