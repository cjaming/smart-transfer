#!/usr/bin/env bash
# Start the Flask API (non-daemonizing; stays attached).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/backend"

if [ ! -x "$ROOT/backend/.venv/bin/python" ]; then
  echo "backend/.venv missing; run bash .cursor/install.sh first" >&2
  exit 1
fi

# app.py calls load_dotenv(override=True), so exported vars lose to backend/.env.
# Keep the API reachable from Cloud Agent port forwarding and the static UI.
export FLASK_HOST="${FLASK_HOST:-0.0.0.0}"
export FLASK_PORT="${FLASK_PORT:-5000}"
if [ -f .env ]; then
  python3 - <<'PY'
from pathlib import Path
import os
p = Path(".env")
host = os.environ.get("FLASK_HOST", "0.0.0.0")
port = os.environ.get("FLASK_PORT", "5000")
lines, seen_host, seen_port = [], False, False
for line in p.read_text().splitlines():
    if line.startswith("FLASK_HOST="):
        lines.append(f"FLASK_HOST={host}")
        seen_host = True
    elif line.startswith("FLASK_PORT="):
        lines.append(f"FLASK_PORT={port}")
        seen_port = True
    else:
        lines.append(line)
if not seen_host:
    lines.append(f"FLASK_HOST={host}")
if not seen_port:
    lines.append(f"FLASK_PORT={port}")
p.write_text("\n".join(lines) + "\n")
PY
fi

exec "$ROOT/backend/.venv/bin/python" app.py
