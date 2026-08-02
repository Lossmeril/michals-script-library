import argparse
import shutil
import subprocess
import zipfile
from collections import defaultdict
from pathlib import Path


def convert_file(avi_path: Path, failed_log: Path):
    """Transcode one .avi file to .mp4 next to it (same name, same folder).

    Returns True on success, False on failure, None if skipped (already converted).
    """
    out_path = avi_path.with_suffix(".mp4")

    if out_path.exists():
        print(f"Skipping (already exists): {out_path}")
        return None

    # Check the file is actually materialized on disk (catches iCloud placeholders).
    try:
        with open(avi_path, "rb"):
            pass
    except OSError:
        print(f"SKIPPING (unreadable, possibly iCloud placeholder): {avi_path}")
        with open(failed_log, "a") as log:
            log.write(f"{avi_path}\n")
        return False

    print(f"Converting: {avi_path} -> {out_path}")

    result = subprocess.run(
        [
            "ffmpeg",
            "-i", str(avi_path),
            "-c:v", "libx264",
            "-preset", "slow",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-map_metadata", "0",
            "-movflags", "+faststart",
            "-y", str(out_path),
        ],
        capture_output=True,
        text=True,
    )

    with open(failed_log, "a") as log:
        log.write(result.stderr)

    if result.returncode == 0:
        return True

    print(f"FAILED: {avi_path}")
    with open(failed_log, "a") as log:
        log.write(f"{avi_path}\n")
    out_path.unlink(missing_ok=True)
    return False


def archive_and_delete(folder: Path, avi_paths: list[Path]):
    """Zip the given originals into <folder>/AVI_originals.zip, then delete them."""
    zip_path = folder / "AVI_originals.zip"
    mode = "a" if zip_path.exists() else "w"

    with zipfile.ZipFile(zip_path, mode, zipfile.ZIP_DEFLATED) as zf:
        already_archived = set(zf.namelist()) if mode == "a" else set()
        for avi_path in avi_paths:
            if avi_path.name in already_archived:
                print(f"Already archived: {avi_path.name}")
                continue
            print(f"Archiving: {avi_path} -> {zip_path}")
            zf.write(avi_path, arcname=avi_path.name)

    for avi_path in avi_paths:
        avi_path.unlink()
        print(f"Deleted original: {avi_path}")


def main():
    parser = argparse.ArgumentParser(
        prog="avi2mp4",
        description=(
            "Recursively find .avi files under ROOT_FOLDER and transcode each one to a\n"
            "widely-supported .mp4 (H.264 video, AAC audio) next to it. Once converted,\n"
            "the original .avi files in each folder are zipped into an AVI_originals.zip\n"
            "and then deleted.\n"
            "Requires ffmpeg to be installed and on your PATH."
        ),
        epilog=(
            "Output: for each <dir>/<name>.avi found, writes <dir>/<name>.mp4. Files\n"
            "whose .mp4 already exists are skipped (conversion), but are still archived\n"
            "and deleted if the original is still present (useful for resuming an\n"
            "interrupted run). After all .avi files in a folder are processed, they are\n"
            "added to <dir>/AVI_originals.zip (one zip per folder, appended to if it\n"
            "already exists) and the loose .avi files are deleted. Failures are logged\n"
            "to ~/avi2mp4_failures.txt, which is cleared at the start of each run; a\n"
            "failed conversion leaves its .avi untouched (not zipped or deleted).\n\n"
            "Example:\n"
            "  avi2mp4 ~/Movies/Childhood"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "root_folder",
        type=Path,
        help="Folder to search recursively for .avi files",
    )
    args = parser.parse_args()

    root_dir = args.root_folder.resolve()
    failed_log = Path.home() / "avi2mp4_failures.txt"
    failed_log.write_text("")

    if not shutil.which("ffmpeg"):
        print("Error: ffmpeg is not installed or not in PATH.")
        print("Install it with: brew install ffmpeg (macOS) or see https://ffmpeg.org/download.html")
        raise SystemExit(1)

    groups: dict[Path, list[Path]] = defaultdict(list)
    for avi_path in sorted(root_dir.rglob("*")):
        if not avi_path.is_file() or avi_path.suffix.lower() != ".avi":
            continue
        groups[avi_path.parent].append(avi_path)

    count = 0
    fail_count = 0

    for folder in sorted(groups):
        to_archive = []
        for avi_path in groups[folder]:
            outcome = convert_file(avi_path, failed_log)
            if outcome is True:
                count += 1
                to_archive.append(avi_path)
            elif outcome is False:
                fail_count += 1
            else:
                # .mp4 already existed; archive/delete the leftover original too.
                to_archive.append(avi_path)

        if to_archive:
            archive_and_delete(folder, to_archive)

    print(f"Done. Converted {count}, failed {fail_count}. See {failed_log} for any failures.")


if __name__ == "__main__":
    main()
