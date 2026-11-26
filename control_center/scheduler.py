"""Project jobs.toml onto Windows Task Scheduler tasks named CC-*."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from control_center.config import Config
from control_center.platform import Platform, TaskSpec, TaskTrigger

TASK_PREFIX = "CC-"
REMIND_TASK = "CC-remind"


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
        kind = "weekdays" if (sched.kind == "days"
                              and sched.days == "business") else "daily"
        specs.append(TaskSpec(
            name=TASK_PREFIX + job.id,
            execute=execute,
            arguments=f"-m control_center run {job.id} --trigger scheduled",
            workdir=workdir,
            triggers=tuple(TaskTrigger(kind, t) for t in sched.times)))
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
    """Register every desired task; delete CC-* tasks that are not desired."""
    desired = desired_tasks(cfg, python_exe, app_dir)
    wanted = {s.name.lower() for s in desired}
    registered = []
    for spec in desired:
        platform.register_task(spec)
        registered.append(spec.name)
    removed = []
    for name in platform.list_tasks(TASK_PREFIX):
        if (name.lower().startswith(TASK_PREFIX.lower())
                and name.lower() not in wanted):
            platform.delete_task(name)
            removed.append(name)
    return SyncResult(registered, removed)
