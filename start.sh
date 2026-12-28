#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PMI_PORT:-8890}"

if lsof -iTCP:"$PORT" -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo "PMI Control Platform è già attivo su http://127.0.0.1:${PORT}"
  exit 0
fi

cd "$SCRIPT_DIR"
exec "$SCRIPT_DIR/.venv/bin/uvicorn" backend.main:app --host 127.0.0.1 --port "$PORT"
