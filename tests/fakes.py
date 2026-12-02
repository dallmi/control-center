"""Shared test helpers."""
import os
import signal
from pathlib import Path

from control_center.platform import TaskSpec


def write_config(tmp_path: Path, jobs_toml: str, settings_extra: str = "") -> Path:
    """Write a minimal valid jobs.toml with the given job blocks."""
    text = (
        "[settings]\n"
        f"projects = '{tmp_path}'\n"
        "conda_root = 'D:\\Tools\\Anaconda'\n"
        "conda_env = 'Analytics'\n"
        f"{settings_extra}\n"
        "\n"
        f"{jobs_toml}\n"
    )
    path = tmp_path / "jobs.toml"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


class FakePlatform:
    """In-memory Platform; every call is recorded for assertions."""

    def __init__(self, cloud_only: set[Path] | None = None,
                 name: str = "TEST-PC", http_code: int | None = 200):
        self.notifications: list[tuple[str, str]] = []
        self.killed: list[int] = []
        self.cloud_only = set(cloud_only or ())
        self.tasks: dict[str, TaskSpec] = {}
        self.deleted: list[str] = []
        self.shortcuts: list[tuple[str, str, str, str]] = []
        self.spawned: list[tuple[list[str], Path]] = []
        self._name = name
        self.http_code = http_code  # what http_status answers; None = no answer
        self.http_calls: list[tuple[str, float]] = []
        self.picked: str | None = None  # what pick_file answers
        self.picked_many: list[str] = []  # what pick_files answers
        self.pick_dirs: list[str] = []
        self.pick_kinds: list[str] = []  # the kind of each file dialog
        self.picked_dir: str | None = None  # what pick_folder answers
        self.awake_calls: list[bool] = []  # every keep_awake(on) in order

    def notify(self, title: str, body: str) -> None:
        self.notifications.append((title, body))

    def list_tasks(self, prefix: str) -> list[str]:
        return sorted(n for n in self.tasks
                      if n.lower().startswith(prefix.lower()))

    def register_task(self, spec: TaskSpec) -> None:
        self.tasks[spec.name] = spec

    def delete_task(self, name: str) -> None:
        self.deleted.append(name)
        self.tasks.pop(name, None)

    def kill_tree(self, pid: int) -> None:
        """Kill the whole process group the runner started for a step."""
        self.killed.append(pid)
        os.killpg(pid, signal.SIGKILL)

    def pid_alive(self, pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def is_cloud_only(self, path: Path) -> bool:
        return Path(path) in self.cloud_only

    def create_startup_shortcut(self, name: str, target: str, arguments: str,
                                workdir: str) -> None:
        self.shortcuts.append((name, target, arguments, workdir))

    def computer_name(self) -> str:
        return self._name

    def http_status(self, url: str, timeout: float) -> int | None:
        self.http_calls.append((url, timeout))
        return self.http_code

    @property
    def awake(self) -> bool:
        return bool(self.awake_calls) and self.awake_calls[-1]

    def keep_awake(self, on: bool) -> None:
        self.awake_calls.append(on)

    def spawn_detached(self, argv: list[str], cwd: Path) -> int:
        self.spawned.append((list(argv), Path(cwd)))
        return 40000 + len(self.spawned)

    def pick_file(self, initial_dir: str, kind: str = "py") -> str | None:
        self.pick_dirs.append(initial_dir)
        self.pick_kinds.append(kind)
        return self.picked

    def pick_files(self, initial_dir: str, kind: str = "py") -> list[str]:
        self.pick_dirs.append(initial_dir)
        self.pick_kinds.append(kind)
        return list(self.picked_many)

    def pick_folder(self, initial_dir: str) -> str | None:
        self.pick_dirs.append(initial_dir)
        return self.picked_dir
