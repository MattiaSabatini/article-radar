#!/bin/sh
# Article Radar on Linux (and macOS): the same as run.bat on Windows.
# The first time it creates a Python environment in ~/.article-radar-venv and installs the requirements
# (torch in its CPU-only version: much smaller, and the app does not use a graphics card); then it starts
# the app and opens it in the browser. The app quits by itself when you close the browser page.
cd "$(dirname "$0")" || exit 1

VENV="$HOME/.article-radar-venv"
PY="$VENV/bin/python"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is not installed. On Ubuntu/Debian: sudo apt install python3 python3-venv"
  exit 1
fi
if [ ! -x "$PY" ]; then
  echo "Creating the Python environment in $VENV ..."
  python3 -m venv "$VENV" || { echo "Could not create it. On Ubuntu/Debian: sudo apt install python3-venv"; exit 1; }
fi
"$PY" -m pip install --upgrade pip
if [ "$(uname)" = "Linux" ] && ! "$PY" -c "import torch" >/dev/null 2>&1; then
  "$PY" -m pip install torch --index-url https://download.pytorch.org/whl/cpu || exit 1
fi
"$PY" -m pip install -r requirements.txt || { echo; echo "Installation failed, check the error above."; exit 1; }

exec "$PY" app.py
