#!/usr/bin/env bash
# Create a virtual environment with a supported Python (3.10-3.14) and
# install the runtime dependencies from requirements.txt.
# Set PYTHON=/path/to/python to force a specific interpreter.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  # Prefer the newest supported interpreter available.
  for candidate in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      version="$("$candidate" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo 0.0)"
      case "$version" in
        3.10|3.11|3.12|3.13|3.14) PY="$candidate"; break;;
      esac
    fi
  done
fi
if [ -z "$PY" ]; then
  echo "[setup] no Python 3.10-3.14 found; install one and retry (or set PYTHON=...)." >&2
  exit 1
fi
VENV="$HERE/.venv"

echo "[setup] using interpreter: $($PY --version 2>&1 || echo "$PY")"
"$PY" -m venv "$VENV"
# shellcheck disable=SC1091
source "$VENV/bin/activate"
python -m pip install --upgrade pip wheel setuptools
python -m pip install -r "$HERE/requirements.txt"
echo "[setup] done. Virtual environment at: $VENV"
echo "[setup] launch with: ./run.sh   (or: source $VENV/bin/activate && python -m tank_workshop)"
