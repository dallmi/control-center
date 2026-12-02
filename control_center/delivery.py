"""Watched folders, and a record of what a run wrote into them.

A run's outputs are found by looking, after the run, at which files in the
watched folders changed since it started. The walk is bounded (depth, time,
number of entries) and never lists the app's own state folder.
"""
from __future__ import annotations

import os
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from control_center.config import Job
from control_center.script_scan import ScanResult

_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)")
_SEP = re.compile(r"[\\/]")


def _key(path: Path) -> str:
    return str(path).replace("\\", "/").lower()


def _check_folder(target: str) -> Path | None:
    """The folder a post-check target lives in: the part before the first
    wildcard; when that part does not end in a separator, its parent."""
    cut = [i for i in (target.find("*"), target.find("?")) if i >= 0]
    head = target[:min(cut)] if cut else target
    if not head:
        return None
    if not _SEP.match(head[-1]):
        parts = re.split(r"[\\/]", head)
        head = head[:len(head) - len(parts[-1])]
    head = head.rstrip("\\/") or head[:1]
    return Path(head) if head else None


def watched_folders(job: Job, scan: ScanResult) -> list[tuple[Path, str]]:
    """Folders to look in after a run, with why each is watched; the first
    origin of a folder wins (compared case-insensitively)."""
    found: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def add(path: Path | None, origin: str) -> None:
        if path is None or not str(path):
            return
        k = _key(path)
        if k not in seen:
            seen.add(k)
            found.append((path, origin))

    add(job.cwd, "job folder")
    for step in job.steps:
        if step.cwd is not None:
            add(step.cwd, "step folder")
    for check in job.post:
        folder = _check_folder(check.target)
        if folder is not None and not folder.is_absolute():
            folder = Path(job.cwd) / folder  # as checks.py resolves targets
        add(folder, "post-check")
    for s in scan.settings:
        if s.folder_like and s.default and _ABS.match(s.default):
            add(Path(s.default), "setting default")
    for p in scan.paths:
        add(Path(p.folder), f"written in {p.file}")
    for rule in job.outputs:
        add(rule.deliver_to, "delivery target")
        add(rule.setting_folder, "delivery target")
    for folder in job.watch:
        add(folder, "added")
    return found


@dataclass
class Written:
    entries: list[dict]  # {"path": str, "size": int, "mtime": str}
    incomplete: str | None = None  # "time" | "cap" | "unreachable: <folder>, ..."


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _at_or_below(path: Path, root: Path) -> bool:
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def record_written(folders: list[Path], since: datetime, skip: Path, *,
                   depth: int = 4, budget: float = 30.0, cap: int = 1000,
                   monotonic: Callable[[], float] = time.monotonic) -> Written:
    """Files in `folders` (and up to `depth` levels below) whose mtime is at
    or after `since`, compared in whole seconds. `skip` and everything below
    it is never listed. Stops early on `budget` seconds or `cap` entries;
    folders that cannot be read are named in `incomplete`."""
    start = monotonic()
    floor = since.replace(microsecond=0).timestamp()
    entries: dict[str, dict] = {}
    unreachable: list[str] = []
    stop: str | None = None

    queue = deque((f, 0) for f in folders if not _at_or_below(f, skip))
    while queue and stop is None:
        folder, level = queue.popleft()
        if monotonic() - start > budget:
            stop = "time"
            break
        try:
            with os.scandir(folder) as it:
                children = list(it)
        except OSError:
            unreachable.append(str(folder))
            continue
        for child in children:
            if monotonic() - start > budget:
                stop = "time"
                break
            try:
                if child.is_dir(follow_symlinks=False):
                    sub = Path(child.path)
                    if level < depth and not _at_or_below(sub, skip):
                        queue.append((sub, level + 1))
                    continue
                if not child.is_file(follow_symlinks=False):
                    continue
                st = child.stat(follow_symlinks=False)
            except OSError:
                continue
            if st.st_mtime < floor:
                continue
            k = _norm(Path(child.path))
            if k in entries:
                continue
            if len(entries) >= cap:
                stop = "cap"
                break
            entries[k] = {
                "path": child.path, "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(
                    timespec="seconds")}
    out = sorted(entries.values(), key=lambda e: e["path"])
    if stop is None and unreachable:
        stop = "unreachable: " + ", ".join(unreachable)
    return Written(out, stop)
