#!/usr/bin/env bash
# Thin wrapper: prefetch BabelDOC assets via p0_babeldoc_verify scripts.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${BABELDOC_PYTHON:-}"
if [[ -z "$PY" ]]; then
  if [[ -x "$ROOT/p0_babeldoc_verify/.venv/bin/python" ]]; then
    PY="$ROOT/p0_babeldoc_verify/.venv/bin/python"
  elif [[ -x "$ROOT/p0_babeldoc_verify/.venv/Scripts/python.exe" ]]; then
    PY="$ROOT/p0_babeldoc_verify/.venv/Scripts/python.exe"
  else
    echo "Set BABELDOC_PYTHON or create p0_babeldoc_verify/.venv" >&2
    exit 1
  fi
fi
echo "Using: $PY"
"$PY" "$ROOT/p0_babeldoc_verify/prefetch_assets.py" "$@"
if [[ -f "$ROOT/p0_babeldoc_verify/download_modelscope_assets.py" ]]; then
  "$PY" "$ROOT/p0_babeldoc_verify/download_modelscope_assets.py" || true
fi
echo "Prefetch done. For production set BABELDOC_REQUIRE_REAL_TIKTOKEN=1"
