#!/bin/sh
# Article Radar on Linux (and macOS): the same as run.bat on Windows.
# Set up ~/.article-radar-venv on first use. Later launches skip pip when the environment is current.
cd "$(dirname "$0")" || exit 1

VENV="$HOME/.article-radar-venv"
PY="$VENV/bin/python"

if [ ! -x "$PY" ] || ! "$PY" -c 'import sys; sys.exit(sys.prefix == sys.base_prefix)' >/dev/null 2>&1; then
  if ! command -v python3 >/dev/null 2>&1; then
    echo "Python 3 is not installed. On Ubuntu/Debian: sudo apt install python3 python3-venv"
    exit 1
  fi
  echo "Preparing the Python environment in $VENV ..."
  python3 -m venv "$VENV" || { echo "Could not create it. On Ubuntu/Debian: sudo apt install python3-venv"; exit 1; }
fi
"$PY" env_setup.py || exit 1

exec "$PY" app.py
