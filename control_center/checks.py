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
_HEX64 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class InputFile:
    """A new input as found by a new_file check."""
    name: str
    size: int
    mtime_ns: int
    id: str  # content hash, or the legacy fingerprint when not read


@dataclass(frozen=True)
class MonthFiles:
    """Where the new inputs of name_period checks are after the steps."""
    periods: list[str]  # sorted "YYYY-MM" of the month files they now are
    missing: list[str]  # original names of inputs not under a month name
    ids: set[str]       # identities of those month files, for seen


@dataclass
class CheckResult:
    check: str
    target: str
    kind: str
    ok: bool
    detail: str
    # new_file: identities of the new inputs, a content hash or (for a
    # file that is cloud-only or could not be read) the legacy fingerprint
    fingerprints: list[str] = field(default_factory=list)
    inputs: list[InputFile] = field(default_factory=list, repr=False)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("inputs")
        return d


def fingerprint(p: Path) -> str:
    """Legacy identity of an input (name, size, mtime in seconds). seen
    files written before content hashes hold these; they still count."""
    return _legacy(p.name, p.stat())


def _legacy(name: str, st: os.stat_result) -> str:
    return f"{name}|{st.st_size}|{int(st.st_mtime)}"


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
                  hash_file: Callable[[Path], str] | None = None,
                  ) -> Callable[[Path], str]:
    """A hasher that reads a file only when its path, size and mtime are
    not in `cache` yet. A file that changes while it is read is hashed but
    not cached (the next call reads it again). Its `peek(p)` gives the
    cached hash, or None, without ever opening the file."""
    def key_of(p: Path, st: os.stat_result) -> str:
        return f"{p}|{st.st_size}|{st.st_mtime_ns}"

    def peek(p: Path) -> str | None:
        return cache.get(key_of(p, p.stat()))

    def hasher(p: Path) -> str:
        st = p.stat()
        key = key_of(p, st)
        digest = cache.get(key)
        if digest is None:
            digest = (hash_file or content_hash)(p)
            after = p.stat()
            if (after.st_size, after.st_mtime_ns) == (st.st_size, st.st_mtime_ns):
                cache.put(key, digest)
        return digest
    hasher.peek = peek  # type: ignore[attr-defined]
    return hasher


def legacy_seen_hashes(checks: Sequence[Check], cwd: Path, seen: set[str],
                       hasher: Callable[[Path], str],
                       is_cloud_only: Callable[[Path], bool]) -> set[str]:
    """Hashes of new_file matches that are seen only by their legacy
    fingerprint, so they are recognised by content from now on (an
    identical copy with a new mtime then counts as seen, too). Cloud-only
    files are never opened: they stay legacy-seen."""
    found = set()
    for c in checks:
        if c.check != "new_file":
            continue
        for p in expand_glob(c.target, cwd):
            try:
                if fingerprint(p) in seen and not is_cloud_only(p):
                    found.add(hasher(p))
            except OSError:
                continue  # vanished or unreadable: stays legacy-seen
    return found - seen


def _month_of(rx: re.Pattern, name: str) -> str | None:
    m = rx.search(name)
    if m is None:
        return None
    try:
        year, month = int(m.group("y")), int(m.group("m"))
    except (TypeError, ValueError):
        return None  # an optional group that did not take part
    if not (1 <= month <= 12 and 1000 <= year <= 9999):
        return None
    return f"{year:04d}-{month:02d}"


def month_files(checks: Sequence[Check], results: Sequence[CheckResult],
                cwd: Path, hasher: Callable[[Path], str],
                is_cloud_only: Callable[[Path], bool]) -> MonthFiles:
    """Find each new input of a name_period check (`results` line up with
    `checks`) under a file name that carries a month, after the steps.

    Only files whose name gives a month and whose size and mtime equal a
    new input's are candidates (a rename keeps both), so old month files
    are not read. A candidate that can be read must have the input's
    hash; a cloud-only or unreadable one, or an input known only by its
    legacy fingerprint, is matched by size and mtime.
    """
    periods: set[str] = set()
    missing: list[str] = []
    ids: set[str] = set()
    for c, r in zip(checks, results):
        if c.check != "new_file" or not c.name_period or not r.inputs:
            continue
        rx = re.compile(c.name_period)
        by_sig: dict[tuple[int, int], list[InputFile]] = {}
        for inp in r.inputs:
            by_sig.setdefault((inp.size, inp.mtime_ns), []).append(inp)
        found: set[str] = set()
        for p in expand_glob(c.target, cwd):
            month = _month_of(rx, p.name)
            if month is None:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            cands = by_sig.get((st.st_size, st.st_mtime_ns))
            if not cands:
                continue
            digest = None
            if not is_cloud_only(p):
                try:
                    digest = hasher(p)
                except FileNotFoundError:
                    continue
                except OSError:
                    digest = None
            matched = [i for i in cands if digest is None
                       or not _HEX64.fullmatch(i.id) or i.id == digest]
            if not matched:
                continue
            found.update(i.id for i in matched)
            periods.add(month)
            # The legacy fingerprint only when the content is unknown: it
            # would also match a same-size overwrite within the same second.
            ids.add(digest if digest is not None else _legacy(p.name, st))
        missing += [i.name for i in r.inputs if i.id not in found]
    return MonthFiles(sorted(periods), missing, ids)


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


def _peek(peek: Callable[[Path], str | None] | None, p: Path) -> str | None:
    if peek is None:
        return None
    try:
        return peek(p)
    except OSError:
        return None


def _new_inputs(target: str, cwd: Path, seen: set[str],
                hasher: Callable[[Path], str],
                is_cloud_only: Callable[[Path], bool],
                peek: Callable[[Path], str | None] | None = None,
                ) -> tuple[list[InputFile], list[str]]:
    """(unseen inputs, names of files that could not be read).

    A file is seen when its legacy fingerprint (tried first, so old inputs
    are not read) or its content hash is in `seen`. A cloud-only file is
    never opened, and a file that cannot be read (a sharing violation)
    is not dropped: both count by the hash `peek` finds in the cache
    without reading (a processed file OneDrive later frees up stays seen),
    else by their legacy fingerprint. A file vanishing between the glob
    and the read is skipped.
    """
    new: list[InputFile] = []
    unreadable: list[str] = []
    for p in expand_glob(target, cwd):
        try:
            st = p.stat()
        except FileNotFoundError:
            continue
        except OSError:
            unreadable.append(p.name)
            continue
        ident = _legacy(p.name, st)
        if ident in seen:
            continue
        if is_cloud_only(p):
            ident = _peek(peek, p) or ident
        else:
            try:
                ident = hasher(p)
            except FileNotFoundError:
                continue
            except OSError:
                unreadable.append(p.name)
                ident = _peek(peek, p) or ident
        if ident in seen or any(i.id == ident for i in new):
            continue
        new.append(InputFile(p.name, st.st_size, st.st_mtime_ns, ident))
    return new, unreadable


def _eval_pre_one(c: Check, cwd: Path, seen: set[str],
                  is_cloud_only: Callable[[Path], bool],
                  http_get: Callable[[str, float], int | None],
                  hasher: Callable[[Path], str],
                  peek: Callable[[Path], str | None] | None) -> CheckResult:
    def res(ok: bool, detail: str) -> CheckResult:
        return CheckResult(c.check, c.target, c.kind, ok, detail)

    if c.check == "new_file":
        new, unreadable = _new_inputs(c.target, cwd, seen, hasher,
                                      is_cloud_only, peek)
        note = (f"; cannot read {len(unreadable)} file(s): "
                f"{', '.join(unreadable)}" if unreadable else "")
        if new:
            return CheckResult(c.check, c.target, c.kind, True,
                               f"{len(new)} new file(s){note}",
                               [i.id for i in new], new)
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
                 peek: Callable[[Path], str | None] | None = None,
                 ) -> list[CheckResult]:
    """Evaluate every precondition; never short-circuits. `hasher` gives a
    file's content hash (pass a cached_hasher to avoid re-reading);
    `is_cloud_only` also keeps new_file from opening OneDrive placeholders;
    `peek` (a cached_hasher's) looks up a hash without reading the file."""
    return [_eval_pre_one(c, cwd, seen, is_cloud_only, http_get, hasher, peek)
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
