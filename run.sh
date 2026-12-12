#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if command -v python3 >/dev/null 2>&1; then
  PYTHON="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON="python"
else
  echo "Python was not found. Install Python 3.12+ and make sure python3 or python is on PATH." >&2
  exit 1
fi

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  echo "Creating virtual environment in .venv ..."
  "$PYTHON" -m venv .venv
fi

VENV_PY="$ROOT/.venv/bin/python"

echo "Installing dependencies ..."
"$VENV_PY" -m pip install -q -r requirements.txt

if [ ! -f "$ROOT/data/sample/sales_2024_2025.csv" ]; then
  echo "Generating demo dataset ..."
  "$VENV_PY" scripts/generate_sample_data.py
fi

echo "Starting Thiranex dashboard at http://127.0.0.1:8000"
exec "$VENV_PY" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
