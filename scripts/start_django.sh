#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "[ERROR] Missing .venv/bin/python. Create venv and install requirements first."
  exit 1
fi

if ! .venv/bin/python manage.py check >/dev/null; then
  echo "[ERROR] Django check failed. Fix settings/migrations first."
  exit 1
fi

exec .venv/bin/python manage.py runserver 0.0.0.0:8000 --noreload
