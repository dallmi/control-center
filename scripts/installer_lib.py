"""Shared embedding logic for the copy-paste installers.

An installer is one pure-ASCII Python file: a header, one raw triple-quoted
string per bundled file (collected in a dict named FILES) and a footer that
writes them out. The header must end with ``FILES = {}``.
"""


def embed(name: str, text: str) -> str:
    if "'''" in text or text.endswith("\\"):
        raise SystemExit(f"{name}: cannot embed as a raw triple-quoted string")
    return f"\nFILES[{name!r}] = r'''{text}'''\n"


def render_installer(files: dict[str, str], header: str, footer: str) -> str:
    """Return the installer source; files are embedded in the given order."""
    out = header + "".join(embed(name, text) for name, text in files.items()) + footer
    out.encode("ascii")  # fails loudly on any non-ASCII character
    return out
