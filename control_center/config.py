"""Load and validate jobs.toml; rewrite the schedule line of one job."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Mapping

from control_center.state import _write_atomic

# Check names per phase; checks.py evaluates them and re-exports these sets.
PRE_CHECKS = frozenset({"new_file", "files_local", "exists", "http_reachable"})
POST_CHECKS = frozenset({"modified"})
CHECKS = PRE_CHECKS | POST_CHECKS
KINDS = {"blocking", "input"}
PERIODS = {"day", "month"}
TIME_RE = re.compile(r"[0-9]{2}:[0-9]{2}")  # used with fullmatch: ASCII only
JOB_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
SETTINGS_KEYS = frozenset({"projects", "conda_root", "conda_env", "remind_at",
                           "port", "holidays"})
JOB_KEYS = frozenset({"id", "name", "cwd", "period", "schedule", "steps", "pre",
                      "post", "vars", "group", "follow_up", "remind_from_day",
                      "pause_seconds", "notes"})
PAGE_HEADER = ("# jobs.toml - written by the Control Center page; "
               "edit jobs in the page.\n")
STEP_KEYS = frozenset({"name", "cmd", "expect_output", "cwd"})
MAX_PAUSE_SECONDS = 3600
CHECK_KEYS = frozenset({"check", "glob", "path", "url", "kind",
                        "name_period"})
PERIOD_GROUPS = ("y", "m")  # named groups a name_period regex must have
BRACE_RE = re.compile(r"\{(\w+)\}")
PCT_RE = re.compile(r"%([^%\s]+)%")


UI_JOBS_FILE = "jobs.ui.toml"


class ConfigError(ValueError):
    """Raised for any problem in jobs.toml."""


@dataclass(frozen=True)
class Check:
    check: str
    target: str
    kind: str = "blocking"
    # new_file only: regex with groups y and m that reads the month a file
    # holds from its name (GEDULD_2026_11_30.xlsx -> 2026-11).
    name_period: str | None = None


@dataclass(frozen=True)
class Step:
    name: str
    cmd: str
    expect_output: str | None = None
    cwd: Path | None = None  # folder this step runs in; None = the job's cwd


WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class Schedule:
    kind: str
    days: str | None = None
    n: int | None = None
    times: tuple[str, ...] = ()
    weekdays: tuple[str, ...] = ()


@dataclass(frozen=True)
class Job:
    id: str
    name: str
    cwd: Path
    period: str
    schedule: Schedule
    steps: tuple[Step, ...]
    pre: tuple[Check, ...]
    post: tuple[Check, ...]
    vars: dict[str, str]
    group: str | None
    follow_up: str
    remind_from_day: int | None
    source: str = "jobs.toml"  # "jobs.ui.toml" for jobs added on the page
    # Wait this long before each step after the first, so a network drive
    # can show what the step before wrote.
    pause_seconds: int = 0


@dataclass(frozen=True)
class Settings:
    projects: str
    conda_root: Path
    conda_env: str
    conda_python: Path
    remind_at: str
    port: int
    holidays: frozenset[date]
    onedrive: str


@dataclass(frozen=True)
class Config:
    path: Path
    settings: Settings
    jobs: tuple[Job, ...]
    ui_error: str | None = None  # set when jobs.ui.toml could not be used

    def job(self, job_id: str) -> Job:
        for j in self.jobs:
            if j.id == job_id:
                return j
        if self.ui_error:
            raise ConfigError(f"unknown job id '{job_id}' ({self.ui_error})")
        raise ConfigError(f"unknown job id '{job_id}'")


# ---------------------------------------------------------------- helpers

def _valid_time(t: object) -> bool:
    if not isinstance(t, str) or not TIME_RE.fullmatch(t):
        return False
    return int(t[:2]) < 24 and int(t[3:]) < 60


def parse_schedule(value: object, where: str) -> Schedule:
    """Parse 'manual' or a schedule table; `where` prefixes error messages."""
    if value == "manual":
        return Schedule("manual")
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: schedule must be 'manual' or a table")
    forms = [k for k in ("days", "business_day", "day", "weekdays")
             if k in value]
    extra = set(value) - {"days", "business_day", "day", "weekdays", "times"}
    if len(forms) != 1 or extra:
        raise ConfigError(
            f"{where}: schedule needs exactly one of days, business_day, day,"
            " weekdays plus times")
    times = value.get("times")
    if (not isinstance(times, list) or not times
            or not all(_valid_time(t) for t in times)):
        raise ConfigError(
            f"{where}: times must be a non-empty list of valid 'HH:MM'")
    form = forms[0]
    if form == "weekdays":
        wd = value["weekdays"]
        if (not isinstance(wd, list) or not wd
                or not all(isinstance(w, str) and w in WEEKDAY_NAMES
                           for w in wd)
                or len(set(wd)) != len(wd)):
            raise ConfigError(
                f"{where}: weekdays must be a non-empty list of distinct "
                f"{', '.join(WEEKDAY_NAMES)}")
        ordered = tuple(w for w in WEEKDAY_NAMES if w in wd)
        return Schedule("weekdays", None, None, tuple(times), ordered)
    if form == "days":
        if value["days"] not in ("business", "daily"):
            raise ConfigError(f"{where}: days must be 'business' or 'daily'")
        return Schedule("days", value["days"], None, tuple(times))
    n = value[form]
    top = 19 if form == "business_day" else 31
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= top:
        raise ConfigError(f"{where}: {form} must be an integer 1..{top}")
    return Schedule(form, None, n, tuple(times))


def format_schedule(s: Schedule) -> str:
    """One-line TOML value for a schedule."""
    if s.kind == "manual":
        return "'manual'"
    times = ", ".join(f"'{t}'" for t in s.times)
    if s.kind == "days":
        head = f"days = '{s.days}'"
    elif s.kind == "weekdays":
        head = "weekdays = [" + ", ".join(f"'{w}'" for w in s.weekdays) + "]"
    else:
        head = f"{s.kind} = {s.n}"
    return f"{{ {head}, times = [{times}] }}"


def expand(text: str, ctx: Mapping[str, str], env: Mapping[str, str],
            where: str) -> str:
    def brace(m: re.Match) -> str:
        name = m.group(1)
        if name not in ctx:
            raise ConfigError(f"{where}: unknown placeholder {{{name}}}")
        if name == "onedrive" and ctx[name] == "":
            raise ConfigError(
                f"{where}: {{onedrive}} used but no OneDrive folder found "
                "(OneDriveCommercial / OneDrive not set)")
        return ctx[name]

    def pct(m: re.Match) -> str:
        return env.get(m.group(1), m.group(0))

    return PCT_RE.sub(pct, BRACE_RE.sub(brace, text))


def _str(table: dict, key: str, where: str, default: str | None = None) -> str:
    if key not in table:
        if default is None:
            raise ConfigError(f"{where}: missing required field '{key}'")
        return default
    if not isinstance(table[key], str):
        raise ConfigError(f"{where}: {key} must be a string")
    return table[key]


def _no_unknown_keys(table: dict, allowed: frozenset, where: str) -> None:
    """A misspelt key would otherwise be ignored without a word."""
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key '{unknown[0]}'")


# ---------------------------------------------------------------- loading

def _load_settings(raw: dict, env: Mapping[str, str]) -> Settings:
    w = "settings"
    _no_unknown_keys(raw, SETTINGS_KEYS, w)
    pct = lambda s: PCT_RE.sub(lambda m: env.get(m.group(1), m.group(0)), s)
    projects = pct(_str(raw, "projects", w))
    conda_root = pct(_str(raw, "conda_root", w))
    conda_env = pct(_str(raw, "conda_env", w))
    remind_at = _str(raw, "remind_at", w, "08:30")
    if not _valid_time(remind_at):
        raise ConfigError(f"{w}: remind_at must be a valid 'HH:MM'")
    port = raw.get("port", 8790)
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 1 <= port <= 65535:
        raise ConfigError(f"{w}: port must be an integer 1..65535")
    hols = set()
    for h in raw.get("holidays", []):
        if isinstance(h, date):
            hols.add(h)
            continue
        try:
            hols.add(date.fromisoformat(h))
        except (TypeError, ValueError):
            raise ConfigError(f"{w}: holidays entry {h!r} is not YYYY-MM-DD")
    onedrive = env.get("OneDriveCommercial") or env.get("OneDrive") or ""
    return Settings(
        projects=projects,
        conda_root=Path(conda_root),
        conda_env=conda_env,
        conda_python=Path(conda_root) / "envs" / conda_env / "python.exe",
        remind_at=remind_at,
        port=port,
        holidays=frozenset(hols),
        onedrive=onedrive,
    )


def _load_checks(raw: object, field: str, allowed: frozenset, jid: str,
                 ctx, env) -> tuple:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(f"job '{jid}': {field} must be a list")
    out = []
    for i, c in enumerate(raw):
        w = f"job '{jid}': {field}[{i}]"
        if not isinstance(c, dict):
            raise ConfigError(f"{w}: must be a table")
        _no_unknown_keys(c, CHECK_KEYS, w)
        kind_name = _str(c, "check", w)
        if kind_name not in CHECKS:
            raise ConfigError(f"{w}: check '{kind_name}' is unknown")
        if kind_name not in allowed:
            raise ConfigError(
                f"{w}: check '{kind_name}' is not allowed in {field} "
                f"(use one of: {', '.join(sorted(allowed))})")
        keys = [k for k in ("glob", "path", "url") if k in c]
        if len(keys) != 1:
            raise ConfigError(f"{w}: needs exactly one of glob, path, url")
        kind = _str(c, "kind", w, "blocking")
        if kind not in KINDS:
            raise ConfigError(f"{w}: kind '{kind}' must be blocking or input")
        target = _expand(_str(c, keys[0], w), ctx, env, f"{w}.{keys[0]}")
        out.append(Check(kind_name, target, kind,
                         _name_period(c, kind_name, w)))
    return tuple(out)


def _name_period(c: dict, kind_name: str, w: str) -> str | None:
    if "name_period" not in c:
        return None
    if kind_name != "new_file":
        raise ConfigError(f"{w}: name_period is only allowed on new_file checks")
    value = c["name_period"]
    if not isinstance(value, str):
        raise ConfigError(f"{w}: name_period must be a string")
    try:
        rx = re.compile(value)
    except re.error as e:
        raise ConfigError(
            f"{w}: name_period is not a valid regular expression: {e}") from e
    missing = [g for g in PERIOD_GROUPS if g not in rx.groupindex]
    if missing:
        raise ConfigError(
            f"{w}: name_period needs the named groups (?P<y>...) for the "
            "year and (?P<m>...) for the month")
    return value


_expand = expand


def is_page_owned(text: str) -> bool:
    """True when the file starts with the page header (BOM ignored)."""
    return text.lstrip("\ufeff").startswith(PAGE_HEADER.rstrip("\n"))


def placeholder_context(settings: Settings) -> dict[str, str]:
    return {
        "projects": settings.projects,
        "conda_python": str(settings.conda_python),
        "onedrive": settings.onedrive,
    }


def _load_job(raw: dict, ctx, env) -> Job:
    jid = raw.get("id")
    if not isinstance(jid, str) or not jid:
        raise ConfigError("job: missing required field 'id'")
    w = f"job '{jid}'"
    if not JOB_ID_RE.fullmatch(jid):
        raise ConfigError(
            f"{w}: id may only use letters, digits, '_' and '-'")
    _no_unknown_keys(raw, JOB_KEYS, w)
    name = _str(raw, "name", w)
    if "notes" in raw and not isinstance(raw["notes"], str):
        raise ConfigError(f"{w}: notes must be a string")
    period = _str(raw, "period", w)
    if period not in PERIODS:
        raise ConfigError(f"{w}: period '{period}' must be day or month")
    cwd = Path(_expand(_str(raw, "cwd", w), ctx, env, f"{w}: cwd"))
    schedule = parse_schedule(raw.get("schedule", "manual"), f"{w}: schedule")
    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ConfigError(f"{w}: steps must be a non-empty list")
    steps = []
    for i, s in enumerate(raw_steps):
        sw = f"{w}: steps[{i}]"
        if not isinstance(s, dict):
            raise ConfigError(f"{sw}: must be a table")
        _no_unknown_keys(s, STEP_KEYS, sw)
        cmd = _expand(_str(s, "cmd", sw), ctx, env, f"{sw}.cmd")
        exp = s.get("expect_output")
        if exp is not None and not isinstance(exp, str):
            raise ConfigError(f"{sw}: expect_output must be a string")
        step_cwd = None
        if "cwd" in s:
            step_cwd = Path(_expand(_str(s, "cwd", sw), ctx, env,
                                    f"{sw}.cwd"))
        steps.append(Step(_str(s, "name", sw), cmd, exp, step_cwd))
    pause = raw.get("pause_seconds", 0)
    if (isinstance(pause, bool) or not isinstance(pause, int)
            or not 0 <= pause <= MAX_PAUSE_SECONDS):
        raise ConfigError(f"{w}: pause_seconds must be an integer "
                          f"0..{MAX_PAUSE_SECONDS}")
    raw_vars = raw.get("vars", {})
    if not isinstance(raw_vars, dict):
        raise ConfigError(f"{w}: vars must be a table")
    vars_ = {k: _expand(_str(raw_vars, k, f"{w}: vars"), ctx, env,
                        f"{w}: vars.{k}") for k in raw_vars}
    group = raw.get("group")
    if group is not None and not isinstance(group, str):
        raise ConfigError(f"{w}: group must be a string")
    remind = raw.get("remind_from_day")
    if remind is not None and (isinstance(remind, bool)
                               or not isinstance(remind, int)
                               or not 1 <= remind <= 31):
        raise ConfigError(f"{w}: remind_from_day must be an integer 1..31")
    pre = _load_checks(raw.get("pre"), "pre", PRE_CHECKS, jid, ctx, env)
    if period != "month" and any(c.name_period for c in pre):
        raise ConfigError(
            f"{w}: name_period marks a month as done, so it needs "
            "period = 'month'")
    return Job(
        id=jid, name=name, cwd=cwd, period=period, schedule=schedule,
        steps=tuple(steps),
        pre=pre,
        post=_load_checks(raw.get("post"), "post", POST_CHECKS, jid, ctx,
                          env),
        vars=vars_, group=group,
        follow_up=_str(raw, "follow_up", w, ""),
        remind_from_day=remind,
        pause_seconds=pause,
    )


def _decode(path: Path, data: bytes) -> str:
    """UTF-8 text without a byte-order mark (Notepad may add one)."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ConfigError(f"{path.name}: not UTF-8 (byte {e.start}) - "
                          f"save {path.name} as UTF-8") from e


def _load_ui_jobs(ui_path: Path, ctx, env, taken: set[str]) -> list[Job]:
    """Jobs of jobs.ui.toml; raises ConfigError/OSError/TOMLDecodeError."""
    if not ui_path.exists():
        return []
    raw = tomllib.loads(_decode(ui_path, ui_path.read_bytes()))
    extra = sorted(set(raw) - {"job"})
    if extra:
        raise ConfigError(f"unknown top-level key '{extra[0]}'")
    jobs, seen = [], set(taken)
    for rj in raw.get("job", []):
        job = replace(_load_job(rj, ctx, env), source=UI_JOBS_FILE)
        if job.id in seen:
            raise ConfigError(f"job '{job.id}': duplicate id")
        seen.add(job.id)
        jobs.append(job)
    return jobs


def load_config(path: Path, env: Mapping[str, str] | None = None,
                ui_path: Path | None = None) -> Config:
    """Read and validate jobs.toml. Raises ConfigError on any problem.

    jobs.ui.toml next to it (or `ui_path`) adds page jobs; a problem there
    never fails the load: Config.ui_error carries it and no page job loads."""
    env = os.environ if env is None else env
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ConfigError(f"{path.name}: cannot read: {e}") from e
    text = _decode(path, data)
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name}: invalid TOML: {e}") from e
    settings = _load_settings(raw.get("settings", {}), env)
    ctx = placeholder_context(settings)
    jobs, seen = [], set()
    for rj in raw.get("job", []):
        job = _load_job(rj, ctx, env)
        if job.id in seen:
            raise ConfigError(f"job '{job.id}': duplicate id")
        seen.add(job.id)
        jobs.append(job)
    ui_path = path.with_name(UI_JOBS_FILE) if ui_path is None else Path(ui_path)
    ui_error = None
    try:
        if not is_page_owned(text):
            jobs += _load_ui_jobs(ui_path, ctx, env, seen)
    except (ConfigError, OSError, tomllib.TOMLDecodeError) as e:
        msg = str(e)
        ui_error = (msg if msg.startswith(f"{UI_JOBS_FILE}: ")
                    else f"{UI_JOBS_FILE}: {msg}")
    return Config(path, settings, tuple(jobs), ui_error)


# ---------------------------------------------------------------- saving

_HEADER_RE = re.compile(r"^\s*\[\[?[A-Za-z0-9_.\-]+\]\]?\s*(#.*)?$")
_ID_RE = re.compile(r"""^\s*id\s*=\s*(['"])(.*?)\1\s*(#.*)?$""")
_SCHED_RE = re.compile(r"^(\s*)schedule\b")


def save_schedule(path: Path, job_id: str, schedule: Schedule) -> None:
    """Rewrite only the `schedule` line of one job; keep everything else."""
    where = f"job '{job_id}': schedule"
    if schedule.kind == "manual":
        parse_schedule("manual", where)
    else:
        parse_schedule(_schedule_table(schedule), where)
    path = Path(path)
    data = path.read_bytes()
    bom = "\ufeff" if data.startswith(b"\xef\xbb\xbf") else ""  # kept
    lines = _decode(path, data).splitlines(keepends=True)

    in_job = False
    id_idx = start = None
    for i, line in enumerate(lines):
        bare = line.rstrip("\r\n")
        if _HEADER_RE.match(bare):
            if id_idx is not None and start is not None:
                break  # next block started: job block ended
            in_job = bare.strip().startswith("[[job]]")
            start = i if in_job else None
            continue
        m = _ID_RE.match(bare) if in_job else None
        if m and m.group(2) == job_id:
            id_idx = i
    if id_idx is None:
        raise ConfigError(f"unknown job id '{job_id}'")

    end = len(lines)
    for i in range(id_idx + 1, len(lines)):
        if _HEADER_RE.match(lines[i].rstrip("\r\n")):
            end = i
            break
    new_value = f"schedule = {format_schedule(schedule)}"
    for i in range(start, end):
        m = _SCHED_RE.match(lines[i])
        if m:
            eol = lines[i][len(lines[i].rstrip("\r\n")):]
            lines[i] = m.group(1) + new_value + eol
            break
    else:
        eol = lines[id_idx][len(lines[id_idx].rstrip("\r\n")):] or "\n"
        if not lines[id_idx].endswith(("\n", "\r")):
            lines[id_idx] += eol
        lines.insert(id_idx + 1, new_value + eol)
    _write_atomic(path, bom + "".join(lines), verify=_valid_toml)


def _valid_toml(tmp: Path) -> None:
    """Abort the save (file untouched) if the rewritten file is not TOML,
    for example when the old schedule value spanned several lines."""
    try:
        tomllib.loads(tmp.read_bytes().decode("utf-8-sig"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(
            f"jobs.toml: not saved - the new schedule line would make the "
            f"file invalid ({e}); keep `schedule` on one line") from e


def _schedule_table(s: Schedule) -> dict:
    d: dict = {"times": list(s.times)}
    if s.kind == "days":
        d["days"] = s.days
    elif s.kind == "weekdays":
        d["weekdays"] = list(s.weekdays)
    else:
        d[s.kind] = s.n
    return d
