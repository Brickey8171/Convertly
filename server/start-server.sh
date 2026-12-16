#!/usr/bin/env bash
# Convertly download server for macOS / Linux
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Creating Python environment (first start only)..."
  python3 -m venv .venv
fi
echo "Installing / updating yt-dlp and friends..."
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -U -r requirements.txt
echo "Leave this running while you use Convertly. Press Ctrl+C to stop."
exec .venv/bin/python app.py
