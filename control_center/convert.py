"""One-time conversion: the hand-written jobs.toml plus the page's
jobs.ui.toml become one page-owned jobs.toml.

Comments become per-job notes, both originals are kept as backups, and
nothing any job does changes: the result is loaded and compared with what
the originals load to before anything is written. On any failure every file
stays as it was (backups already made may remain).
"""
from __future__ import annotations

import dataclasses
import os
import re
import tomllib
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Mapping

from control_center.config import (
    UI_JOBS_FILE, Config, ConfigError, _decode, is_page_owned, load_config,
)
from control_center.config_doc import read_doc, render
from control_center.state import (
    StateStore, _replace_retrying, _write_atomic,
)

LOCK_NAME = "convert"
JOBS_FILE = "jobs.toml"
STAMP_FORMAT = "%Y%m%d-%H%M%S"
_HEADER_RE = re.compile(r"\s*(\[\[?)(.*?)(\]\]?)\s*")


@dataclass
class ConversionResult:
    state: str  # done | converted | failed | busy
    message: str = ""
    backups: list[str] = field(default_factory=list)  # file names
    logged: str = ""  # when read back from state/conversion.log: its time


# ---------------------------------------------------------------- comments

def _scan(text: str) -> list[dict]:
    """Classify every line of a TOML text, tracking strings and brackets.

    Each entry: kind ("blank", "comment", "job", "sub", "other", "code")
    and the comment text of the line (whole or trailing), or None. A line
    that starts inside a multi-line string or an open array/inline table is
    never a comment line or a header."""
    out = []
    state = None  # the delimiter of the multi-line string we are in
    depth = 0  # open [ and { outside strings
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        start_state, start_depth = state, depth
        comment, code_end = None, len(line)
        i, n = 0, len(line)
        while i < n:
            c = line[i]
            if state is not None:  # inside a multi-line string
                if state == '"""' and c == "\\":
                    i += 2
                    continue
                if line.startswith(state, i):
                    q = state[0]
                    while i < n and line[i] == q:  # """" ends with one "
                        i += 1
                    state = None
                    continue
                i += 1
                continue
            if c == "#":
                comment, code_end = line[i + 1:], i
                break
            if c in "\"'" and line.startswith(c * 3, i):
                state = c * 3
                i += 3
                continue
            if c in "\"'":  # single-line string: ends on this line
                i += 1
                while i < n and line[i] != c:
                    i += 2 if (c == '"' and line[i] == "\\") else 1
                if i >= n:
                    raise ConfigError("cannot read the comments: a string "
                                      f"does not end on its line: {line}")
                i += 1
                continue
            if c in "[{":
                depth += 1
            elif c in "]}":
                depth -= 1
            i += 1
        code = line[:code_end]
        kind = "code"
        if start_state is None and start_depth == 0:
            m = _HEADER_RE.fullmatch(code)
            if not code.strip():
                kind = "comment" if comment is not None else "blank"
            elif m:
                name = re.sub(r"\s+", "", m.group(2))
                if m.group(1) == "[[" and m.group(3) == "]]" and name == "job":
                    kind = "job"
                elif name.startswith("job."):
                    kind = "sub"
                else:
                    kind = "other"
        out.append({"kind": kind, "comment": comment})
    if state is not None or depth != 0:
        raise ConfigError("cannot read the comments: a string or list does "
                          "not end")
    return out


def comments_to_notes(text: str) -> dict[str, list[str]]:
    """Comment lines per job id, in order, without the '#'.

    Whole comment lines and trailing comments inside a [[job]] block go to
    that job; a run of comment lines directly above a [[job]] header (no
    blank line between) goes to the job below; comments at the top of the
    file and in other tables are dropped, as are empty comments."""
    text = text.lstrip("\ufeff")
    raw_jobs = tomllib.loads(text).get("job", [])
    lines = _scan(text)
    if sum(1 for ln in lines if ln["kind"] == "job") != len(raw_jobs):
        raise ConfigError("cannot read the comments: the [[job]] headers "
                          "do not match the jobs")
    per_block: list[list[str]] = [[] for _ in raw_jobs]
    owner = None  # index of the current [[job]] block, None outside jobs
    seen = -1  # index of the last [[job]] header met
    run: list[str] = []  # whole comment lines not yet given to a block

    def flush(to):
        if to is not None:
            per_block[to].extend(run)
        run.clear()

    for ln in lines:
        kind, comment = ln["kind"], ln["comment"]
        if kind == "comment":
            run.append(comment)
            continue
        if kind == "job":
            seen += 1
            owner = seen
            flush(owner)  # directly above the header: the job below
        elif kind == "other":
            flush(owner)
            owner = None
        else:  # blank, code, sub-table header: the run stays where it is
            flush(owner)
        if comment is not None and owner is not None:
            per_block[owner].append(comment)  # trailing comment
    flush(owner)
    notes: dict[str, list[str]] = {}
    for raw_job, comments in zip(raw_jobs, per_block):
        kept = [c.strip() for c in comments if c.strip()]
        jid = raw_job.get("id") if isinstance(raw_job, dict) else None
        if kept and isinstance(jid, str):
            notes.setdefault(jid, []).extend(kept)
    return notes


# ---------------------------------------------------------------- convert

def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as e:
        raise ConfigError(f"{path.name}: cannot read: {e.strerror}") from e


class RestoreFailed(Exception):
    """jobs.toml was replaced and could not be put back."""

    def __init__(self, message: str, backups: list[str]):
        super().__init__(message)
        self.backups = backups


def _move(src: Path, dst: Path) -> None:
    _replace_retrying(src, dst)


def _restore(path: Path, data: bytes) -> None:
    """Put `data` back into `path` byte for byte (BOM, CRLF kept); the temp
    file never stays behind."""
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.restore")
    try:
        tmp.write_bytes(data)
        _replace_retrying(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _comparable(cfg: Config) -> tuple:
    return cfg.settings, [dataclasses.replace(j, source=JOBS_FILE)
                          for j in cfg.jobs]


def _with_notes(jobs: list[dict], notes: dict[str, list[str]]) -> None:
    for job in jobs:
        lines = notes.get(job.get("id"), [])
        if not lines:
            continue
        old = job.get("notes")
        job["notes"] = "\n".join(([old] if old else []) + lines)


def _convert(app_dir: Path, now: datetime,
             env: Mapping[str, str] | None) -> ConversionResult:
    path = app_dir / JOBS_FILE
    ui_path = app_dir / UI_JOBS_FILE
    data = _read(path)
    text = _decode(path, data)
    if is_page_owned(text):
        return ConversionResult("done")

    # 1-2. The originals as loaded today, and one doc from both files.
    before = load_config(path, env=env)
    if before.ui_error:
        raise ConfigError(before.ui_error)
    doc, _ = read_doc(path)
    _with_notes(doc["jobs"], comments_to_notes(text))
    ui_data = None
    if ui_path.exists():
        ui_data = _read(ui_path)
        ui_doc, _ = read_doc(ui_path)
        _with_notes(ui_doc["jobs"],
                    comments_to_notes(_decode(ui_path, ui_data)))
        doc["jobs"] += ui_doc["jobs"]
    new_text = render(doc)

    # 3-4. In the temp file next to jobs.toml: same settings and jobs as
    # before (source aside), then the backups; only then the replace.
    stamp = now.strftime(STAMP_FORMAT)
    backup_dir = app_dir / "state" / "backup"
    backups: list[str] = []

    def verify(tmp: Path) -> None:
        after = load_config(tmp, env=env)
        if _comparable(after) != _comparable(before):
            raise ConfigError("the converted file would load different "
                              "settings or jobs")
        backup_dir.mkdir(parents=True, exist_ok=True)
        # The bytes that were converted, exactly as read.
        name = f"jobs-before-page-{stamp}.toml"
        (backup_dir / name).write_bytes(data)
        backups.append(name)
        if ui_data is not None:
            name = f"jobs.ui-before-page-{stamp}.toml"
            (backup_dir / name).write_bytes(ui_data)
            backups.append(name)

    _write_atomic(path, new_text, verify=verify)
    try:
        if ui_data is not None:
            _move(ui_path, backup_dir / f"jobs.ui-moved-{stamp}.toml")
    except Exception as e:
        try:
            _restore(path, data)
        except Exception as e2:
            raise RestoreFailed(
                f"jobs.toml was converted, but {UI_JOBS_FILE} could not be "
                f"moved ({_why(e)}) and jobs.toml could not be put back "
                f"({_why(e2)}); {UI_JOBS_FILE} is still in place. The "
                f"originals are in state/backup: {', '.join(backups)}",
                list(backups)) from e2
        raise
    return ConversionResult("converted", backups=backups)


def _why(e: BaseException) -> str:
    return str(e) or type(e).__name__


def convert_if_needed(app_dir: Path, store: StateStore, now: datetime,
                      env: Mapping[str, str] | None = None
                      ) -> ConversionResult:
    """Convert jobs.toml (+ jobs.ui.toml) into one page-owned jobs.toml
    unless it already is one. Never raises. On failure no file changes,
    except when jobs.toml was replaced and could not be put back: then the
    message says so and `backups` names the originals."""
    app_dir = Path(app_dir)
    try:
        path = app_dir / JOBS_FILE
        if is_page_owned(_decode(path, _read(path))):
            return ConversionResult("done")
        lock = store.acquire(LOCK_NAME, os.getpid(), now)
        if lock is None:
            return ConversionResult(
                "busy", "another Control Center process is converting "
                "jobs.toml")
        try:
            return _convert(app_dir, now, env)
        finally:
            try:
                lock.release()
            except Exception:  # noqa: BLE001 - the files are already done
                pass  # a stale lock is taken over by the next process
    except RestoreFailed as e:
        return ConversionResult("failed", str(e), e.backups)
    except Exception as e:  # noqa: BLE001 - reported, never raised
        return ConversionResult(
            "failed",
            f"jobs.toml was not converted, nothing changed: {_why(e)}")
