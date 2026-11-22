# Michal's Script Library

Personal collection of day-to-day command-line scripts, packaged so they can be
installed on any machine and run as normal commands.

## Tools

| Command | Source | What it does |
|---|---|---|
| `flac2aiff` | [`src/scriptlib/flac2aiff.py`](src/scriptlib/flac2aiff.py) | Recursively converts `.flac` files to Apple-friendly `.aif`, preserving metadata. |
| `avi2mp4` | [`src/scriptlib/avi2mp4.py`](src/scriptlib/avi2mp4.py) | Recursively transcodes `.avi` files to widely-supported `.mp4` (H.264/AAC), keeping metadata (or using the folder's YYYY-MM-DD date), then zips and deletes the originals per folder. |
| `daz-normalize` | [`src/scriptlib/daz_normalize.py`](src/scriptlib/daz_normalize.py) | Extracts DAZ Studio content archives (`.zip`/`.rar`/`.7z`), finds the DAZ content root, and normalizes/re-zips it (or merges it into a single `Content` folder) for easy install. |
| `sfera-resize` | [`src/scriptlib/sfera_resize.py`](src/scriptlib/sfera_resize.py) | Resizes `.png` picture elements into high/medium/low variants for the work element loader API. |

## Install

Requires Python 3.9+.

```bash
git clone <this-repo-url>
cd michals-script-library
./install.sh
```

This installs `flac2aiff`, `avi2mp4`, `daz-normalize`, and `sfera-resize` onto your `PATH`
(via [pipx](https://pipx.pypa.io) if available, otherwise `pip install --user`).
Run it again after pulling changes to pick up updates (`--force` reinstalls).

If you'd rather just install the Python dependencies and call the scripts
directly (no PATH commands), use:

```bash
pip install -r requirements.txt
python3 src/scriptlib/flac2aiff.py <root_folder>
python3 src/scriptlib/avi2mp4.py <root_folder>
python3 src/scriptlib/daz_normalize.py <input_dir> <output_dir>
python3 src/scriptlib/sfera_resize.py <folder>
```

### System dependencies

- **`flac2aiff`**, **`avi2mp4`** need [`ffmpeg`](https://ffmpeg.org/) on your `PATH`: `brew install ffmpeg` (macOS), `apt install ffmpeg` (Linux), or the installer from ffmpeg.org (Windows)
- **`avi2mp4`** also needs [`exiftool`](https://exiftool.org/) to carry over recording dates and camera make/model: `brew install exiftool`
- **`daz-normalize`** needs `unar` or `unrar` on your `PATH` to handle `.rar` archives: `brew install unar`

`install.sh` checks for both and tells you what's missing.

## Usage

```bash
flac2aiff /path/to/music/folder

avi2mp4 /path/to/video/folder
avi2mp4 /path/to/video/folder --metadata-fix   # copy dates/tags from originals onto existing .mp4s
avi2mp4 /path/to/video/folder --retry-error    # re-convert zipped originals with a missing/broken .mp4

daz-normalize /path/to/archives /path/to/output [--merge-into-content] [--include-promos] [--save-space]

sfera-resize /path/to/png/folder [--delete]
```

Run any command with `-h`/`--help` for the full list of options.

## Development

Editable install (changes to `src/scriptlib/*.py` take effect immediately):

```bash
pip install -e .
```

## Adding a new script

1. Add `src/scriptlib/<name>.py` with a `main()` entry point.
2. Register it under `[project.scripts]` in `pyproject.toml`.
3. Add any new dependencies to both `pyproject.toml` and `requirements.txt`.
4. Re-run `./install.sh` to pick up the new command.
