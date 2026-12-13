#!/usr/bin/env bash
# Lanceur : ./coach.sh report  (ou alias coach="$HOME/dev/running/coach.sh")
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$DIR/.venv/bin/python"
[ -x "$PY" ] || PY="python3"
PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}" exec "$PY" -m coach "$@"
