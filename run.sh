#!/usr/bin/env bash
# Launch the WoT Tank Workshop desktop app from the local virtualenv.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -d "$HERE/.venv" ]; then
  # shellcheck disable=SC1091
  source "$HERE/.venv/bin/activate"
else
  echo "[run] no .venv found — run ./setup.sh first." >&2
fi
# Headless machines: fall back to Qt's offscreen platform so imports still work.
if [ -z "${DISPLAY:-}" ] && [ -z "${QT_QPA_PLATFORM:-}" ]; then
  export QT_QPA_PLATFORM=offscreen
fi
exec python -m tank_workshop "$@"
