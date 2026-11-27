"""Jobs added on the page, kept in jobs.ui.toml: one Python script, or
several that run one after another (each only when the one before succeeded).

The page owns that file. Every write regenerates it from the page jobs in a
fixed layout, validates the result by loading the whole configuration from
a temp file, copies the previous file to a backup and only then replaces it.
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from control_center.config import (
    MAX_PAUSE_SECONDS, UI_JOBS_FILE, Config, ConfigError, Job, Schedule,
    format_schedule, load_config,
)
from control_center.state import _write_atomic

KEEP_BACKUPS = 20
MAX_SCRIPTS = 20  # scripts in one page job
MONTHLY_KINDS = frozenset({"day", "business_day"})
# Placeholder expansion at load time would change these (% { }); a quote
# would end the quoted script path in the command.
SCRIPT_BAD_CHARS = '%{}"'
# ... and cmd.exe would act on & | < > ^.
ARGS_BAD_CHARS = "{}%&|<>^"
CMD_RE = re.compile(r'python "(?P<script>[^"]*)"(?: (?P<args>.*))?',
                    re.DOTALL)
BACKUP_RE = re.compile(r"jobs\.ui-(\d{8}-\d{6})(?:-(\d+))?\.toml")
HEADER = ("# jobs.ui.toml - written by the Control Center page; hand-added "
          "comments are not kept.\n")


class UiFileConflict(ConfigError):
    """The request cannot be applied to jobs.ui.toml as it stands (broken
    file, job owned by jobs.toml, hand-edited job); the caller maps it to
    409."""


@dataclass(frozen=True)
class Script:
    path: str  # real absolute path, {projects} expanded
    args: str = ""


@dataclass(frozen=True)
class PageJob:
    id: str
    name: str
    script: str  # the first (or only) script; real absolute path
    args: str
    schedule: Schedule
    more: tuple[Script, ...] = ()  # further scripts, run in this order
    pause_seconds: int = 0  # wait before each script after the first

    @property
    def scripts(self) -> tuple[Script, ...]:
        return (Script(self.script, self.args),) + self.more


def page_job(job: Job) -> PageJob:
    """Split the steps of a page job back into scripts and arguments."""
    scripts = []
    for step in job.steps:
        m = CMD_RE.fullmatch(step.cmd)
        if m is None:
            raise UiFileConflict(
                f"job '{job.id}': not a page job (every step must be "
                "'python \"<script>\" [arguments]')")
        scripts.append(Script(m.group("script"), m.group("args") or ""))
    first = scripts[0]
    return PageJob(job.id, job.name, first.path, first.args, job.schedule,
                   tuple(scripts[1:]), job.pause_seconds)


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


def validate(script: str, name: str, args: str) -> None:
    """Raise ConfigError unless the page may save this one-script job."""
    validate_name(name)
    validate_script(script, args)


def validate_name(name: str) -> None:
    if not name.strip():
        raise ConfigError("name must not be empty")
    _no_control_chars("name", name)
    if "\n" in name or "\r" in name:
        raise ConfigError("name must be a single line")


def _no_control_chars(label: str, text: str) -> None:
    if any((ord(c) < 0x20 and c not in "\t\r\n") or ord(c) == 0x7F
           for c in text):
        raise ConfigError(f"{label} must not contain control characters")


def validate_script(script: str, args: str) -> None:
    """Raise ConfigError unless the page may save this script with these
    arguments."""
    if not Path(script).is_absolute():
        raise ConfigError(f"script must be an absolute path: {script}")
    if not script.lower().endswith(".py"):
        raise ConfigError(f"script must be a .py file: {script}")
    bad = sorted({c for c in script if c in SCRIPT_BAD_CHARS})
    if bad:
        raise ConfigError(
            f"script path must not contain {' '.join(bad)}: {script}")
    if not Path(script).is_file():
        raise ConfigError(f"script not found: {script}")
    _no_control_chars("arguments", args)
    if "\n" in args or "\r" in args:
        raise ConfigError("arguments must be a single line")
    bad = sorted({c for c in args if c in ARGS_BAD_CHARS})
    if bad:
        raise ConfigError(
            f"arguments must not contain {' '.join(bad)} (the placeholder "
            "expansion or cmd.exe would change them)")


# ---------------------------------------------------------------- render

def _toml_str(s: str) -> str:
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


def render(jobs: list[PageJob], projects: str) -> str:
    """The whole jobs.ui.toml for these jobs."""
    blocks = [HEADER]
    for j in jobs:
        scripts = j.scripts
        several = len(scripts) > 1
        cwd = _with_placeholder(os.path.dirname(j.script), projects)
        period = "month" if j.schedule.kind in MONTHLY_KINDS else "day"
        steps, used = [], set()
        for s in scripts:
            script = _with_placeholder(s.path, projects)
            cmd = f'python "{script}"' + (f" {s.args}" if s.args else "")
            # Step names are the keys of the per-step durations: keep them
            # apart when two scripts share a file name.
            base = "Run " + os.path.basename(s.path)
            step_name, n = base, 1
            while step_name in used:
                n += 1
                step_name = f"{base} ({n})"
            used.add(step_name)
            # Each script runs in its own folder, as a one-script job does.
            own = (f", cwd = "
                   f"{_toml_str(_with_placeholder(os.path.dirname(s.path), projects))}"
                   if several else "")
            steps.append(f"  {{ name = {_toml_str(step_name)}, "
                         f"cmd = {_toml_str(cmd)}{own} }},\n")
        pause = (f"pause_seconds = {j.pause_seconds}\n"
                 if several and j.pause_seconds else "")
        blocks.append(
            "\n[[job]]\n"
            f"id       = {_toml_str(j.id)}\n"
            f"name     = {_toml_str(j.name)}\n"
            f"cwd      = {_toml_str(cwd)}\n"
            f"period   = '{period}'\n"
            f"schedule = {format_schedule(j.schedule)}\n"
            + pause +
            "steps = [\n" + "".join(steps) + "]\n")
    return "".join(blocks)


# ---------------------------------------------------------------- writes

def _page_jobs(cfg: Config) -> list[PageJob]:
    if cfg.ui_error:
        raise UiFileConflict(f"fix jobs.ui.toml first: {cfg.ui_error}")
    return [page_job(j) for j in cfg.jobs if j.source == UI_JOBS_FILE]


def _index(cfg: Config, jobs: list[PageJob], job_id: str) -> int:
    for i, j in enumerate(jobs):
        if j.id == job_id:
            return i
    if any(j.id == job_id for j in cfg.jobs):
        raise UiFileConflict(f"job '{job_id}' is defined in jobs.toml")
    raise KeyError(job_id)


def _backup(ui_path: Path, backup_dir: Path) -> None:
    """Copy the current file to backup_dir; keep the newest KEEP_BACKUPS."""
    if not ui_path.exists():
        return
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # A copy in the same second gets the next suffix after the highest one
    # present, so it always sorts as the newest (even after pruning).
    n = 1 + max((key[1] for key, _ in _backups(backup_dir)
                 if key[0] == stamp), default=0)
    suffix = "" if n == 1 else f"-{n}"
    shutil.copyfile(ui_path, backup_dir / f"jobs.ui-{stamp}{suffix}.toml")
    for _, p in _backups(backup_dir)[:-KEEP_BACKUPS]:
        p.unlink()


def _backups(backup_dir: Path) -> list[tuple[tuple[str, int], Path]]:
    """Backup files, oldest first, keyed by (stamp, suffix number)."""
    found = []
    for p in backup_dir.iterdir():
        m = BACKUP_RE.fullmatch(p.name)
        if m:
            found.append(((m.group(1), int(m.group(2) or 1)), p))
    return sorted(found)


def _save(cfg: Config, jobs: list[PageJob], backup_dir: Path) -> None:
    ui_path = cfg.path.with_name(UI_JOBS_FILE)

    def verify(tmp: Path) -> None:
        loaded = load_config(cfg.path, ui_path=tmp)
        if loaded.ui_error:
            raise ConfigError(f"not saved - {loaded.ui_error}")
        _backup(ui_path, Path(backup_dir))

    _write_atomic(ui_path, render(jobs, cfg.settings.projects), verify=verify)


def _checked(job: PageJob) -> PageJob:
    """`job` when the page may save it; raises ConfigError otherwise."""
    validate_name(job.name)
    if len(job.scripts) > MAX_SCRIPTS:
        raise ConfigError(f"a job may run at most {MAX_SCRIPTS} scripts")
    for s in job.scripts:
        validate_script(s.path, s.args)
    pause = job.pause_seconds
    if (isinstance(pause, bool) or not isinstance(pause, int)
            or not 0 <= pause <= MAX_PAUSE_SECONDS):
        raise ConfigError("the wait between scripts must be a whole number "
                          f"of seconds, 0..{MAX_PAUSE_SECONDS}")
    return job


def add_job(cfg: Config, script: str, name: str, args: str,
            schedule: Schedule, backup_dir: Path, *,
            more: tuple[Script, ...] = (), pause_seconds: int = 0) -> str:
    """Add a page job; returns its new id. `more` are further scripts that
    run after `script`, each only when the one before succeeded."""
    jobs = _page_jobs(cfg)
    job_id = make_id(Path(script).stem, {j.id for j in cfg.jobs})
    job = _checked(PageJob(job_id, name, script, args, schedule,
                           tuple(more), pause_seconds))
    _save(cfg, jobs + [job], backup_dir)
    return job_id


def update_job(cfg: Config, job_id: str, script: str, name: str, args: str,
               schedule: Schedule, backup_dir: Path, *,
               more: tuple[Script, ...] = (), pause_seconds: int = 0) -> None:
    """Replace everything of a page job but its id."""
    jobs = _page_jobs(cfg)
    i = _index(cfg, jobs, job_id)
    jobs[i] = _checked(PageJob(job_id, name, script, args, schedule,
                               tuple(more), pause_seconds))
    _save(cfg, jobs, backup_dir)


def update_schedule(cfg: Config, job_id: str, schedule: Schedule,
                    backup_dir: Path) -> None:
    """Change only the schedule (and with it the period) of a page job."""
    jobs = _page_jobs(cfg)
    i = _index(cfg, jobs, job_id)
    jobs[i] = replace(jobs[i], schedule=schedule)
    _save(cfg, jobs, backup_dir)


def delete_job(cfg: Config, job_id: str, backup_dir: Path) -> None:
    """Remove a page job from jobs.ui.toml."""
    jobs = _page_jobs(cfg)
    del jobs[_index(cfg, jobs, job_id)]
    _save(cfg, jobs, backup_dir)
