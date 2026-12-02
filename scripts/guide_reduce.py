"""Shrink the guide screenshots: adaptive palette (up to 256 colours), optimized
PNG, nothing wider than 1400 px. Prints each size; exits 1 above 80 KB.

    python3 scripts/guide_reduce.py control_center/static/guide/img
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

MAX_WIDTH = 1400
MAX_BYTES = 80 * 1024


def reduce_image(path: Path) -> None:
    img = Image.open(path)
    img.load()
    img = img.convert("RGB")
    if img.width > MAX_WIDTH:
        h = round(img.height * MAX_WIDTH / img.width)
        img = img.resize((MAX_WIDTH, h), Image.LANCZOS)
    small = img.quantize(colors=256, method=Image.Quantize.MEDIANCUT,
                         dither=Image.Dither.NONE)
    small.save(path, format="PNG", optimize=True)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    bad = 0
    for p in sorted(Path(argv[0]).glob("*.png")):
        reduce_image(p)
        size = p.stat().st_size
        with Image.open(p) as im:
            w, h = im.size
        flag = "" if size <= MAX_BYTES else "  TOO BIG"
        print(f"{p.name}: {size / 1024:.1f} KB, {w}x{h}{flag}")
        bad += size > MAX_BYTES
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
