# Michal's Script Library

Personal collection of day-to-day command-line scripts, packaged so they can be
installed on any machine and run as normal commands.

## Tools

| Command | Source | What it does |
|---|---|---|
| `flac2aiff` | [`src/scriptlib/flac2aiff.py`](src/scriptlib/flac2aiff.py) | Recursively converts `.flac` files to Apple-friendly `.aif`, preserving metadata. |
| `avi2mp4` | [`src/scriptlib/avi2mp4.py`](src/scriptlib/avi2mp4.py) | Recursively transcodes `.avi` files to widely-supported `.mp4` (H.264/AAC), keeping metadata (or using the folder's YYYY-MM-DD date), then zips and deletes the originals per folder. |
| `date-fix` | [`src/scriptlib/date_fix.py`](src/scriptlib/date_fix.py) | Recursively checks photo/video dates against the file name or folder name (`(2019-04-06)`, `(2019-02)`, `(2019-06-17=22)`) and fixes wrong ones with `--fix`. |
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
python3 src/scriptlib/date_fix.py <root_folder>
python3 src/scriptlib/daz_normalize.py <input_dir> <output_dir>
python3 src/scriptlib/sfera_resize.py <folder>
```

### System dependencies

- **`flac2aiff`**, **`avi2mp4`** need [`ffmpeg`](https://ffmpeg.org/) on your `PATH`: `brew install ffmpeg` (macOS), `apt install ffmpeg` (Linux), or the installer from ffmpeg.org (Windows)
- **`avi2mp4`** also needs [`exiftool`](https://exiftool.org/) to carry over recording dates and camera make/model: `brew install exiftool`
- **`date-fix`** needs `exiftool` too
- **`daz-normalize`** needs `unar` or `unrar` on your `PATH` to handle `.rar` archives: `brew install unar`

`install.sh` checks for both and tells you what's missing.

## Usage

```bash
flac2aiff /path/to/music/folder

avi2mp4 /path/to/video/folder
avi2mp4 /path/to/video/folder --metadata-fix   # copy dates/tags from originals onto existing .mp4s
avi2mp4 /path/to/video/folder --retry-error    # re-convert zipped originals with a missing/broken .mp4

date-fix /path/to/photos          # only report wrong dates
date-fix /path/to/photos --fix    # correct them
# If several files agree on a day the folder name doesn't allow, that folder is left unchanged and
# listed. Rename it, or if the name is right:
date-fix "/path/to/photos/(2016-05-25) - Trip" --trust-folder-names --fix
date-fix /path/to/photos --ignore-scan-names   # date Skener_* files by folder, not by name
date-fix /path/to/photos --mark-undated --fix  # also rename undated archive files to #nodate_<name>
# Dates under [[Human Resources Archive]] are never changed, only listed for review if present.
# With --mark-undated --fix you are asked if dates found only in metadata are valid; "no" renames the file.
# To hide marked files in Immich, add the exclusion pattern **/#nodate_* to the external library.

daz-normalize /path/to/archives /path/to/output [--merge-into-content] [--include-promos] [--save-space]

sfera-resize /path/to/png/folder [--delete]
```

Run any command with `-h`/`--help` for the full list of options.

All commands share the same output style (from `src/scriptlib/ui.py`): a `== Section ==`
heading per phase, one numbered `[3/10]` line per item, green `✔` on success, red
`✖ ERROR` with the relevant tool output, and a `== Summary ==` that lists every error
again. Full error details go to `~/<command>_failures.txt` (cleared on each run). Exit
code is `0` with no errors, `1` if anything failed, `130` on Ctrl-C. Set `NO_COLOR=1` to
disable colors.

## Development

Editable install (changes to `src/scriptlib/*.py` take effect immediately):

```bash
pip install -e .
```

## Adding a new script

1. Add `src/scriptlib/<name>.py` with a `main()` entry point. Use the helpers in
   `ui.py` (`heading`, `counter`, `say_ok`, `Report`, `require_dir`, ...) so its output
   matches the other commands.
2. Register it under `[project.scripts]` in `pyproject.toml`.
3. Add any new dependencies to both `pyproject.toml` and `requirements.txt`.
4. Re-run `./install.sh` to pick up the new command.
