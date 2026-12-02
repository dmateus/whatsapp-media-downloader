#!/bin/bash
# Starts WhatsApp Media Downloader at http://localhost:8765
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
    echo "Python 3.9 or newer is needed. Run: xcode-select --install"
    exit 1
  fi
  echo "First run: setting up (one minute)…"
  python3 -m venv .venv
  .venv/bin/pip install -q --upgrade pip
fi
.venv/bin/pip install -q -r requirements.txt
exec .venv/bin/python -m app.server "$@"
