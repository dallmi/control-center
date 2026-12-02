"""Shared embedding logic for the copy-paste installers.

An installer is one pure-ASCII Python file: a header, one raw triple-quoted
string per bundled text file (collected in a dict named FILES), Base64 string
literals for bundled binary files (a dict named BINARY) and a footer that
writes them out. The header must end with ``FILES = {}`` and ``BINARY = {}``.
"""
import base64
import re


def embed(name: str, text: str) -> str:
    if "'''" in text or text.endswith("\\"):
        raise SystemExit(f"{name}: cannot embed as a raw triple-quoted string")
    return f"\nFILES[{name!r}] = r'''{text}'''\n"


# Random Base64 can spell what the public-repository check looks for (the
# brand name, a T-number, a long hex literal). That check works line by line, so such a line is
# split in the middle of the match; adjacent string literals join again.
_RISKY = [re.compile(p) for p in (
    r"(^|[^A-Za-z])[Uu][Bb][Ss]|[a-z]U[Bb][Ss]([A-Z_]|$)",
    r"(^|[^A-Za-z0-9])[tT][0-9]{6}([^0-9]|$)",
    r"^[0-9a-fA-F]{40,}$",   # a quoted literal of only hex digits
)]


def _safe_split(line: str) -> list[str]:
    for rx in _RISKY:
        m = rx.search(line)
        if m and m.end() - m.start() >= 2:
            cut = (m.start() + m.end()) // 2
            return _safe_split(line[:cut]) + _safe_split(line[cut:])
    return [line]


def embed_binary(name: str, data: bytes) -> str:
    """BINARY[name] = ( "<=76 Base64 chars" ... ) - adjacent string literals."""
    b64 = base64.b64encode(data).decode("ascii")
    lines = [ln for i in range(0, len(b64), 76)
             for ln in _safe_split(b64[i:i + 76])] or [""]
    body = "\n".join(f'    "{line}"' for line in lines)
    return f"\nBINARY[{name!r}] = (\n{body}\n)\n"


def render_installer(files: dict[str, str], header: str, footer: str,
                     binaries: dict[str, bytes] | None = None) -> str:
    """Return the installer source; files are embedded in the given order,
    binary files (if any) after the text files."""
    out = (header + "".join(embed(n, t) for n, t in files.items())
           + "".join(embed_binary(n, d) for n, d in (binaries or {}).items())
           + footer)
    out.encode("ascii")  # fails loudly on any non-ASCII character
    return out
