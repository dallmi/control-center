"""Load and validate jobs.toml; rewrite the schedule line of one job."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Mapping

CHECKS = {"new_file", "files_local", "exists", "http_reachable", "modified"}
KINDS = {"blocking", "input"}
PERIODS = {"day", "month"}
TIME_RE = re.compile(r"^\d{2}:\d{2}$")
BRACE_RE = re.compile(r"\{(\w+)\}")
PCT_RE = re.compile(r"%([^%\s]+)%")


class ConfigError(ValueError):
    """Raised for any problem in jobs.toml."""


@dataclass(frozen=True)
class Check:
    check: str
    target: str
    kind: str = "blocking"


@dataclass(frozen=True)
class Step:
    name: str
    cmd: str
    expect_output: str | None = None


@dataclass(frozen=True)
class Schedule:
    kind: str
    days: str | None = None
    n: int | None = None
    times: tuple[str, ...] = ()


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

    def job(self, job_id: str) -> Job:
        for j in self.jobs:
            if j.id == job_id:
                return j
        raise ConfigError(f"unknown job id '{job_id}'")


# ---------------------------------------------------------------- helpers

def _valid_time(t: object) -> bool:
    if not isinstance(t, str) or not TIME_RE.match(t):
        return False
    return int(t[:2]) < 24 and int(t[3:]) < 60


def parse_schedule(value: object, where: str) -> Schedule:
    """Parse 'manual' or a schedule table; `where` prefixes error messages."""
    if value == "manual":
        return Schedule("manual")
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: schedule must be 'manual' or a table")
    forms = [k for k in ("days", "business_day", "day") if k in value]
    extra = set(value) - {"days", "business_day", "day", "times"}
    if len(forms) != 1 or extra:
        raise ConfigError(
            f"{where}: schedule needs exactly one of days, business_day, day"
            " plus times")
    times = value.get("times")
    if (not isinstance(times, list) or not times
            or not all(_valid_time(t) for t in times)):
        raise ConfigError(
            f"{where}: times must be a non-empty list of valid 'HH:MM'")
    form = forms[0]
    if form == "days":
        if value["days"] not in ("business", "daily"):
            raise ConfigError(f"{where}: days must be 'business' or 'daily'")
        return Schedule("days", value["days"], None, tuple(times))
    n = value[form]
    top = 23 if form == "business_day" else 31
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
    else:
        head = f"{s.kind} = {s.n}"
    return f"{{ {head}, times = [{times}] }}"


def _expand(text: str, ctx: Mapping[str, str], env: Mapping[str, str],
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


# ---------------------------------------------------------------- loading

def _load_settings(raw: dict, env: Mapping[str, str]) -> Settings:
    w = "settings"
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


def _load_checks(raw: object, field: str, jid: str, ctx, env) -> tuple:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(f"job '{jid}': {field} must be a list")
    out = []
    for i, c in enumerate(raw):
        w = f"job '{jid}': {field}[{i}]"
        if not isinstance(c, dict):
            raise ConfigError(f"{w}: must be a table")
        kind_name = _str(c, "check", w)
        if kind_name not in CHECKS:
            raise ConfigError(f"{w}: check '{kind_name}' is unknown")
        keys = [k for k in ("glob", "path", "url") if k in c]
        if len(keys) != 1:
            raise ConfigError(f"{w}: needs exactly one of glob, path, url")
        kind = _str(c, "kind", w, "blocking")
        if kind not in KINDS:
            raise ConfigError(f"{w}: kind '{kind}' must be blocking or input")
        target = _expand(_str(c, keys[0], w), ctx, env, f"{w}.{keys[0]}")
        out.append(Check(kind_name, target, kind))
    return tuple(out)


def _load_job(raw: dict, ctx, env) -> Job:
    jid = raw.get("id")
    if not isinstance(jid, str) or not jid:
        raise ConfigError("job: missing required field 'id'")
    w = f"job '{jid}'"
    name = _str(raw, "name", w)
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
        cmd = _expand(_str(s, "cmd", sw), ctx, env, f"{sw}.cmd")
        exp = s.get("expect_output")
        if exp is not None and not isinstance(exp, str):
            raise ConfigError(f"{sw}: expect_output must be a string")
        steps.append(Step(_str(s, "name", sw), cmd, exp))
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
    return Job(
        id=jid, name=name, cwd=cwd, period=period, schedule=schedule,
        steps=tuple(steps),
        pre=_load_checks(raw.get("pre"), "pre", jid, ctx, env),
        post=_load_checks(raw.get("post"), "post", jid, ctx, env),
        vars=vars_, group=group,
        follow_up=_str(raw, "follow_up", w, ""),
        remind_from_day=remind,
    )


def load_config(path: Path, env: Mapping[str, str] | None = None) -> Config:
    """Read and validate jobs.toml. Raises ConfigError on any problem."""
    env = os.environ if env is None else env
    path = Path(path)
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except OSError as e:
        raise ConfigError(f"{path.name}: cannot read: {e}") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name}: invalid TOML: {e}") from e
    settings = _load_settings(raw.get("settings", {}), env)
    ctx = {
        "projects": settings.projects,
        "conda_python": str(settings.conda_python),
        "onedrive": settings.onedrive,
    }
    jobs, seen = [], set()
    for rj in raw.get("job", []):
        job = _load_job(rj, ctx, env)
        if job.id in seen:
            raise ConfigError(f"job '{job.id}': duplicate id")
        seen.add(job.id)
        jobs.append(job)
    return Config(path, settings, tuple(jobs))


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
    with open(path, "r", encoding="utf-8", newline="") as f:
        lines = f.read().splitlines(keepends=True)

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
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("".join(lines))


def _schedule_table(s: Schedule) -> dict:
    d: dict = {"times": list(s.times)}
    if s.kind == "days":
        d["days"] = s.days
    else:
        d[s.kind] = s.n
    return d
