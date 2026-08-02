#!/usr/bin/env bash
# Installs all commands in this repo onto your PATH.
#
# Usage: ./install.sh
#
# Prefers pipx (isolated venv, no dependency conflicts with other tools).
# Falls back to `pip install --user` if pipx isn't available.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

echo "Installing michals-script-library from $REPO_DIR"

if command -v pipx &> /dev/null; then
  pipx install --force .
elif command -v pip3 &> /dev/null; then
  echo "pipx not found, falling back to 'pip3 install --user'."
  echo "(Install pipx for cleaner, isolated installs: brew install pipx)"
  pip3 install --user --force-reinstall .
else
  echo "Error: neither pipx nor pip3 found. Install Python 3 first." >&2
  exit 1
fi

echo
echo "Checking optional system dependencies..."

if ! command -v ffmpeg &> /dev/null; then
  echo "  - ffmpeg not found (required by flac2aiff, avi2mp4). Install with: brew install ffmpeg (macOS),"
  echo "    apt install ffmpeg (Linux), or see https://ffmpeg.org/download.html (Windows)"
else
  echo "  - ffmpeg: OK"
fi

if ! command -v unar &> /dev/null && ! command -v unrar &> /dev/null; then
  echo "  - unar/unrar not found (required by daz-normalize for .rar archives). Install with: brew install unar"
else
  echo "  - unar/unrar: OK"
fi

echo
echo "Done. Installed commands: flac2aiff, avi2mp4, daz-normalize, sfera-resize"
echo "If a command isn't found, make sure pipx's bin dir (or ~/.local/bin) is on your PATH,"
echo "then restart your shell or run: pipx ensurepath"
