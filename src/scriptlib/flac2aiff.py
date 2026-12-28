from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

try:
    from .ui import (Report, counter, dim, heading, interruptible, is_readable,
                     require_dir, require_tools, say, say_ok)
except ImportError:  # run directly as `python3 src/scriptlib/flac2aiff.py`
    from ui import (Report, counter, dim, heading, interruptible, is_readable,
                    require_dir, require_tools, say, say_ok)

OUT_DIR = "AIFF"


def convert_file(flac_path: Path, report: Report, prefix: str) -> str:
    """Convert one .flac to <dir>/AIFF/<name>.aif. Returns converted/skipped/failed."""
    out_dir = flac_path.parent / OUT_DIR
    out_path = out_dir / (flac_path.stem + ".aif")

    if out_path.exists():
        say(dim(f"{prefix} Skipping (already exists): {report.rel(out_path)}"))
        return "skipped"

    if not is_readable(flac_path):
        report.fail(flac_path, "unreadable (possibly an iCloud placeholder)")
        return "failed"

    say(f"{prefix} Converting {report.rel(flac_path)} → {OUT_DIR}/{out_path.name}")
    out_dir.mkdir(parents=True, exist_ok=True)
    # Write to a hidden temp file first: an interrupted run must not leave a
    # half-written .aif behind, which the next run would skip as "already exists".
    tmp_path = out_dir / f".{out_path.stem}.flac2aiff-tmp.aif"
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostdin",
            "-i", str(flac_path),
            "-c:a", "pcm_s16be",
            "-write_id3v2", "1",
            "-map_metadata", "0",
            "-id3v2_version", "3",
            "-f", "aiff", "-y", str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        tmp_path.unlink(missing_ok=True)
        report.fail(flac_path, "conversion failed", result.stderr)
        return "failed"

    tmp_path.replace(out_path)
    say_ok(f"{prefix} ✔ {out_path.name}")
    return "converted"


def main():
    parser = argparse.ArgumentParser(
        prog="flac2aiff",
        description=(
            "Recursively find .flac files under ROOT_FOLDER and convert each one to a\n"
            ".aif file (16-bit PCM, metadata and cover art preserved) that iPods/Apple\n"
            "software can play.\n"
            "Requires ffmpeg on your PATH."
        ),
        epilog=(
            "Output: for each <dir>/<name>.flac found, writes <dir>/AIFF/<name>.aif.\n"
            "Original .flac files are never modified or deleted. Files whose output\n"
            "already exists are skipped, so an interrupted run can simply be re-run\n"
            "(conversions go to a hidden temp file first, so no half-written .aif is\n"
            "ever left behind). Errors are highlighted in red and listed again at the\n"
            "end; full ffmpeg output for each failure goes to ~/flac2aiff_failures.txt\n"
            "(cleared at the start of each run).\n\n"
            "Example:\n"
            "  flac2aiff ~/Music/Albums"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("root_folder", type=Path, help="Folder to search recursively for .flac files")
    args = parser.parse_args()

    root = require_dir(args.root_folder)
    require_tools("ffmpeg")
    report = Report("flac2aiff", root)

    files = sorted(p for p in root.rglob("*")
                   if p.suffix.lower() == ".flac" and not p.name.startswith("._") and p.is_file())
    counts = {"converted": 0, "skipped": 0, "failed": 0}

    with interruptible("Finished files are kept; re-run to continue."):
        heading(f"Convert: {len(files)} .flac file(s)")
        for i, flac_path in enumerate(files, 1):
            counts[convert_file(flac_path, report, counter(i, len(files)))] += 1

    report.finish([("converted", counts["converted"]), ("skipped", counts["skipped"])])


if __name__ == "__main__":
    main()
