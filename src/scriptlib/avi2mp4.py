from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator, Optional

ZIP_NAME = "AVI_originals.zip"
TMP_SUFFIX = ".avi2mp4-tmp.mp4"

# Global tags the MP4 muxer actually stores (anything else is silently dropped by
# ffmpeg, so there's no point comparing it when checking whether a fix is needed).
MP4_KEYS = {
    "title", "artist", "album_artist", "album", "date", "comment", "genre",
    "copyright", "description", "synopsis", "composer", "grouping", "lyrics",
    "show", "network", "episode_id", "location",
}
# Tags we never carry over from the source: they describe the old file/encoder.
SKIP_KEYS = {"encoder", "major_brand", "minor_version", "compatible_brands"}
DATE_KEYS = ("creation_time", "date", "datetimeoriginal", "icrd", "date_recorded")


# --------------------------------------------------------------------------- #
# Console output
# --------------------------------------------------------------------------- #

IS_TTY = sys.stdout.isatty()
COLOR = IS_TTY and not os.environ.get("NO_COLOR")


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def red(t): return _c("1;31", t)
def yellow(t): return _c("33", t)
def green(t): return _c("32", t)
def dim(t): return _c("2", t)
def bold(t): return _c("1", t)


_progress_line_active = False


def _clear_progress_line():
    global _progress_line_active
    if _progress_line_active:
        sys.stdout.write("\r\033[K")
        _progress_line_active = False


def say(msg: str = ""):
    _clear_progress_line()
    print(msg, flush=True)


def say_error(msg: str, detail: str = ""):
    say(red(f"✖ ERROR: {msg}"))
    if detail:
        for line in detail.strip().splitlines()[-4:]:
            say(red(f"    │ {line}"))


def say_warn(msg: str):
    say(yellow(f"⚠ {msg}"))


def _fmt_secs(s: float) -> str:
    s = max(0, int(s))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class ProgressBar:
    """Single-line, in-place progress bar driven by ffmpeg's -progress output."""

    def __init__(self, prefix: str, duration: float):
        self.prefix = prefix
        self.duration = duration
        self.started = time.monotonic()
        self.last_draw = 0.0

    def update(self, position: float, speed: Optional[float]):
        global _progress_line_active
        if not IS_TTY:
            return
        now = time.monotonic()
        if now - self.last_draw < 0.2:
            return
        self.last_draw = now

        width = shutil.get_terminal_size((100, 20)).columns
        if self.duration > 0:
            frac = min(1.0, position / self.duration)
            eta = ""
            if speed and speed > 0:
                eta = f"ETA {_fmt_secs((self.duration - position) / speed)}"
            stats = (f" {frac * 100:5.1f}%  {_fmt_secs(position)}/{_fmt_secs(self.duration)}"
                     f"  {speed or 0:.1f}x  {eta}")
        else:
            frac = None
            stats = f" {_fmt_secs(position)}  {_fmt_secs(now - self.started)} elapsed"

        bar_w = max(10, min(30, width - len(self.prefix) - len(stats) - 4))
        if frac is None:
            bar = "░" * bar_w
        else:
            filled = int(frac * bar_w)
            bar = "█" * filled + "░" * (bar_w - filled)

        prefix = self.prefix
        room = width - len(stats) - bar_w - 4
        if len(prefix) > room:
            prefix = prefix[: max(0, room - 1)] + "…"
        sys.stdout.write(f"\r\033[K{prefix} [{green(bar)}]{stats}")
        sys.stdout.flush()
        _progress_line_active = True


# --------------------------------------------------------------------------- #
# Probing and dates
# --------------------------------------------------------------------------- #

def probe(path: Path) -> Optional[dict]:
    """Return {'duration': float, 'tags': {lowercased key: value}} or None if unreadable."""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:format_tags",
         "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    try:
        fmt = json.loads(result.stdout).get("format", {})
    except json.JSONDecodeError:
        return None
    try:
        duration = float(fmt.get("duration", 0) or 0)
    except ValueError:
        duration = 0.0
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    return {"duration": duration, "tags": tags}


def _plausible(dt: datetime) -> bool:
    # Rejects zeroed clocks (1970/1904 epochs) and garbage from the future.
    return 1980 <= dt.year <= datetime.now().year + 1


def parse_date(value: str) -> Optional[datetime]:
    """Parse the date formats found in AVI/MP4 tags. Naive results mean local time."""
    v = value.strip().rstrip("\x00").strip()
    if not v:
        return None

    # Date only ("2005-06-12" / "2005:06:12"): noon local time, so the calendar day
    # survives timezone conversions.
    if re.match(r"^\d{4}[-:]\d{2}[-:]\d{2}$", v):
        v = v.replace(":", "-")
        try:
            dt = datetime.strptime(v, "%Y-%m-%d").replace(hour=12)
        except ValueError:
            return None
        return dt if _plausible(dt) else None

    candidates = []
    # EXIF style "2005:06:12 10:11:12"
    m = re.match(r"^(\d{4}):(\d{2}):(\d{2})(.*)$", v)
    if m:
        v = f"{m.group(1)}-{m.group(2)}-{m.group(3)}{m.group(4)}"
    iso = v.replace("Z", "+00:00").replace("z", "+00:00")
    iso = re.sub(r"(\.\d{6})\d+", r"\1", iso)  # fromisoformat wants <= 6 fraction digits
    candidates.append(lambda: datetime.fromisoformat(iso))
    candidates.append(lambda: datetime.strptime(v, "%a %b %d %H:%M:%S %Y"))  # AVI IDIT

    for attempt in candidates:
        try:
            dt = attempt()
        except ValueError:
            continue
        if _plausible(dt):
            return dt
    return None


_Y = r"((?:19|20)\d{2})"
_SEP = r"[-_. ]?"
FULL_DATE_RE = re.compile(rf"(?<!\d){_Y}({_SEP})(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])(?!\d)")
MONTH_DATE_RE = re.compile(rf"(?<!\d){_Y}[-_. ](0[1-9]|1[0-2])(?:[-_. ][Xx?]{{1,2}})?(?![\dXx?])")
YEAR_DATE_RE = re.compile(rf"(?:^|[(\[])\s*{_Y}(?:[-_. ][Xx?]{{1,2}}){{0,2}}\s*(?:$|[)\]])")
FILENAME_DT_RE = re.compile(
    rf"(?<!\d){_Y}({_SEP})(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])"
    r"(?:[ _T-]?([01]\d|2[0-3])([-_.:]?)([0-5]\d)\6([0-5]\d))?(?!\d)"
)


def _clamped(y: int, m: int, d: int, *time) -> Optional[datetime]:
    """Build a date, clamping an impossible day (e.g. 2017-04-31) to the month's end."""
    for day in range(d, 27, -1) if d > 28 else (d,):
        try:
            dt = datetime(y, m, day, *time)
        except ValueError:
            continue
        return dt if _plausible(dt) else None
    return None


def folder_date(folder: Path) -> Optional[tuple[datetime, str]]:
    """Date in the folder name, as (noon local time, precision note).

    YYYY-MM-DD (also _ . or none as separator) -> that day; an impossible day like
    04-31 becomes the month's last day. YYYY-MM-XX / YYYY-MM -> the 1st of that month.
    (YYYY) / YYYY-XX-XX -> January 1st of that year."""
    name = folder.name
    for m in FULL_DATE_RE.finditer(name):
        dt = _clamped(int(m.group(1)), int(m.group(3)), int(m.group(4)), 12)
        if dt:
            return dt, ""
    for m in MONTH_DATE_RE.finditer(name):
        dt = _clamped(int(m.group(1)), int(m.group(2)), 1, 12)
        if dt:
            return dt, ", month only"
    m = YEAR_DATE_RE.search(name)
    if m:
        dt = _clamped(int(m.group(1)), 1, 1, 12)
        if dt:
            return dt, ", year only"
    return None


def filename_date(stem: str) -> Optional[datetime]:
    """Date(-time) in a filename, e.g. Spore_2013-12-20_20-39-07, VID_20150612_101112."""
    for m in FILENAME_DT_RE.finditer(stem):
        y, mo, d = int(m.group(1)), int(m.group(3)), int(m.group(4))
        if m.group(5):
            dt = _clamped(y, mo, d, int(m.group(5)), int(m.group(7)), int(m.group(8)))
        else:
            dt = _clamped(y, mo, d, 12)
        if dt:
            return dt
    return None


def aware(dt: datetime) -> datetime:
    """Naive dates (camera clocks, folder names) are local wall-clock time."""
    return dt if dt.tzinfo else dt.astimezone()


def to_utc_iso(dt: datetime) -> str:
    return aware(dt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def to_exif(dt: datetime) -> str:
    s = aware(dt).strftime("%Y:%m:%d %H:%M:%S%z")
    return f"{s[:-2]}:{s[-2:]}"  # +0200 -> +02:00


# --------------------------------------------------------------------------- #
# ExifTool: reads camera EXIF from AVIs / .THM sidecars, writes the date and
# camera into every field photo libraries look at.
# --------------------------------------------------------------------------- #

EXIF_IGNORE_GROUPS = {"System", "File", "ExifTool", "Composite", "ZIP", "SourceFile"}
# Ordered by how much we trust them as "when was this recorded".
EXIF_DATE_TAGS = ("DateTimeOriginal", "CreateDate", "CreationDate", "DateCreated",
                  "MediaCreateDate", "TrackCreateDate", "DateTime")
# Where the recording date goes in the .mp4:
#  - QuickTime:*  -> movie/track/media headers (Google Photos, Plex, exiftool sorters, ...)
#  - Keys:CreationDate -> what iPhones write; Apple Photos prefers it (keeps the timezone)
#  - XMP -> Lightroom / Adobe Bridge / digiKam
MP4_DATE_TAGS = ("QuickTime:CreateDate", "QuickTime:ModifyDate",
                 "QuickTime:TrackCreateDate", "QuickTime:TrackModifyDate",
                 "QuickTime:MediaCreateDate", "QuickTime:MediaModifyDate",
                 "Keys:CreationDate", "XMP-xmp:CreateDate", "XMP-exif:DateTimeOriginal")
MP4_DATE_CHECK = ("QuickTime:CreateDate", "Keys:CreationDate")
MP4_CAMERA_TAGS = {"Make": ("Keys:Make", "UserData:Make", "XMP-tiff:Make"),
                   "Model": ("Keys:Model", "UserData:Model", "XMP-tiff:Model")}
EXIFTOOL_COMMON = ["-api", "QuickTimeUTC=1", "-api", "LargeFileSupport=1"]


def read_exif(path: Path) -> dict:
    """All metadata exiftool can see, keyed 'Group:Tag' (file-system info excluded)."""
    result = subprocess.run(["exiftool", "-j", "-G1", *EXIFTOOL_COMMON, str(path)],
                            capture_output=True, text=True)
    try:
        data = json.loads(result.stdout)[0]
    except (json.JSONDecodeError, IndexError):
        return {}
    return {k: v for k, v in data.items()
            if ":" in k and k.split(":", 1)[0] not in EXIF_IGNORE_GROUPS}


def exif_values(exif: dict, tag: str) -> list[tuple[str, str]]:
    return [(k, str(v).strip()) for k, v in exif.items()
            if k.split(":", 1)[1] == tag and str(v).strip()]


def exif_date(exif: dict) -> Optional[tuple[datetime, str]]:
    for tag in EXIF_DATE_TAGS:
        for key, value in exif_values(exif, tag):
            dt = parse_date(value)
            if dt:
                return dt, key
    return None


def exif_text(exif: dict, tag: str) -> Optional[str]:
    values = exif_values(exif, tag)
    return values[0][1] if values else None


def find_sidecar(folder: Path, stem: str) -> Optional[Path]:
    """Canon & co. stored the EXIF of AVI clips in a <name>.THM JPEG next to them."""
    for p in folder.glob("*"):
        if p.suffix.lower() == ".thm" and p.stem.lower() == stem.lower() and p.is_file():
            return p
    return None


@dataclass
class MetadataPlan:
    tags: dict = field(default_factory=dict)      # ffmpeg-level tags (title, comment, ...)
    date: Optional[datetime] = None
    date_source: str = "none"
    camera: dict = field(default_factory=dict)    # {"Make": ..., "Model": ...}
    mtime: Optional[float] = None                 # original file's modification time

    def ffmpeg_args(self) -> list[str]:
        args = []
        for k, v in self.tags.items():
            args += ["-metadata", f"{k}={v}"]
        if self.date is not None:
            args += ["-metadata", f"creation_time={to_utc_iso(self.date)}"]
            if "date" not in self.tags:
                args += ["-metadata", f"date={aware(self.date).strftime('%Y-%m-%d')}"]
        return args

    def exiftool_args(self) -> list[str]:
        args = []
        if self.date is not None:
            value = to_exif(self.date)
            args += [f"-{tag}={value}" for tag in MP4_DATE_TAGS]
        for name, targets in MP4_CAMERA_TAGS.items():
            if self.camera.get(name):
                args += [f"-{tag}={self.camera[name]}" for tag in targets]
        return args

    def describe(self) -> str:
        if self.date is None:
            parts = ["no date found (left as is)"]
        else:
            parts = [f"{aware(self.date).strftime('%Y-%m-%d %H:%M')} from {self.date_source}"]
        cam = " ".join(v for v in (self.camera.get("Make"), self.camera.get("Model")) if v)
        if cam:
            parts.append(cam)
        return "; ".join(parts)


def build_plan(src: Path, folder: Path, info: Optional[dict], mtime: Optional[float]) -> MetadataPlan:
    """Date: a) the original's embedded date (AVI EXIF / RIFF tags / .THM sidecar),
    then a date-time in the file name, b) else the parent folder's date, c) else nothing.
    Camera make/model when known."""
    tags = (info or {}).get("tags", {})
    plan = MetadataPlan(mtime=mtime)
    plan.tags = {k: v for k, v in tags.items()
                 if k not in SKIP_KEYS and k != "creation_time" and v.strip()}

    exif = read_exif(src)
    sidecar = find_sidecar(folder, src.stem)
    thm = read_exif(sidecar) if sidecar else {}

    found = exif_date(exif)
    if found:
        plan.date, plan.date_source = found[0], f"original ({found[1]})"
    if plan.date is None:
        for key in DATE_KEYS:
            dt = parse_date(tags.get(key, ""))
            if dt:
                plan.date, plan.date_source = dt, f"original ({key})"
                break
    if plan.date is None and thm:
        found = exif_date(thm)
        if found:
            plan.date, plan.date_source = found[0], f"{sidecar.name} ({found[1]})"
    if plan.date is None:
        dt = filename_date(src.stem)
        if dt:
            plan.date, plan.date_source = dt, "file name"
    if plan.date is None:
        found = folder_date(folder)
        if found:
            plan.date, plan.date_source = found[0], f"folder name '{folder.name}'{found[1]}"
    if plan.date is not None:
        # File dates follow the recording date: old files' own dates are usually just
        # when they were copied, and tools that sort by file date would misfile them.
        plan.mtime = aware(plan.date).timestamp()

    for name in MP4_CAMERA_TAGS:
        value = exif_text(exif, name) or exif_text(thm, name)
        if value:
            plan.camera[name] = value
    return plan


def metadata_problems(mp4: Path, plan: MetadataPlan, mp4_info: Optional[dict] = None) -> list[str]:
    """What's missing/wrong on the .mp4 compared to the plan (empty list = all good)."""
    problems = []
    if plan.date is not None or plan.camera:
        exif = read_exif(mp4)
        if plan.date is not None:
            want = aware(plan.date)
            for key in MP4_DATE_CHECK:
                got = parse_date(str(exif.get(key, "")))
                if got is None or abs((aware(got) - want).total_seconds()) > 1:
                    problems.append(f"{key} is {exif.get(key, 'missing')!r}, expected {to_exif(want)}")
        for name, targets in MP4_CAMERA_TAGS.items():
            want = plan.camera.get(name)
            if want and str(exif.get(targets[0], "")).strip() != want:
                problems.append(f"{targets[0]} is {exif.get(targets[0], 'missing')!r}, expected {want!r}")
    if mp4_info is not None:
        have = mp4_info["tags"]
        for k, v in plan.tags.items():
            if k in MP4_KEYS and have.get(k, "").strip() != v.strip():
                problems.append(f"tag {k} differs")
    return problems


def write_metadata(path: Path, plan: MetadataPlan) -> tuple[bool, str]:
    """Write the date/camera with exiftool, then read it back to make sure it stuck."""
    args = plan.exiftool_args()
    if args:
        result = subprocess.run(
            ["exiftool", "-overwrite_original", "-m", "-q", *EXIFTOOL_COMMON, *args, str(path)],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            return False, result.stderr or result.stdout
    problems = metadata_problems(path, plan)
    if problems:
        return False, "metadata did not stick:\n" + "\n".join(problems)
    return True, ""


def apply_mtime(path: Path, plan: MetadataPlan) -> bool:
    """Give the .mp4 the original's file date. On macOS, setting an mtime older than
    the file's creation date also moves Finder's 'Created' date back to it."""
    if plan.mtime is None:
        return False
    if abs(path.stat().st_mtime - plan.mtime) <= 2:
        return False
    os.utime(path, (plan.mtime, plan.mtime))
    return True


# --------------------------------------------------------------------------- #
# ffmpeg runner
# --------------------------------------------------------------------------- #

def run_ffmpeg(args: list[str], duration: float, prefix: str) -> tuple[bool, str]:
    """Run ffmpeg with a live progress bar. Returns (success, stderr)."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1"] + args
    bar = ProgressBar(prefix, duration)
    with tempfile.TemporaryFile(mode="w+") as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True)
        position, speed = 0.0, None
        try:
            for line in proc.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.lstrip("-").isdigit():
                    position = max(0, int(value)) / 1_000_000
                elif key == "speed" and value.endswith("x"):
                    try:
                        speed = float(value[:-1])
                    except ValueError:
                        pass
                elif key == "progress":
                    bar.update(position, speed)
            proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        err.seek(0)
        stderr = err.read()
    _clear_progress_line()
    return proc.returncode == 0, stderr


def tmp_path_for(out_path: Path) -> Path:
    return out_path.with_name(f".{out_path.stem}{TMP_SUFFIX}")


def write_atomically(out_path: Path, args_before_output: list[str], duration: float,
                     prefix: str, plan: MetadataPlan) -> tuple[bool, str, str]:
    """Run ffmpeg into a hidden temp file, write + verify the metadata on it, and only
    then move it into place. An interrupted run never leaves a half-written .mp4, and
    a file whose date didn't stick never replaces anything.
    Returns (ok, failed step, details)."""
    tmp = tmp_path_for(out_path)
    try:
        ok, stderr = run_ffmpeg(args_before_output + ["-f", "mp4", "-y", str(tmp)],
                                duration, prefix)
        if not ok:
            tmp.unlink(missing_ok=True)
            return False, "ffmpeg", stderr
        ok, detail = write_metadata(tmp, plan)
        if not ok:
            tmp.unlink(missing_ok=True)
            return False, "metadata", detail
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, out_path)
    apply_mtime(out_path, plan)
    return True, "", ""


# --------------------------------------------------------------------------- #
# Run state
# --------------------------------------------------------------------------- #

@dataclass
class Run:
    root: Path
    failed_log: Path
    converted: int = 0
    retried: int = 0
    fixed: int = 0
    failures: list = field(default_factory=list)
    touched: set = field(default_factory=set)  # .mp4s written this run

    def fail(self, path: Path, reason: str, stderr: str = ""):
        tail = "\n".join(l for l in stderr.strip().splitlines() if l.strip())
        say_error(f"{reason}: {path}", tail)
        self.failures.append((path, reason))
        with open(self.failed_log, "a") as log:
            log.write(f"=== {reason}: {path}\n")
            if stderr:
                log.write(stderr.rstrip() + "\n")
            log.write("\n")

    def rel(self, p: Path) -> str:
        try:
            return str(p.relative_to(self.root))
        except ValueError:
            return str(p)


def transcode(run: Run, src: Path, out_path: Path, plan: MetadataPlan, info: dict,
              prefix: str, label: Optional[str] = None) -> bool:
    say(f"{prefix} Converting {label or run.rel(src)} → {out_path.name}  {dim('(' + plan.describe() + ')')}")
    args = [
        "-i", str(src),
        # libx264 with yuv420p needs even width/height; old capture tools often
        # produced odd sizes (e.g. 639x359). Trim at most 1px instead of rescaling.
        "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2:0:0",
        "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        "-map_metadata", "0",
        *plan.ffmpeg_args(),
        "-movflags", "+faststart",
    ]
    ok, step, detail = write_atomically(out_path, args, info["duration"], f"{prefix} {src.name}", plan)
    if not ok:
        reason = "conversion failed" if step == "ffmpeg" else "could not write metadata (original kept)"
        run.fail(src, reason, detail)
        return False
    run.touched.add(out_path)
    say(green(f"{prefix} ✔ {out_path.name}"))
    return True


def is_readable(path: Path) -> bool:
    """Catches iCloud placeholders / dataless files."""
    try:
        with open(path, "rb") as f:
            f.read(1)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Originals: loose .avi files or entries inside AVI_originals.zip
# --------------------------------------------------------------------------- #

@dataclass
class Original:
    folder: Path
    name: str
    loose: Optional[Path] = None
    zip_path: Optional[Path] = None
    zinfo: Optional[zipfile.ZipInfo] = None

    @property
    def stem(self) -> str:
        return Path(self.name).stem


def zip_originals(folder: Path) -> list[Original]:
    zip_path = folder / ZIP_NAME
    if not zip_path.is_file():
        return []
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = [i for i in zf.infolist()
                     if not i.is_dir() and i.filename.lower().endswith(".avi")]
    except (zipfile.BadZipFile, OSError) as e:
        say_error(f"cannot read {zip_path}: {e}")
        return []
    return [Original(folder, Path(i.filename).name, zip_path=zip_path, zinfo=i) for i in infos]


@contextmanager
def materialize(orig: Original, run: Run, prefix: str) -> Generator[Optional[Path], None, None]:
    """Yield a real path to the original .avi, extracting it from the zip if needed."""
    if orig.loose is not None:
        yield orig.loose
        return
    with tempfile.TemporaryDirectory(prefix="avi2mp4-") as tmp:
        dest = Path(tmp) / orig.name
        if IS_TTY:
            sys.stdout.write(f"\r\033[K{prefix} Extracting {orig.name} from {ZIP_NAME}…")
            sys.stdout.flush()
        try:
            with zipfile.ZipFile(orig.zip_path) as zf, zf.open(orig.zinfo) as s, open(dest, "wb") as d:
                shutil.copyfileobj(s, d, 1024 * 1024)
        except (zipfile.BadZipFile, OSError, RuntimeError) as e:
            if IS_TTY:
                sys.stdout.write("\r\033[K")
            run.fail(orig.zip_path, f"could not extract {orig.name}", str(e))
            yield None
            return
        if IS_TTY:
            sys.stdout.write("\r\033[K")
        mtime = time.mktime(orig.zinfo.date_time + (0, 0, -1))
        os.utime(dest, (mtime, mtime))
        yield dest


# --------------------------------------------------------------------------- #
# Passes
# --------------------------------------------------------------------------- #

def scan(root: Path):
    loose: dict[Path, list[Path]] = defaultdict(list)
    mp4s: dict[Path, list[Path]] = defaultdict(list)
    zip_folders: set[Path] = set()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if p.name.endswith(TMP_SUFFIX):
            p.unlink(missing_ok=True)  # leftover from an interrupted run
            continue
        suffix = p.suffix.lower()
        if suffix == ".avi":
            loose[p.parent].append(p)
        elif suffix == ".mp4":
            mp4s[p.parent].append(p)
        elif p.name == ZIP_NAME:
            zip_folders.add(p.parent)
    return loose, mp4s, zip_folders


def pass_retry(run: Run, zip_folders: set[Path]):
    """Re-convert originals that are in the zip but have no (valid) .mp4 next to them."""
    todo = []
    for folder in sorted(zip_folders):
        for orig in zip_originals(folder):
            mp4 = folder / f"{orig.stem}.mp4"
            if not mp4.exists():
                todo.append((orig, mp4, "missing"))
            else:
                info = probe(mp4)
                if info is None or info["duration"] <= 0:
                    todo.append((orig, mp4, "unreadable"))

    say(bold(f"\n== Retry errors: {len(todo)} zipped original(s) without a valid .mp4 =="))
    for i, (orig, mp4, why) in enumerate(todo, 1):
        prefix = f"[{i}/{len(todo)}]"
        say(f"{prefix} {yellow(why)}: {run.rel(mp4)}")
        with materialize(orig, run, prefix) as src:
            if src is None:
                continue
            info = probe(src)
            if info is None:
                run.fail(orig.zip_path, f"original {orig.name} is unreadable by ffprobe")
                continue
            plan = build_plan(src, orig.folder, info, src.stat().st_mtime)
            label = f"{run.rel(orig.zip_path)} ▸ {orig.name}"
            if transcode(run, src, mp4, plan, info, prefix, label):
                run.retried += 1


def archive_and_delete(folder: Path, avi_paths: list[Path]):
    """Zip the given originals into <folder>/AVI_originals.zip, then delete them."""
    zip_path = folder / ZIP_NAME
    mode = "a" if zip_path.exists() else "w"

    with zipfile.ZipFile(zip_path, mode, zipfile.ZIP_DEFLATED) as zf:
        already_archived = set(zf.namelist()) if mode == "a" else set()
        for avi_path in avi_paths:
            if avi_path.name in already_archived:
                say(dim(f"    Already archived: {avi_path.name}"))
                continue
            say(dim(f"    Archiving: {avi_path.name} → {ZIP_NAME}"))
            zf.write(avi_path, arcname=avi_path.name)

    for avi_path in avi_paths:
        avi_path.unlink()
        say(dim(f"    Deleted original: {avi_path.name}"))


def pass_convert(run: Run, loose: dict[Path, list[Path]]):
    total = sum(len(v) for v in loose.values())
    say(bold(f"\n== Convert: {total} loose .avi file(s) =="))
    i = 0
    for folder in sorted(loose):
        to_archive = []
        for avi in loose[folder]:
            i += 1
            prefix = f"[{i}/{total}]"
            out = avi.with_suffix(".mp4")
            if out.exists():
                say(dim(f"{prefix} Skipping (already exists): {run.rel(out)}"))
                to_archive.append(avi)
                continue
            if not is_readable(avi):
                run.fail(avi, "unreadable (possibly an iCloud placeholder)")
                continue
            info = probe(avi)
            if info is None:
                run.fail(avi, "unreadable by ffprobe")
                continue
            plan = build_plan(avi, folder, info, avi.stat().st_mtime)
            if transcode(run, avi, out, plan, info, prefix):
                run.converted += 1
                to_archive.append(avi)
        if to_archive:
            archive_and_delete(folder, to_archive)


def pass_metadata_fix(run: Run, root: Path):
    # Re-scan: earlier passes may have created .mp4s and zipped originals.
    _, mp4s, _ = scan(root)
    todo = []
    for folder in sorted(mp4s):
        originals: dict[str, Original] = {}
        for orig in zip_originals(folder):
            originals.setdefault(orig.stem.lower(), orig)
        for p in folder.iterdir():
            if p.is_file() and p.suffix.lower() == ".avi":
                originals[p.stem.lower()] = Original(folder, p.name, loose=p)
        for mp4 in mp4s[folder]:
            if mp4 in run.touched:
                continue
            orig = originals.get(mp4.stem.lower())
            if orig is not None:
                todo.append((mp4, orig))

    say(bold(f"\n== Metadata fix: {len(todo)} .mp4 file(s) with an original to compare against =="))
    unchanged = 0
    for i, (mp4, orig) in enumerate(todo, 1):
        prefix = f"[{i}/{len(todo)}]"
        with materialize(orig, run, prefix) as src:
            if src is None:
                continue
            src_info = probe(src)
            if src_info is None:
                run.fail(src if orig.loose else orig.zip_path,
                         f"original {orig.name} is unreadable by ffprobe")
                continue
            plan = build_plan(src, orig.folder, src_info, src.stat().st_mtime)

        mp4_info = probe(mp4)
        if mp4_info is None:
            run.fail(mp4, "existing .mp4 is unreadable (try --retry-error after deleting it)")
            continue

        problems = metadata_problems(mp4, plan, mp4_info)
        if problems:
            say(f"{prefix} Fixing metadata: {run.rel(mp4)}  {dim('(' + plan.describe() + ')')}")
            args = ["-i", str(mp4), "-map", "0", "-c", "copy", "-map_metadata", "0",
                    *plan.ffmpeg_args(), "-movflags", "+faststart"]
            ok, _, detail = write_atomically(mp4, args, mp4_info["duration"],
                                             f"{prefix} {mp4.name}", plan)
            if not ok:
                run.fail(mp4, "metadata fix failed (file left unchanged)", detail)
                continue
            run.fixed += 1
            say(green(f"{prefix} ✔ {mp4.name}"))
        elif apply_mtime(mp4, plan):
            run.fixed += 1
            say(green(f"{prefix} ✔ {mp4.name} (file date restored)"))
        else:
            unchanged += 1
            say(dim(f"{prefix} Already OK: {run.rel(mp4)}"))
    if unchanged:
        say(dim(f"{unchanged} file(s) already had the original's metadata."))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main():
    parser = argparse.ArgumentParser(
        prog="avi2mp4",
        description=(
            "Recursively find .avi files under ROOT_FOLDER and transcode each one to a\n"
            "widely-supported .mp4 (H.264 video, AAC audio) next to it. Once converted,\n"
            "the original .avi files in each folder are zipped into an AVI_originals.zip\n"
            "and then deleted.\n"
            "Requires ffmpeg (with ffprobe) and exiftool on your PATH."
        ),
        epilog=(
            "Metadata: the original's tags (title, comment, ...), camera make/model and\n"
            "file modification time are carried over. The recording date is taken from:\n"
            "  a) the original's embedded date (camera EXIF, IDIT/ICRD tags, or a Canon-\n"
            "     style <name>.THM sidecar next to it); camera clocks are read as local time\n"
            "     or else a date(-time) in the file name (e.g. Spore_2013-12-20_20-39-07)\n"
            "  b) else a date in the parent folder's name, stored as noon local time:\n"
            "     YYYY-MM-DD (or _ . / no separator; an impossible day like 04-31 becomes\n"
            "     the month's last day), YYYY-MM-XX -> 1st of the month, (YYYY) or\n"
            "     YYYY-XX-XX -> January 1st\n"
            "  c) else no date is written.\n"
            "The .mp4's file dates (Modified, and Finder's Created) are set to the\n"
            "recording date when one was found, otherwise to the original's file date.\n"
            "The date is written to the QuickTime movie/track/media dates, Apple's\n"
            "Keys:CreationDate and XMP, so Apple Photos, Google Photos, Lightroom, Plex and\n"
            "exiftool-based sorters all agree. It is read back after writing; if it didn't\n"
            "stick, the file counts as failed and its original is NOT zipped or deleted.\n\n"
            "Output: for each <dir>/<name>.avi found, writes <dir>/<name>.mp4. Files\n"
            "whose .mp4 already exists are skipped (conversion), but are still archived\n"
            "and deleted if the original is still present (useful for resuming an\n"
            "interrupted run). Conversions are written to a hidden temp file first, so\n"
            "an interrupted run never leaves a half-written .mp4 behind. After all .avi\n"
            "files in a folder are processed, they are added to <dir>/AVI_originals.zip\n"
            "and the loose .avi files are deleted. A failed conversion leaves its .avi\n"
            "untouched. Errors are highlighted in red and listed again at the end; full\n"
            "ffmpeg output for each failure goes to ~/avi2mp4_failures.txt (cleared at\n"
            "the start of each run).\n\n"
            "Examples:\n"
            "  avi2mp4 ~/Movies/Childhood\n"
            "  avi2mp4 ~/Movies/Childhood --metadata-fix   # fix already-converted files\n"
            "  avi2mp4 ~/Movies/Childhood --retry-error    # redo files that failed before"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("root_folder", type=Path, help="Folder to search recursively for .avi files")
    parser.add_argument(
        "--metadata-fix", action="store_true",
        help=("for already-converted .mp4 files, copy the metadata (tags, date, file time) "
              "from their original (loose .avi or inside AVI_originals.zip) without "
              "re-encoding; files that already match are left alone"),
    )
    parser.add_argument(
        "--retry-error", action="store_true",
        help=("compare each AVI_originals.zip against the .mp4 files next to it and "
              "re-convert any original whose .mp4 is missing or unreadable"),
    )
    args = parser.parse_args()

    root = args.root_folder.resolve()
    if not root.is_dir():
        say_error(f"not a folder: {root}")
        raise SystemExit(1)

    hints = {"ffmpeg": "brew install ffmpeg (macOS) or see https://ffmpeg.org/download.html",
             "ffprobe": "brew install ffmpeg (macOS) or see https://ffmpeg.org/download.html",
             "exiftool": "brew install exiftool (macOS) or see https://exiftool.org"}
    missing = [t for t in hints if not shutil.which(t)]
    for tool in missing:
        say_error(f"{tool} is not installed or not in PATH. Install it with: {hints[tool]}")
    if missing:
        raise SystemExit(1)

    failed_log = Path.home() / "avi2mp4_failures.txt"
    failed_log.write_text("")
    run = Run(root=root, failed_log=failed_log)

    try:
        loose, _, zip_folders = scan(root)
        if args.retry_error:
            pass_retry(run, zip_folders)
        pass_convert(run, loose)
        if args.metadata_fix:
            pass_metadata_fix(run, root)
    except KeyboardInterrupt:
        say(yellow("\nInterrupted. Finished files are kept; re-run to continue."))
        raise SystemExit(130)

    say(bold("\n== Summary =="))
    parts = [f"converted {run.converted}"]
    if args.retry_error:
        parts.append(f"retried {run.retried}")
    if args.metadata_fix:
        parts.append(f"metadata fixed {run.fixed}")
    say(green("Done: " + ", ".join(parts) + "."))
    if run.failures:
        say(red(f"{len(run.failures)} error(s):"))
        for path, reason in run.failures:
            say(red(f"  ✖ {reason}: {path}"))
        say(f"Full details (incl. ffmpeg output): {failed_log}")
        raise SystemExit(1)
    say(green("No errors."))


if __name__ == "__main__":
    main()
