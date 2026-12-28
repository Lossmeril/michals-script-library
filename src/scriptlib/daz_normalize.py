from __future__ import annotations  # `Path | None` hints on Python 3.9

import argparse
import shutil
import tempfile
import zipfile
from pathlib import Path

import py7zr
import rarfile

try:
    from .ui import (Report, counter, dim, heading, interruptible, require_dir, say,
                     say_ok, say_warn, status)
except ImportError:  # run directly as `python3 src/scriptlib/daz_normalize.py`
    from ui import (Report, counter, dim, heading, interruptible, require_dir, say,
                    say_ok, say_warn, status)

# -------------------------
# Configuration
# -------------------------
DAZ_FOLDERS = ["data", "People", "Props", "Runtime", "Environments", "Scenes"]
PROMO_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".pdf", ".txt", ".doc", ".docx", ".rtf"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z"}
JUNK_NAMES = {"__MACOSX", ".DS_Store"}


def _is_junk(p: Path, root: Path) -> bool:
    """macOS metadata (__MACOSX/, ._files, .DS_Store) that archives often carry."""
    parts = p.relative_to(root).parts
    return any(part in JUNK_NAMES or part.startswith("._") for part in parts)


# -------------------------
# Archive Extraction Helpers
# -------------------------
def extract_archive(archive_path: Path, dest_dir: Path):
    """Extract a zip, rar, or 7z archive into dest_dir. Raises on any failure."""
    ext = archive_path.suffix.lower()
    if ext == ".zip":
        with zipfile.ZipFile(archive_path, "r") as z:
            z.extractall(dest_dir)
    elif ext == ".rar":
        with rarfile.RarFile(archive_path, "r") as r:
            r.extractall(dest_dir)
    elif ext == ".7z":
        with py7zr.SevenZipFile(archive_path, "r") as z:
            z.extractall(dest_dir)
    else:
        raise ValueError(f"unsupported archive type: {archive_path.suffix}")


def extract_nested_archives(root: Path) -> list[str]:
    """Extract archives-within-archives under `root` until none are left.

    Returns the names of nested archives that could not be extracted (they are
    left in place and not retried, so a broken one can't cause an endless loop).
    """
    broken: set[Path] = set()
    while True:
        archives = sorted(
            p for p in root.rglob("*")
            if p.suffix.lower() in ARCHIVE_EXTS and p.is_file()
            and p not in broken and not _is_junk(p, root)
        )
        if not archives:
            return sorted(p.name for p in broken)
        for archive in archives:
            say(dim(f"    Extracting nested archive: {archive.relative_to(root)}"))
            try:
                extract_archive(archive, archive.parent)
            except Exception as e:
                say_warn(f"could not extract nested archive {archive.name}: {e}")
                broken.add(archive)
                continue
            archive.unlink(missing_ok=True)


# -------------------------
# DAZ Root Finder
# -------------------------
def find_daz_root(root: Path) -> Path | None:
    """
    Detects the DAZ Studio content root in `root`: the shallowest folder that
    directly contains one of DAZ_FOLDERS (Runtime, People, data, ...).
    """
    daz_folders = {f.lower() for f in DAZ_FOLDERS}
    candidates = [root] + sorted(
        (p for p in root.rglob("*") if p.is_dir() and not _is_junk(p, root)),
        key=lambda p: (len(p.parts), str(p)),
    )
    for path in candidates:
        subdirs = {p.name.lower() for p in path.iterdir() if p.is_dir()}
        if daz_folders & subdirs:
            return path
    return None


# -------------------------
# Copy + Normalize
# -------------------------
def copy_daz_root(source_root: Path, output_dir: Path, include_promos: bool):
    """Copy the DAZ content from source_root to output_dir."""
    ignore = shutil.ignore_patterns("__MACOSX", ".DS_Store", "._*")
    for item in source_root.iterdir():
        if item.name in JUNK_NAMES or item.name.startswith("._"):
            continue
        if not include_promos and item.is_file() and item.suffix.lower() in PROMO_EXTS:
            continue
        dest = output_dir / item.name
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True, ignore=ignore)
        else:
            shutil.copy2(item, dest)


def output_names(archives: list[Path]) -> dict[Path, str]:
    """<stem>_normalized, made unique when e.g. Foo.zip and Foo.rar both exist."""
    stems = [a.stem.lower() for a in archives]
    return {a: (f"{a.stem}_{a.suffix.lstrip('.').lower()}" if stems.count(a.stem.lower()) > 1
                else a.stem) + "_normalized"
            for a in archives}


# -------------------------
# Main Processing Logic
# -------------------------
def process_archive(archive_path: Path, output_dir: Path, out_name: str, report: Report,
                    prefix: str, include_promos: bool, keep_temp: bool,
                    merge_into_content: bool, save_space: bool) -> bool:
    say(f"{prefix} Processing {archive_path.name}")
    tempdir = Path(tempfile.mkdtemp(prefix="daz-normalize-"))
    try:
        status(f"{prefix} Extracting {archive_path.name}…")
        try:
            extract_archive(archive_path, tempdir)
        except Exception as e:
            report.fail(archive_path, "could not extract", f"{type(e).__name__}: {e}")
            return False
        broken = extract_nested_archives(tempdir)

        daz_root = find_daz_root(tempdir)
        if not daz_root:
            top = ", ".join(sorted(p.name for p in tempdir.iterdir())) or "(empty)"
            report.fail(archive_path, "no DAZ content folder found", f"Top level contains: {top}")
            return False
        say(dim(f"    DAZ root: {daz_root.relative_to(tempdir) if daz_root != tempdir else '(archive root)'}"))

        if merge_into_content:
            content_dir = output_dir / "Content"
            content_dir.mkdir(parents=True, exist_ok=True)
            copy_daz_root(daz_root, content_dir, include_promos)
            result = f"merged into {content_dir}"
        else:
            cleaned_dir = output_dir / out_name
            if cleaned_dir.exists():
                shutil.rmtree(cleaned_dir)
            cleaned_dir.mkdir(parents=True)
            try:
                copy_daz_root(daz_root, cleaned_dir, include_promos)
                zip_path = shutil.make_archive(str(cleaned_dir), "zip", cleaned_dir)
            finally:
                shutil.rmtree(cleaned_dir, ignore_errors=True)
            result = Path(zip_path).name

        if broken:
            # Output was written, but it is missing whatever was in the broken
            # nested archives, so count it as a failure and keep the source.
            report.fail(archive_path, "incomplete: nested archive(s) failed to extract",
                        "\n".join(broken))
            say_warn(f"wrote {result} anyway; source kept")
            return False

        say_ok(f"{prefix} ✔ {archive_path.name} → {result}")
        if save_space:
            archive_path.unlink(missing_ok=True)
            say(dim(f"    Deleted source: {archive_path.name}"))
        return True
    except Exception as e:  # e.g. disk full while copying: report, move on
        report.fail(archive_path, "failed", f"{type(e).__name__}: {e}")
        return False
    finally:
        if keep_temp:
            say(dim(f"    Kept temp folder: {tempdir}"))
        else:
            shutil.rmtree(tempdir, ignore_errors=True)


# -------------------------
# CLI Entry Point
# -------------------------
def main():
    parser = argparse.ArgumentParser(
        prog="daz-normalize",
        description=(
            "Normalize DAZ Studio asset archives (.zip/.rar/.7z, including nested\n"
            "archives-within-archives) into a consistent folder structure. For each\n"
            "archive in INPUT_DIR, extracts it, locates the DAZ content root (a folder\n"
            f"directly containing one of: {', '.join(DAZ_FOLDERS)}),\n"
            "and copies that content into OUTPUT_DIR.\n"
            "Requires unar or unrar on your PATH for .rar archives."
        ),
        epilog=(
            "Default behavior: each archive becomes its own\n"
            "OUTPUT_DIR/<archive-name>_normalized.zip, ready to unzip straight into a\n"
            "DAZ content library. Promo images/docs/PDFs are stripped out by default,\n"
            "as are macOS metadata files (__MACOSX, ._*, .DS_Store). With --save-space,\n"
            "a source archive is only deleted if it was normalized completely. Errors\n"
            "are highlighted in red and listed again at the end; details go to\n"
            "~/daz-normalize_failures.txt (cleared at the start of each run).\n\n"
            "Examples:\n"
            "  # Produce one normalized .zip per input archive\n"
            "  daz-normalize ~/Downloads/DAZ-archives ~/Downloads/DAZ-normalized\n\n"
            "  # Merge everything straight into a single ready-to-use Content/ folder\n"
            "  daz-normalize ~/Downloads/DAZ-archives ~/DAZ3D/MyLibrary --merge-into-content\n\n"
            "  # Also delete each source archive once it's been normalized\n"
            "  daz-normalize ~/Downloads/DAZ-archives ~/Downloads/DAZ-normalized --save-space"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "input_dir",
        type=Path,
        help="Directory containing the .zip/.rar/.7z archives to normalize (not searched recursively)"
    )
    parser.add_argument(
        "output_dir",
        type=Path,
        help="Directory to write normalized output into; created if it doesn't exist"
    )
    parser.add_argument(
        "--include-promos",
        action="store_true",
        help=f"Keep promo/doc files ({', '.join(sorted(PROMO_EXTS))}) instead of stripping them out"
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="Don't delete the temporary extraction folder after processing each archive (for debugging)"
    )
    parser.add_argument(
        "--merge-into-content",
        action="store_true",
        help=(
            "Merge every archive's content into one shared OUTPUT_DIR/Content folder "
            "(instead of one normalized .zip per archive) for direct DAZ installation"
        )
    )
    parser.add_argument(
        "--save-space",
        action="store_true",
        help="Delete each source archive from INPUT_DIR after it's been successfully normalized"
    )
    args = parser.parse_args()

    input_dir = require_dir(args.input_dir, "input folder")
    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    report = Report("daz-normalize", input_dir)

    archives = sorted(
        f for f in input_dir.iterdir()
        if f.is_file() and f.suffix.lower() in ARCHIVE_EXTS and not f.name.startswith("._")
    )
    if any(a.suffix.lower() == ".rar" for a in archives) and not (
            shutil.which("unar") or shutil.which("unrar")):
        say_warn("unar/unrar not found: .rar archives will fail. Install with: brew install unar")
    names = output_names(archives)

    done = 0
    with interruptible("Finished archives are kept; re-run to continue."):
        heading(f"Normalize: {len(archives)} archive(s) → {output_dir}")
        for i, archive in enumerate(archives, 1):
            done += process_archive(
                archive, output_dir, names[archive], report, counter(i, len(archives)),
                include_promos=args.include_promos,
                keep_temp=args.keep_temp,
                merge_into_content=args.merge_into_content,
                save_space=args.save_space,
            )

    report.finish([("normalized", done)])


if __name__ == "__main__":
    main()
