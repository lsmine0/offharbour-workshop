#!/usr/bin/env bash
# Create a Python 3.11 virtual environment and install the exact dependencies
# the original WoT_Workshop bundle was frozen with.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-python3.11}"
VENV="$HERE/.venv"

echo "[setup] using interpreter: $($PY --version 2>&1 || echo "$PY")"
"$PY" -m venv "$VENV"
# shellcheck disable=SC1091
source "$VENV/bin/activate"
python -m pip install --upgrade pip wheel setuptools
python -m pip install -r "$HERE/requirements.txt"
echo "[setup] done. Virtual environment at: $VENV"
echo "[setup] launch with: ./run.sh   (or: source $VENV/bin/activate && python -m tank_workshop)"
