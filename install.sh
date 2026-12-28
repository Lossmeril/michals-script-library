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
  # pip --user puts commands in <user-base>/bin, which on macOS python.org
  # builds is ~/Library/Python/X.Y/bin, not ~/.local/bin.
  USER_BIN="$(python3 -m site --user-base)/bin"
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

if ! command -v exiftool &> /dev/null; then
  echo "  - exiftool not found (required by avi2mp4 and date-fix to read/write dates). Install with: brew install exiftool"
  echo "    (macOS) or see https://exiftool.org"
else
  echo "  - exiftool: OK"
fi

if ! command -v unar &> /dev/null && ! command -v unrar &> /dev/null; then
  echo "  - unar/unrar not found (required by daz-normalize for .rar archives). Install with: brew install unar"
else
  echo "  - unar/unrar: OK"
fi

# Make sure the commands on PATH are the ones we just installed, not an older
# copy from another Python (e.g. a pyenv or pip --user install) that shadows them.
echo
echo "Checking which copy of each command your shell will run..."
for cmd in flac2aiff avi2mp4 date-fix daz-normalize sfera-resize; do
  found="$(command -v "$cmd" || true)"
  if [ -z "$found" ]; then
    echo "  - $cmd: NOT on PATH (see the PATH note below)"
    continue
  fi
  py="$(head -1 "$found" | sed 's/^#!//')"
  mod="$("$py" -c "import scriptlib, os; print(os.path.dirname(scriptlib.__file__))" 2>/dev/null || true)"
  if [ -n "$mod" ] && cmp -s "$mod/__init__.py" "$REPO_DIR/src/scriptlib/__init__.py" \
      && cmp -s "$mod/avi2mp4.py" "$REPO_DIR/src/scriptlib/avi2mp4.py"; then
    echo "  - $cmd: OK ($found)"
  else
    echo "  - WARNING: '$cmd' on your PATH is an OLD copy: $found"
    echo "    (it runs $py). Remove it with:"
    echo "      $py -m pip uninstall -y michals-script-library"
    echo "    then run ./install.sh again."
  fi
done

echo
echo "Done. Installed commands: flac2aiff, avi2mp4, date-fix, daz-normalize, sfera-resize"
if [ -n "${USER_BIN:-}" ]; then
  case ":$PATH:" in
    *":$USER_BIN:"*) ;;
    *)
      echo
      echo "NOTE: the commands were installed to $USER_BIN, which is not on your PATH."
      echo "Add it by running:"
      echo "  echo 'export PATH=\"$USER_BIN:\$PATH\"' >> ~/.zshrc && exec zsh"
      ;;
  esac
else
  echo "If a command isn't found, run: pipx ensurepath  (then restart your shell)"
fi
