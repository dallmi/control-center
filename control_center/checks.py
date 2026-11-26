"""Precondition and postcondition checks (pure functions, no state)."""
from __future__ import annotations

import glob
import hashlib
import os
import re
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol, Sequence

# The check names per phase live in config (which validates them at load
# time; config cannot import this module) and are re-exported from here.
from control_center.config import POST_CHECKS, PRE_CHECKS, Check  # noqa: F401

HTTP_TIMEOUT = 20.0
_SEPS = {"/", "\\", os.sep} | ({os.altsep} if os.altsep else set())
LOCK_FILE_PREFIX = "~$"  # Excel's owner file next to an open workbook
HASH_CHUNK = 1 << 20


@dataclass
class CheckResult:
    check: str
    target: str
    kind: str
    ok: bool
    detail: str
    # new_file: content hashes of the new inputs (the name predates hashes)
    fingerprints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def fingerprint(p: Path) -> str:
    """Legacy identity of an input (name, size, mtime in seconds). seen
    files written before content hashes hold these; they still count."""
    st = p.stat()
    return f"{p.name}|{st.st_size}|{int(st.st_mtime)}"


def content_hash(p: Path) -> str:
    """SHA-256 of the file's content (hex): the identity of an input."""
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(HASH_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


class _Cache(Protocol):
    def get(self, key: str) -> str | None: ...
    def put(self, key: str, digest: str) -> None: ...


def cached_hasher(cache: _Cache,
                  hash_file: Callable[[Path], str] = content_hash,
                  ) -> Callable[[Path], str]:
    """A hasher that reads a file only when its path, size and mtime are
    not in `cache` yet. A file that changes while it is read is hashed but
    not cached (the next call reads it again)."""
    def hasher(p: Path) -> str:
        st = p.stat()
        key = f"{p}|{st.st_size}|{st.st_mtime_ns}"
        digest = cache.get(key)
        if digest is None:
            digest = hash_file(p)
            after = p.stat()
            if (after.st_size, after.st_mtime_ns) == (st.st_size, st.st_mtime_ns):
                cache.put(key, digest)
        return digest
    return hasher


def legacy_seen_hashes(checks: Sequence[Check], cwd: Path, seen: set[str],
                       hasher: Callable[[Path], str]) -> set[str]:
    """Hashes of new_file matches that are seen only by their legacy
    fingerprint, so they are recognised by content from now on (an
    identical copy with a new mtime then counts as seen, too)."""
    found = set()
    for c in checks:
        if c.check != "new_file":
            continue
        for p in expand_glob(c.target, cwd):
            try:
                if fingerprint(p) in seen:
                    found.add(hasher(p))
            except OSError:
                continue  # vanished or unreadable: stays legacy-seen
    return found - seen


def input_periods(checks: Sequence[Check], new_hashes: Sequence[set[str]],
                  cwd: Path, hasher: Callable[[Path], str]) -> list[str]:
    """Sorted "YYYY-MM" months read by each new_file check's name_period
    from the files that match it now and hold one of that check's new
    inputs (`new_hashes` lines up with `checks`). Run after the steps, so
    an input a step renamed is found under its new name."""
    months = set()
    for c, hashes in zip(checks, new_hashes):
        if c.check != "new_file" or not c.name_period or not hashes:
            continue
        rx = re.compile(c.name_period)
        for p in expand_glob(c.target, cwd):
            m = rx.search(p.name)
            if m is None:
                continue
            try:
                year, month = int(m.group("y")), int(m.group("m"))
            except (TypeError, ValueError):
                continue  # an optional group that did not take part
            if not (1 <= month <= 12 and 1000 <= year <= 9999):
                continue
            try:
                if hasher(p) not in hashes:
                    continue
            except OSError:
                continue
            months.add(f"{year:04d}-{month:02d}")
    return sorted(months)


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


def _new_inputs(target: str, cwd: Path, seen: set[str],
                hasher: Callable[[Path], str]) -> tuple[list[str], list[str]]:
    """(hashes of unseen contents, names of files that could not be read).
    A file is seen when its hash or its legacy fingerprint is in `seen`;
    the cheap fingerprint is tried first, so old inputs are not read. A
    file vanishing between the glob and the read is skipped."""
    new: list[str] = []
    unreadable: list[str] = []
    for p in expand_glob(target, cwd):
        try:
            if fingerprint(p) in seen:
                continue
            digest = hasher(p)
        except FileNotFoundError:
            continue
        except OSError:
            unreadable.append(p.name)
            continue
        if digest not in seen and digest not in new:
            new.append(digest)
    return new, unreadable


def _eval_pre_one(c: Check, cwd: Path, seen: set[str],
                  is_cloud_only: Callable[[Path], bool],
                  http_get: Callable[[str, float], int | None],
                  hasher: Callable[[Path], str]) -> CheckResult:
    def res(ok: bool, detail: str, fps: list[str] | None = None) -> CheckResult:
        return CheckResult(c.check, c.target, c.kind, ok, detail, fps or [])

    if c.check == "new_file":
        new, unreadable = _new_inputs(c.target, cwd, seen, hasher)
        note = (f"; cannot read {len(unreadable)} file(s): "
                f"{', '.join(unreadable)}" if unreadable else "")
        if new:
            return res(True, f"{len(new)} new file(s){note}", new)
        return res(False, f"no new file for {c.target}{note}")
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
                 http_get: Callable[[str, float], int | None],
                 hasher: Callable[[Path], str] = content_hash,
                 ) -> list[CheckResult]:
    """Evaluate every precondition; never short-circuits. `hasher` gives a
    file's content hash (pass a cached_hasher to avoid re-reading)."""
    return [_eval_pre_one(c, cwd, seen, is_cloud_only, http_get, hasher)
            for c in checks]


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
