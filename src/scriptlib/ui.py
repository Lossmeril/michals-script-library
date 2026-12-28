"""Shared console output for all scriptlib commands, so they look and behave alike.

Conventions every command follows:
  == Section ==                     bold heading for each phase of work
  [3/10] Converting a.flac → …      one line per item, numbered
  [3/10] ✔ a.aif                    green on success
  [3/10] Skipping (…)               dim for no-op / informational lines
  ⚠ something odd                   yellow warning, work continues
  ✖ ERROR: reason: path             red, with a short excerpt of tool output
  == Summary ==                     counts, then every error listed again
Errors (with full tool output) go to ~/<command>_failures.txt, cleared each run.
Exit code: 0 = no errors, 1 = some item failed or bad arguments, 130 = Ctrl-C.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

IS_TTY = sys.stdout.isatty()
COLOR = IS_TTY and not os.environ.get("NO_COLOR")


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def red(t): return _c("1;31", t)
def yellow(t): return _c("33", t)
def green(t): return _c("32", t)
def dim(t): return _c("2", t)
def bold(t): return _c("1", t)


# --------------------------------------------------------------------------- #
# Basic output
# --------------------------------------------------------------------------- #

_transient_line_active = False


def _clear_transient():
    global _transient_line_active
    if _transient_line_active:
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()
        _transient_line_active = False


def status(msg: str):
    """Show a one-line, self-erasing status (e.g. "Extracting…"). TTY only."""
    global _transient_line_active
    if not IS_TTY:
        return
    width = shutil.get_terminal_size((100, 20)).columns
    if len(msg) > width - 1:
        msg = msg[: max(0, width - 2)] + "…"
    sys.stdout.write(f"\r\033[K{msg}")
    sys.stdout.flush()
    _transient_line_active = True


def clear_status():
    _clear_transient()


def say(msg: str = ""):
    _clear_transient()
    print(msg, flush=True)


def heading(title: str):
    say(bold(f"\n== {title} =="))


def counter(i: int, total: int) -> str:
    """"[ 3/10]" style prefix, padded so lines stay aligned."""
    w = len(str(total))
    return f"[{i:>{w}}/{total}]"


def say_ok(msg: str):
    say(green(msg))


def say_info(msg: str):
    say(dim(msg))


def say_warn(msg: str):
    say(yellow(f"⚠ {msg}"))


def ask(question: str, choices: str) -> str:
    """Ask until one of the `choices` letters is typed. Ctrl-D counts as the last one."""
    _clear_transient()
    while True:
        try:
            answer = input(f"{question} [{'/'.join(choices)}] ").strip().lower()
        except EOFError:
            say()
            return choices[-1]
        if len(answer) == 1 and answer in choices:
            return answer


_ERROR_HINT = re.compile(
    r"error|invalid|not divisible|failed|no such|unsupported|cannot|could not|"
    r"not found|permission denied|corrupt|truncated|unknown",
    re.IGNORECASE,
)


def excerpt(detail: str, limit: int = 4) -> list[str]:
    """Pick the most useful few lines of a tool's output.

    Tools like ffmpeg print the real cause early and a generic "Conversion failed!"
    at the end, so just taking the last lines hides the cause. Prefer lines that
    look like errors (first ones first), and always keep the final line.
    """
    lines = [l.rstrip() for l in detail.strip().splitlines() if l.strip()]
    if len(lines) <= limit:
        return lines
    hits = [i for i, l in enumerate(lines) if _ERROR_HINT.search(l)]
    picked = set(hits[: limit - 1]) | {len(lines) - 1}
    for i in range(len(lines) - 1, -1, -1):  # top up with trailing context
        if len(picked) >= limit:
            break
        picked.add(i)
    return [lines[i] for i in sorted(picked)]


def say_error(msg: str, detail: str = ""):
    say(red(f"✖ ERROR: {msg}"))
    if detail:
        for line in excerpt(detail):
            say(red(f"    │ {line}"))


# --------------------------------------------------------------------------- #
# Progress bar (for long single items, e.g. a video transcode)
# --------------------------------------------------------------------------- #

def fmt_secs(s: float) -> str:
    s = max(0, int(s))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class ProgressBar:
    """Single-line, in-place progress bar. `position`/`total` are in seconds."""

    def __init__(self, prefix: str, total: float):
        self.prefix = prefix
        self.total = total
        self.started = time.monotonic()
        self.last_draw = 0.0

    def update(self, position: float, speed: Optional[float] = None):
        global _transient_line_active
        if not IS_TTY:
            return
        now = time.monotonic()
        if now - self.last_draw < 0.2:
            return
        self.last_draw = now

        width = shutil.get_terminal_size((100, 20)).columns
        if self.total > 0:
            frac = min(1.0, position / self.total)
            eta = ""
            if speed and speed > 0:
                eta = f"ETA {fmt_secs((self.total - position) / speed)}"
            stats = (f" {frac * 100:5.1f}%  {fmt_secs(position)}/{fmt_secs(self.total)}"
                     f"  {speed or 0:.1f}x  {eta}")
        else:
            frac = None
            stats = f" {fmt_secs(position)}  {fmt_secs(now - self.started)} elapsed"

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
        _transient_line_active = True


# --------------------------------------------------------------------------- #
# Run bookkeeping: failures, summary, exit codes
# --------------------------------------------------------------------------- #

class Report:
    """Collects failures for one command run and prints the shared summary."""

    def __init__(self, prog: str, root: Optional[Path] = None):
        self.prog = prog
        self.root = root
        self.failures: list[tuple[Path, str]] = []
        self.log_path = Path.home() / f"{prog}_failures.txt"
        self.log_path.write_text("")

    def rel(self, p: Path) -> str:
        """Path relative to the folder being processed, for shorter lines."""
        if self.root is not None:
            try:
                return str(Path(p).relative_to(self.root))
            except ValueError:
                pass
        return str(p)

    def fail(self, path: Path, reason: str, detail: str = ""):
        say_error(f"{reason}: {path}", detail)
        self.failures.append((Path(path), reason))
        with open(self.log_path, "a") as log:
            log.write(f"=== {reason}: {path}\n")
            if detail:
                log.write(detail.rstrip() + "\n")
            log.write("\n")

    def finish(self, counts: list[tuple[str, int]]):
        """Print the summary and exit: 0 if no errors, 1 otherwise."""
        heading("Summary")
        parts = [f"{label} {n}" for label, n in counts]
        say_ok("Done: " + ", ".join(parts) + ".")
        if self.failures:
            say(red(f"{len(self.failures)} error(s):"))
            for path, reason in self.failures:
                say(red(f"  ✖ {reason}: {path}"))
            say(f"Full details: {self.log_path}")
            raise SystemExit(1)
        say_ok("No errors.")


# --------------------------------------------------------------------------- #
# Startup checks
# --------------------------------------------------------------------------- #

INSTALL_HINTS = {
    "ffmpeg": "brew install ffmpeg (macOS) or see https://ffmpeg.org/download.html",
    "ffprobe": "brew install ffmpeg (macOS) or see https://ffmpeg.org/download.html",
    "exiftool": "brew install exiftool (macOS) or see https://exiftool.org",
    "unar": "brew install unar (macOS)",
}


def require_tools(*tools: str):
    """Exit with a clear message if any external program is missing."""
    missing = [t for t in tools if not shutil.which(t)]
    for tool in missing:
        hint = INSTALL_HINTS.get(tool)
        say_error(f"{tool} is not installed or not in PATH."
                  + (f" Install it with: {hint}" if hint else ""))
    if missing:
        raise SystemExit(1)


def require_dir(path: Path, what: str = "folder") -> Path:
    """Resolve `path` and exit with a clear message if it isn't an existing folder."""
    path = Path(path).expanduser().resolve()
    if not path.is_dir():
        say_error(f"{what} not found (or not a folder): {path}")
        raise SystemExit(1)
    return path


def is_readable(path: Path) -> bool:
    """False for unreadable files, e.g. iCloud placeholders not downloaded yet."""
    try:
        with open(path, "rb") as f:
            f.read(1)
        return True
    except OSError:
        return False


@contextmanager
def interruptible(note: str = "Finished items are kept; re-run to continue.") -> Iterator[None]:
    """Turn Ctrl-C into a short message and exit code 130 instead of a traceback."""
    try:
        yield
    except KeyboardInterrupt:
        say(yellow(f"\nInterrupted. {note}"))
        raise SystemExit(130)
