"""Test install: a second copy of the app next to the live one.

A file TEST_INSTALL in the app folder switches it on. The test install must
never register, list or delete Task Scheduler tasks (the live install owns the
CC- tasks and would lose them) and never create the startup shortcut.
"""
from __future__ import annotations

from pathlib import Path

TEST_MARKER = "TEST_INSTALL"


def is_test_install(app_dir: Path) -> bool:
    return (Path(app_dir) / TEST_MARKER).is_file()


class NoTaskPlatform:
    """Wraps a Platform; task and shortcut calls do nothing, the rest
    delegates."""

    def __init__(self, inner):
        self._inner = inner

    def register_task(self, spec) -> None:
        return None

    def delete_task(self, name: str) -> None:
        return None

    def list_tasks(self, prefix: str) -> list[str]:
        return []

    def create_startup_shortcut(self, *args, **kwargs) -> None:
        return None

    def __getattr__(self, name):
        return getattr(self._inner, name)
