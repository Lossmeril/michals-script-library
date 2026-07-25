import argparse
import shutil
import subprocess
from pathlib import Path


def convert_file(flac_path: Path, failed_log: Path):
    """Convert one .flac file to .aif next to it (in an AIFF subfolder).

    Returns True on success, False on failure, None if skipped (already converted).
    """
    outdir = flac_path.parent / "AIFF"
    out_path = outdir / (flac_path.stem + ".aif")
    outdir.mkdir(parents=True, exist_ok=True)

    if out_path.exists():
        print(f"Skipping (already exists): {out_path}")
        return None

    # Check the file is actually materialized on disk (catches iCloud placeholders).
    try:
        with open(flac_path, "rb"):
            pass
    except OSError:
        print(f"SKIPPING (unreadable, possibly iCloud placeholder): {flac_path}")
        with open(failed_log, "a") as log:
            log.write(f"{flac_path}\n")
        return False

    print(f"Converting: {flac_path} -> {out_path}")

    result = subprocess.run(
        [
            "ffmpeg",
            "-i", str(flac_path),
            "-c:a", "pcm_s16be",
            "-write_id3v2", "1",
            "-map_metadata", "0",
            "-id3v2_version", "3",
            "-y", str(out_path),
        ],
        capture_output=True,
        text=True,
    )

    with open(failed_log, "a") as log:
        log.write(result.stderr)

    if result.returncode == 0:
        return True

    print(f"FAILED: {flac_path}")
    with open(failed_log, "a") as log:
        log.write(f"{flac_path}\n")
    out_path.unlink(missing_ok=True)
    return False


def main():
    parser = argparse.ArgumentParser(
        prog="flac2aiff",
        description=(
            "Recursively find .flac files under ROOT_FOLDER and convert each one to a\n"
            ".aif file (16-bit PCM, metadata preserved) that iPods/Apple software can play.\n"
            "Requires ffmpeg to be installed and on your PATH."
        ),
        epilog=(
            "Output: for each <dir>/<name>.flac found, writes <dir>/AIFF/<name>.aif.\n"
            "Original .flac files are never modified or deleted. Files whose output\n"
            "already exists are skipped. Failures (including unreadable/iCloud-\n"
            "placeholder files) are logged to ~/flac2aiff_failures.txt, which is\n"
            "cleared at the start of each run.\n\n"
            "Example:\n"
            "  flac2aiff ~/Music/Albums"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "root_folder",
        type=Path,
        help="Folder to search recursively for .flac files",
    )
    args = parser.parse_args()

    root_dir = args.root_folder.resolve()
    failed_log = Path.home() / "flac2aiff_failures.txt"
    failed_log.write_text("")

    if not shutil.which("ffmpeg"):
        print("Error: ffmpeg is not installed or not in PATH.")
        print("Install it with: brew install ffmpeg (macOS) or see https://ffmpeg.org/download.html")
        raise SystemExit(1)

    count = 0
    fail_count = 0

    for flac_path in sorted(root_dir.rglob("*")):
        if not flac_path.is_file() or flac_path.suffix.lower() != ".flac":
            continue
        outcome = convert_file(flac_path, failed_log)
        if outcome is True:
            count += 1
        elif outcome is False:
            fail_count += 1

    print(f"Done. Converted {count}, failed {fail_count}. See {failed_log} for any failures.")


if __name__ == "__main__":
    main()
