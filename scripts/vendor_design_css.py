"""Copy the design-system CSS into control_center/static as pure ASCII.

Everything the installer ships is pure ASCII, so every non-ASCII character is
replaced by a CSS escape (backslash, six hex digits, one space), which CSS
reads as the same character.

    python scripts/vendor_design_css.py            # default source
    python scripts/vendor_design_css.py <source>   # another copy of the CSS
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = ROOT / ".." / ".." / ".." / "00-design-system" / \
    "corporate-design-system.css"
TARGET = ROOT / "control_center" / "static" / "design-system.css"
HEADER = ("/* vendored from the design system; regenerate with "
          "scripts/vendor_design_css.py */\n")


def to_ascii(css: str) -> str:
    return "".join(c if ord(c) < 128 else f"\\{ord(c):06X} " for c in css)


def main(argv):
    source = Path(argv[0]) if argv else DEFAULT_SOURCE
    css = source.read_text(encoding="utf-8")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(HEADER + to_ascii(css), encoding="ascii", newline="\n")
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
