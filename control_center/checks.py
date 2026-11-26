"""Precondition and postcondition checks (pure functions, no state)."""
from __future__ import annotations

import glob
import os
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Sequence

# The check names per phase live in config (which validates them at load
# time; config cannot import this module) and are re-exported from here.
from control_center.config import POST_CHECKS, PRE_CHECKS, Check  # noqa: F401

HTTP_TIMEOUT = 20.0
_SEPS = {"/", "\\", os.sep} | ({os.altsep} if os.altsep else set())
LOCK_FILE_PREFIX = "~$"  # Excel's owner file next to an open workbook


@dataclass
class CheckResult:
    check: str
    target: str
    kind: str
    ok: bool
    detail: str
    fingerprints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def fingerprint(p: Path) -> str:
    st = p.stat()
    return f"{p.name}|{st.st_size}|{int(st.st_mtime)}"


def _fingerprints(paths: Iterable[Path]) -> list[str]:
    """Fingerprints of the files that still exist (one may vanish between
    the glob and the stat)."""
    out = []
    for p in paths:
        try:
            out.append(fingerprint(p))
        except FileNotFoundError:
            continue
    return out


def _size_and_mtime(fp: str) -> str:
    _name, size, mtime = fp.rsplit("|", 2)
    return f"{size}|{mtime}"


def renamed_inputs(checks: Sequence[Check], cwd: Path,
                   before: Iterable[str]) -> set[str]:
    """Fingerprints of files that now match a new_file glob and share size
    and mtime with one of the `before` fingerprints: the inputs a run
    renamed in place, so they do not count as new next time."""
    sigs = {_size_and_mtime(fp) for fp in before}
    if not sigs:
        return set()
    found = set()
    for c in checks:
        if c.check != "new_file":
            continue
        for fp in _fingerprints(expand_glob(c.target, cwd)):
            if _size_and_mtime(fp) in sigs:
                found.add(fp)
    return found


def expand_glob(target: str, cwd: Path) -> list[Path]:
    """Expand a glob; relative targets resolve against cwd. Excel lock files
    (names starting with ~$) never match.

    Only the leading part without wildcards is escaped, so names such as
    "Projects (old)" or "data [x]" match literally while "*.csv" still expands.
    """
    full = target if os.path.isabs(target) else str(Path(cwd) / target)
    # Directories are literal unless they hold * or ?; brackets count as a
    # wildcard only in the last segment (a char class like file[0-9].csv).
    cuts = [i + 1 for i, c in enumerate(full) if c in _SEPS]
    first = next((i for i, c in enumerate(full) if c in "*?"), None)
    if first is None:
        last = max(cuts, default=0)
        first = last if "[" in full[last:] else len(full)
    cut = max((c for c in cuts if c <= first), default=0)
    pattern = glob.escape(full[:cut]) + full[cut:]
    return sorted(Path(m) for m in glob.glob(pattern, recursive=False)
                  if not os.path.basename(m).startswith(LOCK_FILE_PREFIX))


def _resolve(target: str, cwd: Path) -> Path:
    p = Path(target)
    return p if p.is_absolute() else Path(cwd) / p


def _eval_pre_one(c: Check, cwd: Path, seen: set[str],
                  is_cloud_only: Callable[[Path], bool],
                  http_get: Callable[[str, float], int | None]) -> CheckResult:
    def res(ok: bool, detail: str, fps: list[str] | None = None) -> CheckResult:
        return CheckResult(c.check, c.target, c.kind, ok, detail, fps or [])

    if c.check == "new_file":
        new = _fingerprints(expand_glob(c.target, cwd))
        new = [f for f in new if f not in seen]
        if new:
            return res(True, f"{len(new)} new file(s)", new)
        return res(False, f"no new file for {c.target}")
    if c.check == "files_local":
        matches = expand_glob(c.target, cwd)
        if not matches:
            return res(False, f"no file matches {c.target}")
        cloud = [p for p in matches if is_cloud_only(p)]
        if cloud:
            return res(False, f"{len(cloud)} file(s) only in the cloud: {cloud[0].name}")
        return res(True, f"{len(matches)} file(s) local")
    if c.check == "exists":
        path = _resolve(c.target, cwd)
        if path.exists():
            return res(True, "exists")
        return res(False, f"missing: {c.target}")
    if c.check == "http_reachable":
        code = http_get(c.target, HTTP_TIMEOUT)
        if code is None:
            return res(False, f"no answer from {c.target}")
        return res(True, f"HTTP {code}")
    raise ValueError(f"not a precondition: {c.check}")


def evaluate_pre(checks: Sequence[Check], cwd: Path, seen: set[str], *,
                 is_cloud_only: Callable[[Path], bool],
                 http_get: Callable[[str, float], int | None]) -> list[CheckResult]:
    """Evaluate every precondition; never short-circuits."""
    return [_eval_pre_one(c, cwd, seen, is_cloud_only, http_get) for c in checks]


def evaluate_post(checks: Sequence[Check], cwd: Path,
                  run_started: datetime) -> list[CheckResult]:
    results = []
    started = run_started.timestamp()
    for c in checks:
        if c.check != "modified":
            raise ValueError(f"not a postcondition: {c.check}")
        fresh = [p for p in expand_glob(c.target, cwd)
                 if _mtime(p) >= started]
        if fresh:
            results.append(CheckResult(c.check, c.target, c.kind, True,
                                       f"{len(fresh)} file(s) written"))
        else:
            results.append(CheckResult(c.check, c.target, c.kind, False,
                                       f"not written by this run: {c.target}"))
    return results


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except FileNotFoundError:
        return float("-inf")  # vanished: certainly not written by this run


def default_http_get(url: str, timeout: float) -> int | None:
    """Status code via the system proxy; None when nothing answers."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def unmet(results: Sequence[CheckResult], kind: str) -> list[CheckResult]:
    return [r for r in results if not r.ok and r.kind == kind]
