from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image

try:
    from .ui import (Report, counter, dim, heading, interruptible, require_dir, say,
                     say_ok)
except ImportError:  # run directly as `python3 src/scriptlib/sfera_resize.py`
    from ui import Report, counter, dim, heading, interruptible, require_dir, say, say_ok

# (suffix, width in px, JPEG quality or None for PNG)
VARIANTS = [
    ("_high.png", 4500, None),
    ("_medium.png", 800, None),
    ("_low.jpg", 500, 70),
]
VARIANT_SUFFIXES = tuple(s for s, _, _ in VARIANTS)


def _has_alpha(img: Image.Image) -> bool:
    return img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)


def resize_image(input_path: Path, output_path: Path, width: int, quality: int | None = None):
    """Resize image to given width while maintaining aspect ratio."""
    with Image.open(input_path) as img:
        # 16-bit greyscale: scale to 8 bits, as a plain convert() clips nearly all to white.
        if img.mode.startswith("I"):
            img = img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
        # Palette/1-bit images would be resized with nearest-neighbour (jagged),
        # and palette transparency would be lost, so work in RGB(A).
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if _has_alpha(img) else "RGB")
        new_height = max(1, round(img.height * width / img.width))
        img = img.resize((width, new_height), Image.Resampling.LANCZOS)

        if output_path.suffix.lower() in (".jpg", ".jpeg"):
            if img.mode == "RGBA":  # JPEG has no transparency: flatten onto white
                background = Image.new("RGB", img.size, (255, 255, 255))
                background.paste(img, mask=img.getchannel("A"))
                img = background
            img.save(output_path, quality=quality or 85, optimize=True)
        else:
            img.save(output_path)


def process_image(path: Path, report: Report, prefix: str, delete_original: bool) -> bool:
    say(f"{prefix} Resizing {path.name} → {', '.join(path.stem + s for s in VARIANT_SUFFIXES)}")
    try:
        with Image.open(path) as img:
            if img.width < VARIANTS[0][1]:
                say(dim(f"    Note: {img.width}px wide, so {path.stem}_high.png is upscaled"))
        for suffix, width, quality in VARIANTS:
            resize_image(path, path.with_name(path.stem + suffix), width, quality)
    except Exception as e:  # one bad image must not stop the whole batch
        report.fail(path, "could not resize", f"{type(e).__name__}: {e}")
        return False
    say_ok(f"{prefix} ✔ {path.name}")
    if delete_original:
        path.unlink()
        say(dim(f"    Deleted original: {path.name}"))
    return True


def main():
    parser = argparse.ArgumentParser(
        prog="sfera-resize",
        description=(
            "Batch-resize .png picture elements in FOLDER into the three variants the\n"
            "work element loader API expects: a high-res PNG, a medium PNG, and a\n"
            "low-res JPEG."
        ),
        epilog=(
            "For each <name>.png in FOLDER (skipping files already ending in\n"
            "_high.png, _medium.png, or _low.jpg), creates:\n"
            "  <name>_high.png    4500px wide, PNG\n"
            "  <name>_medium.png   800px wide, PNG\n"
            "  <name>_low.jpg       500px wide, JPEG quality 70\n"
            "Aspect ratio is preserved; transparency is flattened to a white\n"
            "background for the JPEG output. The folder is not searched recursively.\n"
            "Errors are highlighted in red and listed again at the end; details go to\n"
            "~/sfera-resize_failures.txt (cleared at the start of each run).\n\n"
            "Examples:\n"
            "  sfera-resize ./elements\n"
            "  sfera-resize ./elements --delete   # remove the original .png after resizing"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("folder", type=Path,
                        help="Folder containing the source .png images (not searched recursively)")
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Delete the original .png file after its 3 variants have been created",
    )
    args = parser.parse_args()

    folder = require_dir(args.folder)
    report = Report("sfera-resize", folder)
    images = sorted(
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() == ".png" and not p.name.startswith("._")
        and not p.name.lower().endswith(VARIANT_SUFFIXES)
    )

    done = 0
    with interruptible("Finished images are kept; re-run to continue."):
        heading(f"Resize: {len(images)} .png file(s)")
        for i, path in enumerate(images, 1):
            done += process_image(path, report, counter(i, len(images)), args.delete)

    report.finish([("resized", done)])


if __name__ == "__main__":
    main()
