#!/usr/bin/env bash
# Idempotent Cloud Agent / local bootstrap for the Flask backend.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! python3 -c "import ensurepip" 2>/dev/null; then
  sudo apt-get update -qq
  sudo apt-get install -y -qq python3.12-venv python3-pip
fi

if [ ! -x backend/.venv/bin/python ]; then
  python3 -m venv backend/.venv
fi

backend/.venv/bin/python -m pip install --upgrade pip
backend/.venv/bin/python -m pip install -r backend/requirements.txt

if [ ! -f backend/.env ]; then
  cp backend/.env.example backend/.env
fi
# Cloud Agents need the API on 0.0.0.0; keep an existing custom host if already set.
if grep -q '^FLASK_HOST=127.0.0.1' backend/.env; then
  sed -i 's/^FLASK_HOST=127.0.0.1/FLASK_HOST=0.0.0.0/' backend/.env
fi

backend/.venv/bin/python -c "import flask, flask_cors, dotenv, fitz, docx, openpyxl, pptx; print('backend deps ok')"
