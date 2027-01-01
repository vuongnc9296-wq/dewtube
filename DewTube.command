#!/usr/bin/env zsh
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

HOST="127.0.0.1"
PORT="${DEWTUBE_PORT:-8765}"
URL="http://${HOST}:${PORT}"

echo "=================================================="
echo "  DewTube — YouTube Music → Rockbox iPod (macOS)"
echo "=================================================="

# If DewTube is already running on this port, just open the browser
if /usr/bin/curl -fsS "${URL}/api/status" >/dev/null 2>&1; then
  echo "DewTube is already running at ${URL} — opening in your browser..."
  /usr/bin/open "$URL"
  exit 0
fi

# Locate Python 3.11+
if [[ -x "/opt/homebrew/bin/python3" ]]; then
  PYTHON_BIN="/opt/homebrew/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "ERROR: Python 3 not found. Install Homebrew Python via: brew install python"
  exit 1
fi

# Check FFmpeg
if [[ -x "/opt/homebrew/bin/ffmpeg" ]]; then
  echo "✓ Found FFmpeg: /opt/homebrew/bin/ffmpeg"
elif command -v ffmpeg >/dev/null 2>&1; then
  echo "✓ Found FFmpeg: $(command -v ffmpeg)"
else
  echo "WARNING: FFmpeg was not found! Install it via:"
  echo "  brew install ffmpeg"
fi

# Bootstrap .venv on first launch if needed
if [[ ! -x ".venv/bin/uvicorn" ]]; then
  echo "Setting up local Python environment (.venv)..."
  "$PYTHON_BIN" -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi

# Open browser automatically once FastAPI responds healthy
(
  for _ in {1..40}; do
    if /usr/bin/curl -fsS "${URL}/api/status" >/dev/null 2>&1; then
      /usr/bin/open "$URL"
      exit 0
    fi
    sleep 0.3
  done
) &
OPENER_PID=$!

cleanup() {
  kill "$OPENER_PID" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

echo "Starting DewTube on ${URL} (press Ctrl+C to stop)..."
exec .venv/bin/uvicorn dewtube.main:app --host "$HOST" --port "$PORT"
