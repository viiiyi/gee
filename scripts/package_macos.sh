#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ ! -d ".venv" ]]; then
  echo "Missing .venv. Create environment first."
  exit 1
fi

source .venv/bin/activate
python -m pip install --upgrade pyinstaller

pyinstaller \
  --noconfirm \
  --windowed \
  --name "EE Desktop" \
  --collect-all PySide6 \
  --collect-all ee \
  --collect-all googleapiclient \
  --collect-all google_auth_oauthlib \
  app/main.py

echo "Build complete: dist/EE Desktop.app"
