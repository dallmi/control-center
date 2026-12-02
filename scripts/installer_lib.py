"""Shared embedding logic for the copy-paste installers.

An installer is one pure-ASCII Python file: a header, one raw triple-quoted
string per bundled text file (collected in a dict named FILES), Base64 string
literals for bundled binary files (a dict named BINARY) and a footer that
writes them out. The header must end with ``FILES = {}`` and ``BINARY = {}``.
"""
import base64


def embed(name: str, text: str) -> str:
    if "'''" in text or text.endswith("\\"):
        raise SystemExit(f"{name}: cannot embed as a raw triple-quoted string")
    return f"\nFILES[{name!r}] = r'''{text}'''\n"


def embed_binary(name: str, data: bytes) -> str:
    """BINARY[name] = ( "<=76 Base64 chars" ... ) - adjacent string literals."""
    b64 = base64.b64encode(data).decode("ascii")
    lines = [b64[i:i + 76] for i in range(0, len(b64), 76)] or [""]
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
