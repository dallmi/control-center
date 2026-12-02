"""Project jobs.toml onto Windows Task Scheduler tasks named CC-*."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from control_center.config import Config
from control_center.platform import Platform, TaskSpec, TaskTrigger

TASK_PREFIX = "CC-"
REMIND_TASK = "CC-remind"
FULL_DAY_NAMES = {
    "mon": "Monday", "tue": "Tuesday", "wed": "Wednesday",
    "thu": "Thursday", "fri": "Friday", "sat": "Saturday", "sun": "Sunday",
}


def task_python(python_exe: Path) -> Path:
    """pythonw.exe beside the interpreter if present (no console window)."""
    candidate = Path(python_exe).with_name("pythonw.exe")
    return candidate if candidate.exists() else Path(python_exe)


def desired_tasks(cfg: Config, python_exe: Path,
                  app_dir: Path) -> list[TaskSpec]:
    execute = str(task_python(python_exe))
    workdir = str(app_dir)
    specs: list[TaskSpec] = []
    for job in cfg.jobs:
        sched = job.schedule
        if sched.kind == "manual":
            continue
        if sched.kind == "weekdays":
            days = tuple(FULL_DAY_NAMES[w] for w in sched.weekdays)
            triggers = tuple(TaskTrigger("weekly", t, days)
                             for t in sched.times)
        else:
            kind = "weekdays" if (sched.kind == "days"
                                  and sched.days == "business") else "daily"
            triggers = tuple(TaskTrigger(kind, t) for t in sched.times)
        specs.append(TaskSpec(
            name=TASK_PREFIX + job.id,
            execute=execute,
            arguments=f"-m control_center run {job.id} --trigger scheduled",
            workdir=workdir,
            triggers=triggers))
    specs.append(TaskSpec(
        name=REMIND_TASK, execute=execute,
        arguments="-m control_center remind", workdir=workdir,
        triggers=(TaskTrigger("daily", cfg.settings.remind_at),)))
    return specs


@dataclass
class SyncResult:
    registered: list[str]
    removed: list[str]


def sync_schedules(cfg: Config, platform: Platform, python_exe: Path,
                   app_dir: Path) -> SyncResult:
    """Register every desired task; delete CC-* tasks that are not desired.

    Every task is tried; failures are collected and raised together as one
    RuntimeError at the end."""
    desired = desired_tasks(cfg, python_exe, app_dir)
    wanted = {s.name.lower() for s in desired}
    registered = []
    errors: list[str] = []
    for spec in desired:  # one failing task must not stop the others
        try:
            platform.register_task(spec)
            registered.append(spec.name)
        except RuntimeError as err:
            errors.append(str(err))
    removed = []
    # A broken jobs.ui.toml hides its jobs; their tasks must survive.
    for name in ([] if cfg.ui_error else platform.list_tasks(TASK_PREFIX)):
        if (name.lower().startswith(TASK_PREFIX.lower())
                and name.lower() not in wanted):
            try:
                platform.delete_task(name)
                removed.append(name)
            except RuntimeError as err:
                errors.append(str(err))
    if errors:
        raise RuntimeError("; ".join(dict.fromkeys(errors)))
    return SyncResult(registered, removed)


def sync_job(cfg: Config, platform: Platform, python_exe: Path,
             app_dir: Path, job_id: str) -> None:
    """Bring the task of one job in line and leave every other task alone:
    register it, or delete it when the job is gone or has no schedule.

    This is what a save in the page needs. It is one call to Task
    Scheduler where sync_schedules makes one per job, so the page gets its
    answer without waiting for tasks that did not change. Raises
    RuntimeError when Task Scheduler refuses."""
    name = TASK_PREFIX + job_id
    for spec in desired_tasks(cfg, python_exe, app_dir):
        if spec.name == name:
            platform.register_task(spec)
            return
    if cfg.ui_error:  # a broken jobs.ui.toml hides its jobs; their tasks must survive
        return
    for existing in platform.list_tasks(TASK_PREFIX):
        if existing.lower() == name.lower():
            platform.delete_task(existing)


def sync_remind(cfg: Config, platform: Platform, python_exe: Path,
                app_dir: Path) -> None:
    """Register the reminder task (CC-remind) only, e.g. after remind_at
    changed. Raises RuntimeError when Task Scheduler refuses."""
    for spec in desired_tasks(cfg, python_exe, app_dir):
        if spec.name == REMIND_TASK:
            platform.register_task(spec)
            return
