"""Operating-system services the Control Center needs, behind one interface."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class TaskTrigger:
    kind: str  # "daily", "weekdays" or "logon"
    time: str


@dataclass(frozen=True)
class TaskSpec:
    name: str
    execute: str
    arguments: str
    workdir: str
    triggers: tuple[TaskTrigger, ...]


class Platform(Protocol):
    def notify(self, title: str, body: str) -> None: ...

    def list_tasks(self, prefix: str) -> list[str]: ...

    def register_task(self, spec: TaskSpec) -> None: ...

    def delete_task(self, name: str) -> None: ...

    def kill_tree(self, pid: int) -> None: ...

    def pid_alive(self, pid: int) -> bool: ...

    def is_cloud_only(self, path: Path) -> bool: ...

    def create_startup_shortcut(self, name: str, target: str, arguments: str,
                                workdir: str) -> None: ...

    def computer_name(self) -> str: ...

    def spawn_detached(self, argv: list[str], cwd: Path) -> int: ...
