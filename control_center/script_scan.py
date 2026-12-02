"""Find the settings a job's scripts offer, and the folders they write to.

Scripts are read as text, never imported or run. What is reported:
environment variables a Python script reads, command-line options that look
like folders (argparse, or a PowerShell `param(...)` block), and absolute
paths written out in the code. Anything computed at run time is left out.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

from control_center.commands import _split_first
from control_center.config import Job, Step
from control_center.script_args import (MAX_BYTES, _MISSING, _literal,
                                        _module_names, options_from_source)

FOLDER_WORDS = ("DIR", "PATH", "OUT", "FOLDER", "ROOT", "DEST")

_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_SEP = re.compile(r"[\\/]")
_PS_MODULE = re.compile(r"(?<![\w-])-m\s+([A-Za-z_][\w.]*)")
_PS_PY = re.compile(r"\"([^\"\r\n]+\.py)\"|'([^'\r\n]+\.py)'|([^\s\"'`()]+\.py)",
                    re.IGNORECASE)
_PS_STRING = re.compile(r"'([^'\r\n]*)'|\"([^\"\r\n]*)\"")
_PS_PARAM = re.compile(
    r"\[string\]\s*\$(\w+)(?:\s*=\s*(?:'([^']*)'|\"([^\"$]*)\"))?",
    re.IGNORECASE)


@dataclass(frozen=True)
class Setting:
    how: str  # "env:NAME" or "option:<step name>:<flag>"
    name: str
    default: str | None
    file: str
    line: int
    folder_like: bool
    step: int


@dataclass(frozen=True)
class PathLiteral:
    folder: str
    file: str
    line: int
    step: int


@dataclass(frozen=True)
class ScanResult:
    settings: tuple[Setting, ...]
    paths: tuple[PathLiteral, ...]


def _has_folder_word(text: str) -> bool:
    up = text.upper()
    return any(w in up for w in FOLDER_WORDS)


def _path_like(text: str | None) -> bool:
    if not text:
        return False
    return bool(_ABS.match(text) or text.startswith(("/", "~", "./", "../"))
                or "\\" in text or "/" in text)


def _read(path: Path) -> str | None:
    try:
        data = path.read_bytes()[:MAX_BYTES + 1]
    except OSError:
        return None
    if len(data) > MAX_BYTES:
        return None
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data:
        return None
    return data.decode("utf-8-sig", errors="replace")


def step_files(step: Step, job_cwd: Path) -> list[Path]:
    """The script a step runs, plus (for a .ps1) the Python files it starts."""
    base = step.cwd or job_cwd
    first, _ = _split_first(step.cmd)
    suffix = first.lower()[-4:]
    if not (suffix == ".ps1" or first.lower().endswith(".py")):
        return []
    main = Path(first)
    if not main.is_absolute():
        main = base / first
    if not main.is_file():
        return []
    files = [main]
    if suffix != ".ps1":
        return files
    text = _read(main) or ""
    candidates: list[Path] = []
    for m in _PS_MODULE.finditer(text):
        candidates.append(base.joinpath(*m.group(1).split(".")).with_suffix(".py"))
    for m in _PS_PY.finditer(text):
        token = m.group(1) or m.group(2) or m.group(3)
        if _DRIVE.match(token) or token.startswith("\\\\"):
            candidates.append(Path(token))
            continue
        root = base
        if token.lower().startswith("$psscriptroot"):
            token, root = token[len("$psscriptroot"):], main.parent
        elif "$" in token:
            continue
        parts = [p for p in _SEP.split(token) if p and p != "."]
        if parts:
            candidates.append(root.joinpath(*parts))
    for cand in candidates:
        if cand not in files and cand.is_file():
            files.append(cand)
    return files


def _rel(path: Path, job_cwd: Path) -> str:
    try:
        return path.relative_to(job_cwd).as_posix()
    except ValueError:
        return str(path)


def _folder_of(text: str, cut: bool) -> str:
    """The folder a written-out path belongs to, with `\\` separators."""
    text = text.replace("/", "\\")
    last = text.rstrip("\\").rsplit("\\", 1)[-1] if not cut else ""
    if cut or "." in last:
        text = text.rsplit("\\", 1)[0] if "\\" in text else text
    text = text.rstrip("\\")
    if re.fullmatch(r"[A-Za-z]:", text):
        text += "\\"
    return text


def _py_scan(source: str):
    """(env settings, path literals) of a Python source as raw tuples."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return [], []
    names = _module_names(tree)
    envs: list[tuple[str, str | None, int]] = []
    paths: list[tuple[str, int]] = []

    def env_name(node):
        value = _literal(node, names)
        return value if isinstance(value, str) and value else None

    def is_environ(node):
        return ((isinstance(node, ast.Attribute) and node.attr == "environ")
                or (isinstance(node, ast.Name) and node.id == "environ"))

    inside_fstring: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for v in node.values:
                inside_fstring.add(id(v))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args:
            f = node.func
            getter = (isinstance(f, ast.Attribute) and (
                (f.attr == "get" and is_environ(f.value)) or f.attr == "getenv")
                or (isinstance(f, ast.Name) and f.id == "getenv"))
            name = env_name(node.args[0]) if getter else None
            if name:
                default = None
                if len(node.args) > 1:
                    value = _literal(node.args[1], names)
                    if isinstance(value, str):
                        default = value
                    elif value is not _MISSING and isinstance(value, (int, float)) \
                            and not isinstance(value, bool):
                        default = str(value)
                envs.append((name, default, node.lineno))
        elif (isinstance(node, ast.Subscript) and is_environ(node.value)
              and isinstance(node.ctx, ast.Load)):
            name = env_name(node.slice)
            if name:
                envs.append((name, None, node.lineno))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in inside_fstring:
            if "\n" not in node.value and _ABS.match(node.value):
                paths.append((_folder_of(node.value, False), node.lineno))
        elif isinstance(node, ast.JoinedStr) and node.values:
            head = node.values[0]
            if (isinstance(head, ast.Constant) and isinstance(head.value, str)
                    and "\n" not in head.value and _ABS.match(head.value)):
                cut = len(node.values) > 1
                paths.append((_folder_of(head.value, cut), node.lineno))
    envs.sort(key=lambda e: e[2])
    paths.sort(key=lambda p: p[1])
    return envs, paths


def _argparse_settings(source: str, step_name: str):
    """(how, flag, default, line, folder_like) for folder-like options."""
    found = []
    lines = source.splitlines()
    for opt in options_from_source(source)["options"]:
        if opt["kind"] in ("flag", "positional") or not opt["name"].startswith("-"):
            continue
        default = opt["default"]
        text = " ".join([opt["name"], *opt["flags"], opt["help"]])
        if not (_has_folder_word(text) or _path_like(default)):
            continue
        line = next((i for i, ln in enumerate(lines, 1)
                     if f'"{opt["name"]}"' in ln or f"'{opt['name']}'" in ln), 1)
        found.append((f"option:{step_name}:{opt['name']}", opt["name"],
                      default, line, True))
    return found


def _ps1_scan(text: str, step_name: str, with_params: bool):
    params = []
    paths: list[tuple[str, int]] = []
    lines = text.splitlines()
    if with_params:
        start = next((i for i, ln in enumerate(lines)
                      if re.match(r"\s*param\s*\(", ln, re.IGNORECASE)), None)
        if start is not None:
            depth = 0
            for i in range(start, len(lines)):
                for m in _PS_PARAM.finditer(lines[i]):
                    default = m.group(2) if m.group(2) is not None else m.group(3)
                    params.append((m.group(1), default, i + 1))
                depth += lines[i].count("(") - lines[i].count(")")
                if depth <= 0:
                    break
    for no, ln in enumerate(lines, 1):
        for m in _PS_STRING.finditer(ln):
            single = m.group(1) is not None
            text_ = m.group(1) if single else m.group(2)
            if not _ABS.match(text_):
                continue
            cut = False
            if not single and "$" in text_:
                text_, cut = text_[:text_.index("$")], True
            paths.append((_folder_of(text_, cut), no))
    return params, paths


def scan_job(job: Job) -> ScanResult:
    settings: dict[str, Setting] = {}
    paths: list[PathLiteral] = []

    def add(how, name, default, file, line, folder_like, idx):
        if how not in settings:
            settings[how] = Setting(how, name, default, file, line,
                                    folder_like, idx)

    for idx, step in enumerate(job.steps):
        for n, path in enumerate(step_files(step, job.cwd)):
            text = _read(path)
            if text is None:
                continue
            rel = _rel(path, job.cwd)
            if path.suffix.lower() == ".ps1":
                params, found = _ps1_scan(text, step.name, n == 0)
                for name, default, line in params:
                    add(f"option:{step.name}:-{name}", f"-{name}", default,
                        rel, line, _has_folder_word(name) or _path_like(default),
                        idx)
                for folder, line in found:
                    paths.append(PathLiteral(folder, rel, line, idx))
                continue
            envs, found = _py_scan(text)
            for name, default, line in envs:
                add(f"env:{name}", name, default, rel, line,
                    _has_folder_word(name) or _path_like(default), idx)
            if n == 0:
                for how, name, default, line, fl in _argparse_settings(
                        text, step.name):
                    add(how, name, default, rel, line, fl, idx)
            for folder, line in found:
                paths.append(PathLiteral(folder, rel, line, idx))
    return ScanResult(tuple(settings.values()), tuple(paths))
