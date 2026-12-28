from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Iterable, Optional

try:
    from .avi2mp4 import (EXIFTOOL_COMMON, FILENAME_DT_RE, FULL_DATE_RE, MONTH_DATE_RE, MP4_DATE_TAGS,
                          YEAR_DATE_RE, _clamped, _plausible, parse_date, to_exif)
    from .ui import (Report, ask, clear_status, counter, dim, heading, interruptible, is_readable,
                     require_dir, require_tools, say, say_info, say_ok, say_warn, status, yellow)
except ImportError:  # run directly as `python3 src/scriptlib/date_fix.py`
    from avi2mp4 import (EXIFTOOL_COMMON, FILENAME_DT_RE, FULL_DATE_RE, MONTH_DATE_RE, MP4_DATE_TAGS,
                         YEAR_DATE_RE, _clamped, _plausible, parse_date, to_exif)
    from ui import (Report, ask, clear_status, counter, dim, heading, interruptible, is_readable,
                    require_dir, require_tools, say, say_info, say_ok, say_warn, status, yellow)

TMP_MARK = ".date-fix-tmp"
READ_BATCH = 100

EXIF_PHOTOS = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".tif", ".tiff", ".webp",
               ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".pef"}
XMP_PHOTOS = {".gif"}
QT_VIDEOS = {".mp4", ".mov", ".m4v", ".3gp"}
# exiftool can't write metadata into these, so only their file date can be fixed.
FILE_DATE_ONLY = {".avi", ".mkv", ".mts", ".m2ts", ".mpg", ".mpeg", ".wmv", ".webm", ".bmp"}
MEDIA_EXTS = EXIF_PHOTOS | XMP_PHOTOS | QT_VIDEOS | FILE_DATE_ONLY

# Scanner apps name files after the day of scanning, not the day of the event.
SCAN_PREFIXES = ("skener",)

# App-managed packages: changing files inside them can corrupt the library.
SKIP_PACKAGES = {".photoslibrary", ".aplibrary", ".migratedphotolibrary", ".lrdata", ".fcpbundle",
                 ".imovielibrary"}

# Unsorted files grouped by person, not by event. Dates in here are never changed: files
# with a date in their name or metadata are listed for review, the rest are left out.
# With --mark-undated the rest are renamed with NODATE_PREFIX, and so are files whose only
# date is in the metadata if the user says that date is not valid.
REVIEW_ONLY_FOLDERS = {"[[Human Resources Archive]]"}
NODATE_PREFIX = "#nodate_"

# Most trusted first. CreationDate (iPhone videos) carries the local timezone, so it
# goes before the UTC-based QuickTime dates.
READ_TAGS = ("DateTimeOriginal", "CreationDate", "CreateDate", "DateCreated",
             "MediaCreateDate", "TrackCreateDate")
XMP_TAGS = ("XMP-exif:DateTimeOriginal", "XMP-xmp:CreateDate", "XMP-photoshop:DateCreated")
# Converted videos may carry a second copy of the date here. It is only kept in step with
# the others, never trusted as a source.
CONTENT_DATE = "ItemList:ContentCreateDate"
EXIF_TAGS = ("ExifIFD:DateTimeOriginal", "ExifIFD:CreateDate", "IFD0:ModifyDate")


# --------------------------------------------------------------------------- #
# What the names say
# --------------------------------------------------------------------------- #

@dataclass
class Span:
    """The days a folder or file name allows, both ends included."""
    first: date
    last: date
    source: str
    exact: Optional[datetime] = None  # set when a file name also contains the time
    folder: Optional[Path] = None  # the dated folder, if the span comes from one

    def contains(self, dt: datetime, tolerance: timedelta = timedelta(0)) -> bool:
        if self.exact is not None and tolerance:
            return abs(dt - self.exact) <= tolerance
        start = datetime.combine(self.first, time())
        end = datetime.combine(self.last, time()) + timedelta(days=1)
        return start - tolerance <= dt < end + tolerance

    def __str__(self) -> str:
        if self.exact:
            return f"{self.exact:%Y-%m-%d %H:%M}"
        return str(self.first) if self.first == self.last else f"{self.first} to {self.last}"


# 2019-06-17=22, 2019-06-28=07-02, 2019-12-30=2020-01-02
DAY_RANGE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})-(\d{2})-(\d{2})\s*=\s*(?:(?:(\d{4})-)?(\d{2})-)?(\d{2})(?![\d=-])")
# 2019-06=08, 2019-12=2020-01
MONTH_RANGE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})-(\d{2})\s*=\s*(?:(\d{4})-)?(\d{2})(?![\d=-])")
ANY_RANGE_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}-\d{2}(?:-\d{2})?\s*=")


def month_end(y: int, m: int) -> date:
    return date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)


def folder_span(name: str) -> Optional[Span]:
    """Days covered by a folder name; ValueError if it has a range that makes no sense."""
    if ANY_RANGE_RE.search(name):
        m = DAY_RANGE_RE.search(name)
        if m:
            y, mo, d, y2, mo2, d2 = m.groups()
            first = date(int(y), int(mo), int(d))
            last = date(int(y2 or y), int(mo2 or mo), int(d2))
        else:
            m = MONTH_RANGE_RE.search(name)
            if not m:
                raise ValueError("unrecognized date range")
            y, mo, y2, mo2 = m.groups()
            first = date(int(y), int(mo), 1)
            last = month_end(int(y2 or y), int(mo2))
        if last < first:
            raise ValueError("date range ends before it starts")
        return Span(first, last, "folder name")

    for m in FULL_DATE_RE.finditer(name):
        dt = _clamped(int(m.group(1)), int(m.group(3)), int(m.group(4)))
        if dt:
            return Span(dt.date(), dt.date(), "folder name")
    for m in MONTH_DATE_RE.finditer(name):
        y, mo = int(m.group(1)), int(m.group(2))
        if _plausible(datetime(y, mo, 1)):
            return Span(date(y, mo, 1), month_end(y, mo), "folder name")
    m = YEAR_DATE_RE.search(name)
    if m and _plausible(datetime(int(m.group(1)), 1, 1)):
        y = int(m.group(1))
        return Span(date(y, 1, 1), date(y, 12, 31), "folder name")
    return None


def file_span(stem: str) -> Optional[Span]:
    """Date(-time) in a file name: IMG_20190406_101112, 2019-04-06 at 10.11.12, ..."""
    for m in FILENAME_DT_RE.finditer(stem.replace(" at ", "_")):
        y, mo, d = int(m.group(1)), int(m.group(3)), int(m.group(4))
        clock = (int(m.group(5)), int(m.group(7)), int(m.group(8))) if m.group(5) else ()
        dt = _clamped(y, mo, d, *clock)
        if dt:
            return Span(dt.date(), dt.date(), "file name", dt if clock else None)
    return None


class FolderDates:
    """Date of the nearest dated folder, looking from a file's folder up to the root."""

    def __init__(self, root: Path, report: Report):
        self.root, self.report = root, report
        self.cache: dict[Path, Optional[Span]] = {}

    def get(self, folder: Path) -> Optional[Span]:
        if folder not in self.cache:
            try:
                span = folder_span(folder.name)
                if span:
                    span.folder = folder
                # What's above a review-only folder says nothing about the files in it.
                if (span is None and folder != self.root
                        and folder.name not in REVIEW_ONLY_FOLDERS):
                    span = self.get(folder.parent)
            except ValueError as e:
                self.report.fail(folder, f"can't use the date in the folder name ({e})")
                span = None
            self.cache[folder] = span
        return self.cache[folder]


# --------------------------------------------------------------------------- #
# What the files say
# --------------------------------------------------------------------------- #

def wall_clock(value: str) -> Optional[datetime]:
    """The local time a tag shows. Offsets are dropped (the time is already local to
    where it was taken); only explicit UTC ("Z") is converted to this computer's zone."""
    dt = parse_date(value)
    if dt is None or dt.tzinfo is None:
        return dt
    if value.strip().upper().endswith("Z"):
        dt = dt.astimezone()
    return dt.replace(tzinfo=None)


def read_tags(paths: list[Path]) -> dict[Path, dict]:
    """Date tags of many files at once (one exiftool start per file would be slow)."""
    out: dict[Path, dict] = {}
    for i in range(0, len(paths), READ_BATCH):
        if len(paths) > 1:
            status(f"Reading dates… {i}/{len(paths)}")
        result = subprocess.run(
            ["exiftool", "-j", "-a", "-G1", *EXIFTOOL_COMMON, *(f"-{t}" for t in READ_TAGS),
             f"-{CONTENT_DATE}", "-Error", "-@", "-"],
            input="\n".join(map(str, paths[i:i + READ_BATCH])), capture_output=True,
            encoding="utf-8", errors="replace",
        )
        try:
            rows = json.loads(result.stdout or "[]")
        except json.JSONDecodeError:
            rows = []
        for row in rows:
            out[Path(row.pop("SourceFile"))] = row
    clear_status()
    return out


def embedded_date(tags: dict) -> Optional[datetime]:
    for name in READ_TAGS:
        for key, value in tags.items():
            if key.split(":")[-1] == name:
                dt = wall_clock(str(value))
                if dt:
                    return dt
    return None


def read_error(tags: dict) -> str:
    return next((str(v) for k, v in tags.items() if k.split(":")[-1] == "Error"), "")


# --------------------------------------------------------------------------- #
# Deciding
# --------------------------------------------------------------------------- #

OK, WRONG, REVIEW, NO_REFERENCE = "ok", "wrong", "review", "no reference"


@dataclass
class Verdict:
    state: str
    current: Optional[datetime] = None
    new: Optional[datetime] = None
    note: str = ""
    metadata_only: bool = False  # nothing but the user can tell if the date is valid
    folder: Optional[Path] = None  # the dated folder that applies to the file
    disputes: Optional[datetime] = None  # embedded date that speaks against that folder


def corrected(span: Span, current: Optional[datetime],
              candidates: list[tuple[str, Optional[datetime]]]) -> tuple[datetime, str]:
    """Best guess at the real date, keeping as much real information as possible."""
    if span.exact:
        return span.exact, span.source
    for label, dt in candidates:
        if dt and span.contains(dt):
            return dt.replace(microsecond=0), f"{label}, matches {span.source}"
    if current is None:
        return datetime.combine(span.first, time(12)), f"{span.source}, time unknown"
    current = current.replace(microsecond=0)
    if span.first == span.last:
        return datetime.combine(span.first, current.time()), f"{span.source}, time kept"
    for year in range(span.first.year, span.last.year + 1):
        try:
            dt = current.replace(year=year)
        except ValueError:  # Feb 29
            continue
        if span.contains(dt):
            return dt, f"{span.source}, only the year was wrong"
    return datetime.combine(span.first, current.time()), f"{span.source}, first day, time kept"


def judge(path: Path, tags: dict, folder: Optional[Span], tolerance: timedelta,
          ignore_scan_names: bool = False) -> Verdict:
    file_date = datetime.fromtimestamp(path.stat().st_mtime)
    embedded = embedded_date(tags)
    if path.suffix.lower() in FILE_DATE_ONLY:
        current, candidates = file_date, [("embedded date", embedded)]
    else:
        current, candidates = embedded, [("file date", file_date)]

    is_scan = ignore_scan_names and path.name.lower().startswith(SCAN_PREFIXES)
    name = None if is_scan else file_span(path.stem)
    span = name or folder
    if span is None:
        return Verdict(NO_REFERENCE, current)

    if name and folder:
        name_time = name.exact or datetime.combine(name.first, time(12))
        slack = tolerance if name.exact else tolerance + timedelta(hours=12)
        if not folder.contains(name_time, slack):
            if current and folder.contains(current, tolerance):
                return Verdict(OK, current)
            return Verdict(REVIEW, current,
                           note=f"file name says {name}, folder says {folder}")

    if current and span.contains(current, tolerance):
        return Verdict(OK, current)
    if is_scan:  # its own dates and time of day are all from the scanning
        new, note = corrected(span, None, [])
    else:
        new, note = corrected(span, current, candidates)
    return Verdict(WRONG, current, new, note, folder=folder.folder if folder else None,
                   disputes=None if name or is_scan else embedded)


def disputed_folders(verdicts: Iterable[Verdict]) -> dict[Path, Counter]:
    """Folders whose name is probably wrong, with the days their files say instead.

    That is when at least two files were taken on the same day outside the folder's date.
    Many files with the very same time are one vote: that is a camera whose clock was
    reset. Noon is the exception, as it stands for a date without a time."""
    dates: dict[Path, list[datetime]] = {}
    for v in verdicts:
        if v.state == WRONG and v.folder and v.disputes:
            dates.setdefault(v.folder, []).append(v.disputes)
    found = {}
    for folder, taken in dates.items():
        votes = Counter(dt.date() for dt in set(taken))
        votes.update(dt.date() for dt in taken if dt.time() == time(12))
        if max(votes.values()) >= 2:
            found[folder] = Counter(dt.date() for dt in taken)
    return found


def mark_undated(path: Path) -> tuple[bool, str]:
    target = path.with_name(NODATE_PREFIX + path.name)
    if target.exists():
        return False, f"{target.name} already exists"
    try:
        path.rename(target)
    except OSError as e:
        return False, str(e)
    return True, ""


def is_review_only(path: Path) -> bool:
    return not REVIEW_ONLY_FOLDERS.isdisjoint(path.parent.parts)


def review_only(path: Path, v: Verdict, tags: dict) -> Verdict:
    """Turn a verdict into one that never changes the file. The file date alone is no
    reason for a review: it is usually just the day the file was saved."""
    if path.name.startswith(NODATE_PREFIX):  # settled in an earlier run
        return Verdict(NO_REFERENCE, v.current)
    if v.state == WRONG:
        return Verdict(REVIEW, v.current, note=f"suggested {show(v.new)}, {v.note}")
    embedded = embedded_date(tags)
    if v.state == NO_REFERENCE and embedded:
        return Verdict(REVIEW, embedded, note="date from metadata, nothing to compare it with",
                       metadata_only=True)
    return v


def ask_metadata_dates(items: list[tuple[Path, datetime]], report: Report) -> dict[Path, bool]:
    """Ask if each date is valid. Files that were not answered are missing from the result."""
    heading(f"Is the metadata date valid? {len(items)} archive file(s)")
    say("y = valid, n = not valid (rename), a = all remaining in this folder are valid,\n"
        "x = none remaining in this folder are, o = open the file, s = skip, q = stop asking")
    answers: dict[Path, bool] = {}
    whole_folder: dict[Path, bool] = {}
    for i, (path, dt) in enumerate(items, 1):
        if path.parent in whole_folder:
            answers[path] = whole_folder[path.parent]
            continue
        question = f"{counter(i, len(items))} {report.rel(path)}  ({show(dt)})"
        while (answer := ask(question, "ynaxosq")) == "o":
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            if shutil.which(opener):
                subprocess.run([opener, str(path)], capture_output=True)
            else:
                say_warn(f"can't open files here ({opener} not found)")
        if answer == "q":
            break
        if answer == "s":
            continue
        answers[path] = answer in "ya"
        if answer in "ax":
            whole_folder[path.parent] = answers[path]
    return answers


# --------------------------------------------------------------------------- #
# Fixing
# --------------------------------------------------------------------------- #

def write_args(path: Path, tags: dict, new: datetime) -> list[str]:
    ext = path.suffix.lower()
    if ext in QT_VIDEOS:
        extra = (CONTENT_DATE,) if CONTENT_DATE in tags else ()
        return [f"-{tag}={to_exif(new)}" for tag in (*MP4_DATE_TAGS, *extra)]
    targets = XMP_TAGS if ext in XMP_PHOTOS else EXIF_TAGS + XMP_TAGS
    args = [f"-{tag}={new:%Y:%m:%d %H:%M:%S}" for tag in targets]
    if "IPTC:DateCreated" in tags:
        args += [f"-IPTC:DateCreated={new:%Y:%m:%d}", f"-IPTC:TimeCreated={new:%H:%M:%S}"]
    return args


def copy_file(src: Path, dst: Path):
    """Copy including Finder tags/comments, which shutil can't do on macOS."""
    if sys.platform == "darwin":
        subprocess.run(["/bin/cp", "-p", str(src), str(dst)], check=True,
                       capture_output=True, text=True)
    else:
        shutil.copy2(src, dst)


def set_file_dates(path: Path, new: datetime):
    os.utime(path, (new.timestamp(), new.timestamp()))
    # utime can only move Finder's "Created" back, not forward.
    if sys.platform == "darwin" and shutil.which("SetFile"):
        subprocess.run(["SetFile", "-d", f"{new:%m/%d/%Y %H:%M:%S}", str(path)],
                       capture_output=True)


def fix(path: Path, tags: dict, new: datetime) -> tuple[bool, str]:
    """Write the date to a temp copy, read it back, and only then replace the original."""
    if path.suffix.lower() in FILE_DATE_ONLY:
        try:
            set_file_dates(path, new)
        except OSError as e:
            return False, str(e)
        return True, ""

    tmp = path.with_name(f".{path.stem}{TMP_MARK}{path.suffix}")
    try:
        copy_file(path, tmp)
        result = subprocess.run(
            ["exiftool", "-overwrite_original_in_place", "-m", "-q", *EXIFTOOL_COMMON,
             *write_args(path, tags, new), str(tmp)],
            capture_output=True, text=True, errors="replace",
        )
        if result.returncode != 0:
            return False, result.stderr or result.stdout
        got = embedded_date(read_tags([tmp]).get(tmp, {}))
        if got is None or abs(got - new) >= timedelta(seconds=1):
            return False, f"date did not stick: reads back as {got}, expected {new}"
        set_file_dates(tmp, new)
        os.replace(tmp, path)
        return True, ""
    except subprocess.CalledProcessError as e:
        return False, e.stderr or str(e)
    except OSError as e:
        return False, str(e)
    finally:
        tmp.unlink(missing_ok=True)
        # exiftool's own temp file, left behind only if it was interrupted
        tmp.with_name(tmp.name + "_exiftool_tmp").unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def scan(root: Path) -> list[Path]:
    found = []
    for folder, subfolders, names in os.walk(root):
        subfolders[:] = sorted(d for d in subfolders if not d.startswith(".")
                               and Path(d).suffix.lower() not in SKIP_PACKAGES)
        for name in sorted(names):
            p = Path(folder) / name
            if (not name.startswith(".") and p.suffix.lower() in MEDIA_EXTS
                    and p.is_file() and not p.is_symlink()):
                found.append(p)
    return found


def show(dt: Optional[datetime]) -> str:
    return f"{dt:%Y-%m-%d %H:%M:%S}" if dt else "no date"


def tolerance_hours(value: str) -> timedelta:
    try:
        hours = float(value)
        if not 0 <= hours <= 48:
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of hours from 0 to 48")
    return timedelta(hours=hours)


def main():
    parser = argparse.ArgumentParser(
        prog="date-fix",
        description=(
            "Recursively check that photos and videos under ROOT_FOLDER were taken when\n"
            "their file name or folder name says, and fix the ones that weren't.\n"
            "Only reports by default; nothing is changed without --fix.\n"
            "Requires exiftool on your PATH."
        ),
        epilog=(
            "Folder names (the nearest dated folder above the file is used):\n"
            "  (2019-04-06)      on that day\n"
            "  (2019-02)         some time in that month\n"
            "  (2019-06-17=22)   within those days; also 2019-06-28=07-02,\n"
            "                    2019-12-30=2020-01-02 and 2019-06=08 (months)\n"
            "  (2019)            some time in that year\n"
            "File names: a full date, optionally with a time (IMG_20190406_101112). It is\n"
            "more precise than the folder, so it is used first. If the two disagree, a file\n"
            "whose date fits the folder is OK; any other is listed for review, not changed.\n\n"
            "If two or more files in a dated folder were taken on the same day, but not on a day\n"
            "the folder name allows, the name itself may be wrong. Nothing in that folder is\n"
            "changed then; it is listed at the end. Rename the folder, or if its name is right,\n"
            "run date-fix on just that folder with --trust-folder-names.\n\n"
            f"Dates of files under {', '.join(sorted(REVIEW_ONLY_FOLDERS))} are never\n"
            "changed, even with --fix. Those with a date in their name or metadata are listed\n"
            "for review at the end (unless the dates agree); the rest are skipped, or renamed\n"
            f"to {NODATE_PREFIX}<name> with --mark-undated --fix. That also asks about each file\n"
            "whose only date is in the metadata, and renames it if you say the date isn't valid.\n"
            "Valid answers aren't remembered, so the next such run asks again.\n"
            "To hide renamed files in Immich, use the\n"
            f"exclusion pattern **/{NODATE_PREFIX}* (external library) or upload --ignore.\n\n"
            "A wrong or missing date is replaced with the first of these that applies:\n"
            "  a) the date and time in the file name\n"
            "  b) the file's modification date, if it falls on the expected day(s)\n"
            "  c) the expected day with the old time of day kept. For a range or month: the\n"
            "     same day and month if only the year was wrong, else the first day\n"
            "  d) noon on the (first) expected day, if there was no date at all\n\n"
            "Fixing writes the EXIF/XMP dates (photos) or QuickTime/Keys/XMP dates (videos)\n"
            "and sets the file's Modified and Created dates to match. It works on a temp copy\n"
            "that replaces the original only after the date was read back correctly.\n"
            f"Metadata can't be written to {', '.join(sorted(FILE_DATE_ONLY))};\n"
            "for these the file date is checked and fixed instead.\n"
            "Errors are highlighted in red and listed again at the end; details go to\n"
            "~/date-fix_failures.txt (cleared at the start of each run).\n\n"
            "Examples:\n"
            "  date-fix ~/Pictures/2019          # only show what is wrong\n"
            "  date-fix ~/Pictures/2019 --fix    # fix it\n"
            "  date-fix ~/Pictures/USA --tolerance 10\n"
            "  date-fix ~/Pictures/2019 --ignore-scan-names   # Skener_20190410.png etc."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("root_folder", type=Path,
                        help="Folder to search recursively for photos and videos")
    parser.add_argument("--fix", action="store_true",
                        help="write the corrected dates (default: only report)")
    parser.add_argument(
        "--tolerance", type=tolerance_hours, default="6", metavar="HOURS",
        help=("accept dates this many hours outside the expected time, for parties past "
              "midnight and timezone differences (default: 6)"),
    )
    parser.add_argument(
        "--ignore-scan-names", action="store_true",
        help=("for files whose name starts with \"Skener\", ignore the date in the name (it is "
              "the day of scanning) and use the folder's date, at noon if it has to be fixed"),
    )
    parser.add_argument(
        "--trust-folder-names", action="store_true",
        help=("fix files even if several of them agree on a day that the folder name doesn't "
              "allow (default: leave such folders unchanged and list them)"),
    )
    parser.add_argument(
        "--mark-undated", action="store_true",
        help=(f"also rename files without any date under {', '.join(sorted(REVIEW_ONLY_FOLDERS))} "
              f"to {NODATE_PREFIX}<name>, and ask if dates found only in metadata are valid "
              "(needs --fix; otherwise only shows them)"),
    )
    args = parser.parse_args()

    root = require_dir(args.root_folder)
    require_tools("exiftool")
    report = Report("date-fix", root)
    folders = FolderDates(root, report)
    counts = {OK: 0, WRONG: 0, REVIEW: 0, NO_REFERENCE: 0}
    fixed = to_mark = marked = 0
    archive_reviews: list[tuple[Path, str]] = []
    to_ask: list[tuple[Path, datetime]] = []
    disputed: dict[Path, Counter] = {}
    asking = args.fix and args.mark_undated and sys.stdin.isatty()

    with interruptible("Finished files are kept; re-run to continue."):
        files = scan(root)
        heading(f"{'Fix' if args.fix else 'Check'}: {len(files)} photo/video file(s)")
        all_tags = read_tags(files)
        verdicts: dict[Path, Verdict] = {}
        for path in files:
            tags = all_tags.get(path)
            if tags is None or read_error(tags):
                reason = ("unreadable by exiftool" if is_readable(path)
                          else "can't be read (not downloaded from iCloud?)")
                report.fail(path, reason, read_error(tags or {}))
                continue
            try:
                v = judge(path, tags, folders.get(path.parent), args.tolerance,
                          args.ignore_scan_names)
            except OSError as e:
                report.fail(path, "can't be read", str(e))
                continue
            verdicts[path] = review_only(path, v, tags) if is_review_only(path) else v

        if not args.trust_folder_names:
            disputed = disputed_folders(verdicts.values())

        for i, path in enumerate(files, 1):
            if path not in verdicts:  # already reported as an error
                continue
            prefix, rel = counter(i, len(files)), report.rel(path)
            tags, v, archived = all_tags[path], verdicts[path], is_review_only(path)
            if v.state == WRONG and v.folder in disputed:
                v = Verdict(REVIEW, v.current, note=f"folder name may be wrong; suggested {show(v.new)}")
            counts[v.state] += 1

            if v.state == OK:
                say_info(f"{prefix} Already OK: {rel}  ({show(v.current)})")
            elif (v.state == NO_REFERENCE and archived and args.mark_undated
                    and not path.name.startswith(NODATE_PREFIX)):
                to_mark += 1
                if not args.fix:
                    say(f"{yellow(f'{prefix} No date: {rel}')}  → {NODATE_PREFIX}{path.name}")
                    continue
                ok, detail = mark_undated(path)
                if not ok:
                    report.fail(path, "rename failed (file left unchanged)", detail)
                    continue
                marked += 1
                say_ok(f"{prefix} ✔ {rel}  → {NODATE_PREFIX}{path.name}")
            elif v.state == NO_REFERENCE:
                say_info(f"{prefix} Skipping (no date in file or folder name): {rel}")
            elif v.state == REVIEW and archived:
                archive_reviews.append((path, f"{rel}  ({show(v.current)}; {v.note})"))
                if v.metadata_only:
                    to_ask.append((path, v.current))
            elif v.state == REVIEW:
                say_warn(f"{prefix} Needs review: {rel}  ({show(v.current)}; {v.note})")
            else:
                note = v.note
                if path.suffix.lower() in FILE_DATE_ONLY:
                    note += "; file date only"
                change = f"{show(v.current)} → {show(v.new)}  {dim('(' + note + ')')}"
                if not args.fix:
                    say(f"{yellow(f'{prefix} Wrong date: {rel}')}  {change}")
                    continue
                ok, detail = fix(path, tags, v.new)
                if not ok:
                    report.fail(path, "date fix failed (file left unchanged)", detail)
                    continue
                fixed += 1
                say_ok(f"{prefix} ✔ {rel}  {change}")

        if asking and to_ask:
            answers = ask_metadata_dates(to_ask, report)
            for path, valid in answers.items():
                counts[REVIEW] -= 1
                if valid:
                    counts[OK] += 1
                    continue
                ok, detail = mark_undated(path)
                if not ok:
                    report.fail(path, "rename failed (file left unchanged)", detail)
                    continue
                marked += 1
                say_ok(f"✔ {report.rel(path)}  → {NODATE_PREFIX}{path.name}")
            archive_reviews = [r for r in archive_reviews if r[0] not in answers]

    if archive_reviews:
        heading(f"For review, dates not changed: {len(archive_reviews)} archive file(s)")
        for _, line in archive_reviews:
            say_warn(line)

    if disputed:
        heading(f"Folder name may be wrong, nothing changed inside: {len(disputed)} folder(s)")
        for folder, days in disputed.items():
            say_warn(f"{report.rel(folder) if folder != root else folder.name}  (name says "
                     f"{folders.get(folder)}; files say "
                     + ", ".join(f"{day}: {n}" for day, n in sorted(days.items())) + ")")
        say("Rename them, or if a name is right, run date-fix on that folder with "
            "--trust-folder-names.")

    if counts[WRONG] and not args.fix:
        say(f"\nNothing was changed. Run again with --fix to correct {counts[WRONG]} file(s).")
    if to_ask and args.mark_undated and not asking:
        say(f"\nRun with --mark-undated --fix in a terminal to be asked whether the metadata "
            f"dates of {len(to_ask)} file(s) are valid.")
    if to_mark and not args.fix:
        say(f"\nNothing was renamed. Run again with --fix to mark {to_mark} undated file(s).")
    counts[NO_REFERENCE] -= to_mark
    report.finish([
        ("already OK", counts[OK]),
        ("fixed", fixed) if args.fix else ("wrong", counts[WRONG]),
        ("need review", counts[REVIEW]),
        ("skipped", counts[NO_REFERENCE]),
        *([("marked undated" if args.fix else "to mark undated", marked if args.fix else to_mark)]
          if args.mark_undated else []),
    ])


if __name__ == "__main__":
    main()
