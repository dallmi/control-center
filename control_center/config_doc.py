"""The page-owned jobs.toml as raw data: read it, render it, save it, edit it.

The page edits the values as written ({projects}, %APPDATA% stay unexpanded),
never what load_config expands them to. Every save renders the whole file in
one fixed layout, validates it with load_config from a temp file, backs up
the current file and only then replaces it. load_config stays the one
validator.
"""
from __future__ import annotations

import copy
import hashlib
import os
import re
import shutil
import tomllib
from datetime import date, datetime, time
from pathlib import Path

from control_center.config import (
    PAGE_HEADER, ConfigError, Settings, _decode, expand, format_schedule,
    load_config, parse_schedule, placeholder_context,
)
from control_center.state import _write_atomic

Doc = dict  # {"settings": dict, "jobs": list[dict]}, values as written

KEEP_BACKUPS = 20
# Only the backups save() makes; jobs-before-page-*.toml and others stay.
BACKUP_RE = re.compile(r"jobs-(\d{8}-\d{6})(?:-(\d+))?\.toml")
SETTINGS_ORDER = ("projects", "conda_root", "conda_env", "remind_at", "port",
                  "holidays")
JOB_ORDER = ("id", "name", "group", "cwd", "period", "schedule",
             "remind_from_day", "pause_seconds", "vars", "steps", "pre",
             "post", "outputs", "watch", "follow_up", "notes")
STEP_ORDER = ("name", "cmd", "cwd", "expect_output")
CHECK_ORDER = ("check", "glob", "path", "url", "kind", "name_period")
CHECK_DEFAULTS = {"kind": "blocking"}
OUTPUT_ORDER = ("source", "kind", "deliver_to", "how", "setting_folder",
                "versions", "subfolder", "date", "shift", "shift_unit",
                "required")
OUTPUT_DEFAULTS = {"kind": "file", "versions": "newest", "date": "run",
                   "shift": 0, "shift_unit": "month", "how": "copy",
                   "required": False}
LIST_KEYS = ("steps", "pre", "post", "outputs")  # one inline table per line
BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
MISSING_UI = "jobs.ui.toml.none"  # never exists: validation reads no page jobs
RESERVED_IDS = ("remind",)  # CC-remind is the reminder task


class VersionConflict(ConfigError):
    """jobs.toml changed on disk since the doc was read; the caller maps it
    to 409."""


# ---------------------------------------------------------------- ids, paths

def make_id(stem: str, taken: set[str]) -> str:
    """A job id from a file stem, unique among `taken`."""
    base = re.sub(r"[^a-z0-9_-]", "_", stem.lower()).strip("_") or "job"
    low = {t.lower() for t in taken}  # Task Scheduler/NTFS ignore case
    if base not in low:
        return base
    n = 2
    while f"{base}_{n}" in low:
        n += 1
    return f"{base}_{n}"


def _with_placeholder(path: str, projects: str) -> str:
    """`path` written as {projects}... when it lies in that folder."""
    path = os.path.normpath(path)
    proj = os.path.normpath(projects)
    key, proj_key = os.path.normcase(path), os.path.normcase(proj)
    if key == proj_key:
        return "{projects}"
    head = proj_key if proj_key.endswith(os.sep) else proj_key + os.sep
    if not key.startswith(head):
        return path
    rest = path[len(head):]
    # {projects} expands to the setting as written; add the separator only
    # when the setting does not end with one.
    sep = "" if projects.endswith(("\\", "/")) else os.sep
    return "{projects}" + sep + rest


def written_path(path: str, raw_cwd: str | None, settings: Settings,
                 env) -> str:
    """`path` the way the config should hold it: relative to the expanded
    `raw_cwd` when it lies inside, else {projects}\\... when it lies in the
    projects folder, else as given. Raises ConfigError when `raw_cwd` holds
    an unknown placeholder."""
    path = os.path.normpath(path)
    if raw_cwd:
        cwd = os.path.normpath(expand(
            raw_cwd, placeholder_context(settings), env, "cwd"))
        key, cwd_key = os.path.normcase(path), os.path.normcase(cwd)
        if key == cwd_key:
            return "."
        head = cwd_key if cwd_key.endswith(os.sep) else cwd_key + os.sep
        if key.startswith(head):
            return path[len(head):]
    return _with_placeholder(path, settings.projects)


# ---------------------------------------------------------------- read

def _version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_doc(path: Path) -> tuple[Doc, str]:
    """The file as plain data plus its version (SHA-256 of the bytes)."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ConfigError(f"{path.name}: cannot read: {e}") from e
    try:
        raw = tomllib.loads(_decode(path, data))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name}: invalid TOML: {e}") from e
    settings, jobs = raw.get("settings", {}), raw.get("job", [])
    if not isinstance(settings, dict):
        raise ConfigError(f"{path.name}: [settings] must be a table")
    if not (isinstance(jobs, list)
            and all(isinstance(j, dict) for j in jobs)):
        raise ConfigError(
            f"{path.name}: 'job' must be a list of [[job]] tables")
    settings = dict(settings)
    hols = settings.get("holidays")
    if isinstance(hols, list):  # a hand-written 2026-12-25 reads as a date
        settings["holidays"] = [h.isoformat() if isinstance(h, date) else h
                                for h in hols]
    return {"settings": settings, "jobs": list(jobs)}, _version(data)


# ---------------------------------------------------------------- render

def toml_str(s: str) -> str:
    """A TOML string that tomllib reads back as exactly `s`."""
    if not any(c == "'" or ord(c) < 0x20 or ord(c) == 0x7F for c in s):
        return f"'{s}'"
    out = []
    for c in s:
        if c in '"\\':
            out.append("\\" + c)
        elif c == "\t":
            out.append("\\t")
        elif c == "\n":
            out.append("\\n")
        elif c == "\r":
            out.append("\\r")
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            out.append(f"\\u{ord(c):04X}")
        else:
            out.append(c)
    return '"' + "".join(out) + '"'


def _multiline(s: str) -> str:
    """A multi-line basic string; the newline after the opening quotes is
    dropped by TOML, so the text reads back unchanged."""
    out = []
    for c in s:
        if c in '"\\':
            out.append("\\" + c)  # every quote escaped: no """ can form
        elif c in "\n\t":
            out.append(c)
        elif c == "\r":
            out.append("\\r")
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            out.append(f"\\u{ord(c):04X}")
        else:
            out.append(c)
    return '"""\n' + "".join(out) + '"""'


def _key(k: str) -> str:
    return k if BARE_KEY_RE.fullmatch(k) else toml_str(k)


def _ordered(table: dict, order: tuple[str, ...]) -> list[str]:
    """Known keys in `order`, then any others as found (load_config refuses
    those, with its own message)."""
    return [k for k in order if k in table] + \
        [k for k in table if k not in order]


def _inline(table: dict, order: tuple[str, ...] = (),
            defaults: dict | None = None) -> str:
    """One inline table; None values and `defaults` are left out."""
    defaults = defaults or {}
    parts = [f"{_key(k)} = {_value(table[k])}"
             for k in _ordered(table, order)
             if table[k] is not None
             and not (k in defaults and table[k] == defaults[k])]
    return "{ " + ", ".join(parts) + " }" if parts else "{}"


def _value(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return toml_str(v)
    if isinstance(v, (date, datetime, time)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return _inline(v)
    raise ConfigError(f"cannot write value {v!r}")


def _omitted(key: str, v: object) -> bool:
    """Absent, empty or default: left out of the file."""
    if v is None:
        return True
    if key in ("group", "follow_up", "notes", "vars", "pre", "post",
               "outputs", "watch"):
        return v in ("", {}, [])
    if key == "pause_seconds":
        return v == 0 and not isinstance(v, bool)
    return False


def _item(key: str, x: object) -> str:
    """One step (or check) of `key`, as an inline table."""
    if not isinstance(x, dict):
        return _value(x)
    if key == "steps":
        return _inline(x, STEP_ORDER)
    if key == "outputs":
        return _inline(x, OUTPUT_ORDER, OUTPUT_DEFAULTS)
    return _inline(x, CHECK_ORDER, CHECK_DEFAULTS)


def _render_job(job: dict) -> str:
    lines = ["", "[[job]]"]
    for k in _ordered(job, JOB_ORDER):
        v = job[k]
        if _omitted(k, v):
            continue
        if k == "schedule":  # one line, so a reader can find and edit it
            sched = parse_schedule(v, f"job '{job.get('id')}': schedule")
            lines.append(f"schedule = {format_schedule(sched)}")
        elif k in LIST_KEYS and isinstance(v, list):
            lines.append(f"{k} = [")
            lines += [f"  {_item(k, x)}," for x in v]
            lines.append("]")
        elif k == "notes" and isinstance(v, str):
            lines.append(f"notes = {_multiline(v)}")
        else:
            lines.append(f"{_key(k):<8} = {_value(v)}")
    return "\n".join(lines) + "\n"


def render(doc: Doc) -> str:
    """The whole jobs.toml for this doc, in the page's fixed layout."""
    settings = doc["settings"]
    out = [PAGE_HEADER, "\n[settings]\n"]
    out += [f"{_key(k):<10} = {_value(settings[k])}\n"
            for k in _ordered(settings, SETTINGS_ORDER)
            if settings[k] is not None]
    out += [_render_job(j) for j in doc["jobs"]]
    return "".join(out)


# ---------------------------------------------------------------- save

def _backups(backup_dir: Path) -> list[tuple[tuple[str, int], Path]]:
    """Backup files, oldest first, keyed by (stamp, suffix number)."""
    found = []
    for p in backup_dir.iterdir():
        m = BACKUP_RE.fullmatch(p.name)
        if m:
            found.append(((m.group(1), int(m.group(2) or 1)), p))
    return sorted(found)


def _backup(path: Path, backup_dir: Path) -> None:
    """Copy the current file to backup_dir; keep the newest KEEP_BACKUPS."""
    if not path.exists():
        return
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # A copy in the same second gets the next suffix after the highest one
    # present, so it always sorts as the newest (even after pruning).
    n = 1 + max((key[1] for key, _ in _backups(backup_dir)
                 if key[0] == stamp), default=0)
    suffix = "" if n == 1 else f"-{n}"
    shutil.copyfile(path, backup_dir / f"jobs-{stamp}{suffix}.toml")
    for _, p in _backups(backup_dir)[:-KEEP_BACKUPS]:
        p.unlink()


def save(path: Path, doc: Doc, expected_version: str,
         backup_dir: Path) -> str:
    """Write `doc` to `path` when the file is still at `expected_version`;
    returns the new version. Raises VersionConflict when the file changed,
    ConfigError (file untouched, no backup) when load_config refuses it."""
    path = Path(path)
    try:
        current = path.read_bytes()
    except OSError as e:
        raise ConfigError(f"{path.name}: cannot read: {e}") from e
    if _version(current) != expected_version:
        raise VersionConflict(
            f"{path.name} changed on disk since the page read it - reload "
            "and apply your change again")
    text = render(doc)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as e:  # a lone surrogate, e.g. from JSON
        line = text[:e.start].rsplit("\n", 1)[-1]
        line = line.encode("utf-8", "replace").decode("utf-8")
        raise ConfigError(
            "not saved - a broken character that cannot be written as "
            f"UTF-8 follows: {line}") from e

    def verify(tmp: Path) -> None:
        load_config(tmp, ui_path=tmp.with_name(MISSING_UI))
        _backup(path, Path(backup_dir))

    _write_atomic(path, text, verify=verify)
    return _version(text.encode("utf-8"))


# ---------------------------------------------------------------- page input

MULTILINE_KEYS = ("notes", "follow_up")  # job texts that may span lines


def _control(c: str, multiline: bool) -> bool:
    """A control character the page may not write (a tab always may; line
    breaks only where the field spans lines)."""
    if c == "\t" or (multiline and c in "\r\n"):
        return False
    return ord(c) < 0x20 or ord(c) == 0x7F


def _check_text(value: object, where: str, multiline: bool = False) -> None:
    """Raise ConfigError when a string in `value` (also inside lists and
    tables, keys included) holds a control character. `where` names the
    field as the loader does: steps[1].cmd, vars.KEY, holidays[0]."""
    if isinstance(value, str):
        if any(_control(c, multiline) for c in value):
            if multiline:
                raise ConfigError(
                    f"{where} must not contain control characters other "
                    "than line breaks and tabs")
            raise ConfigError(
                f"{where} must be a single line without control characters")
    elif isinstance(value, list):
        for i, x in enumerate(value):
            _check_text(x, f"{where}[{i}]")
    elif isinstance(value, dict):
        for k, x in value.items():
            _check_text(k, f"{where} key")
            _check_text(x, f"{where}.{k}")


def _check_job_text(job: dict) -> None:
    """The control-character check for one job from the page; only `notes`
    and `follow_up` may span lines."""
    w = f"job '{job.get('id')}'"
    for k, v in job.items():
        _check_text(k, f"{w}: key")
        _check_text(v, f"{w}: {k}", multiline=(k in MULTILINE_KEYS))


# ---------------------------------------------------------------- edits

def _index(doc: Doc, job_id: str) -> int:
    for i, j in enumerate(doc["jobs"]):
        if j.get("id") == job_id:
            return i
    raise KeyError(job_id)


def add_job(doc: Doc, job: dict) -> Doc:
    """`doc` plus `job`; a job without an id gets one from its name."""
    new, job = copy.deepcopy(doc), copy.deepcopy(job)
    taken = {j["id"] for j in new["jobs"] if isinstance(j.get("id"), str)}
    if "id" not in job:
        name = job.get("name")
        if not isinstance(name, str):
            raise ConfigError("job: missing required field 'name'")
        job = {"id": make_id(name, taken | set(RESERVED_IDS)), **job}
    elif not isinstance(job["id"], str):
        raise ConfigError("job: id must be a string")
    elif job["id"].lower() in RESERVED_IDS:
        raise ConfigError(
            f"job id '{job['id']}' is reserved for the reminder task")
    elif job["id"].lower() in {t.lower() for t in taken}:
        # Task Scheduler and NTFS ignore case: CC-cplan is CC-CPLAN.
        raise ConfigError(f"job '{job['id']}': id is taken (ids ignore case)")
    _check_job_text(job)
    new["jobs"].append(job)
    return new


def replace_job(doc: Doc, job_id: str, job: dict) -> Doc:
    """`doc` with job `job_id` replaced by `job`; the id stays the same."""
    new = copy.deepcopy(doc)
    i = _index(new, job_id)
    job = copy.deepcopy(job)
    if job.setdefault("id", job_id) != job_id:
        raise ConfigError(f"job '{job_id}': the id cannot be changed")
    _check_job_text(job)
    new["jobs"][i] = job
    return new


def delete_job(doc: Doc, job_id: str) -> Doc:
    new = copy.deepcopy(doc)
    del new["jobs"][_index(new, job_id)]
    return new


def replace_settings(doc: Doc, settings: dict) -> Doc:
    for k, v in settings.items():
        _check_text(k, "settings: key")
        _check_text(v, f"settings: {k}")
    new = copy.deepcopy(doc)
    new["settings"] = copy.deepcopy(settings)
    return new


def set_schedule(doc: Doc, job_id: str, schedule_value: str | dict,
                 period: str) -> Doc:
    """`doc` with a new schedule and period for job `job_id`."""
    new = copy.deepcopy(doc)
    job = new["jobs"][_index(new, job_id)]
    _check_text(schedule_value, f"job '{job_id}': schedule")
    _check_text(period, f"job '{job_id}': period")
    job["schedule"] = copy.deepcopy(schedule_value)
    job["period"] = period
    return new
