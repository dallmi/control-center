"""File-based state store: run records, logs, locks with heartbeat, seen
inputs and a cache of input content hashes.

State lives as plain files (possibly on a network drive shared by several
machines), so liveness is judged by heartbeat age and, for records written by
this machine, by whether the owning process still exists.
"""
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

HEARTBEAT_EVERY = timedelta(seconds=30)
STALE_AFTER = timedelta(minutes=3)
KEEP_RUNS = 50
REPLACE_ATTEMPTS = 5
REPLACE_RETRY_DELAY = 0.2
LOCK_OS_RETRIES = 3
LOCK_RETRY_DELAY = 0.2
HASH_CACHE_MAX = 2000  # entries kept in hash-cache.json, newest last
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def _seconds(start: str | datetime | None,
             end: str | datetime | None) -> int | None:
    if not start or not end:
        return None
    try:
        a = start if isinstance(start, datetime) else datetime.fromisoformat(start)
        b = end if isinstance(end, datetime) else datetime.fromisoformat(end)
    except ValueError:
        return None
    return max(0, round((b - a).total_seconds()))


def history_line(rec: "RunRecord") -> dict:
    """One finished run in the history: when it ran, how it ended and how
    long each step took (seconds; None for a step that did not run)."""
    return {
        "run_id": rec.run_id, "trigger": rec.trigger, "machine": rec.machine,
        "started": _iso(rec.started),
        "ended": _iso(rec.ended) if rec.ended else None,
        "seconds": _seconds(rec.started, rec.ended),
        "outcome": rec.outcome, "reason": rec.reason,
        "steps": [{"name": st.name, "status": st.status,
                   "exit_code": st.exit_code, "started": st.started,
                   "ended": st.ended, "seconds": _seconds(st.started, st.ended)}
                  for st in rec.steps],
    }


class _Unavailable(Exception):
    """A lock file operation kept failing with an OS error."""


def _os_retry(action):
    """Run `action`; a share hiccup or a file pending delete (PermissionError
    or another OSError) is retried LOCK_OS_RETRIES times before giving up
    with _Unavailable. FileExistsError and FileNotFoundError carry meaning
    for the caller and pass straight through."""
    for attempt in range(LOCK_OS_RETRIES + 1):
        try:
            return action()
        except (FileExistsError, FileNotFoundError):
            raise
        except OSError as exc:
            if attempt == LOCK_OS_RETRIES:
                raise _Unavailable(str(exc)) from exc
            time.sleep(LOCK_RETRY_DELAY)


def machine_id(computer_name: str) -> str:
    return hashlib.sha256(computer_name.encode("utf-8")).hexdigest()[:8]


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _write_atomic(path: Path, text: str,
                  verify: Callable[[Path], None] | None = None) -> None:
    """Write `text` to a sibling temp file, then replace `path` with it.

    `verify`, if given, sees the temp file before the replace; when it
    raises, the temp file is removed and `path` stays as it was.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}-{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    if verify is not None:
        try:
            verify(tmp)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
    try:
        _replace_retrying(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _replace_retrying(src: Path, dst: Path) -> None:
    """os.replace(src, dst), tried again on PermissionError.

    On Windows the replace fails while another process (the UI, a virus
    scanner) has a file open; that lasts moments, so try again. The last
    PermissionError is raised after REPLACE_ATTEMPTS tries."""
    for attempt in range(1, REPLACE_ATTEMPTS + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS:
                raise
            time.sleep(REPLACE_RETRY_DELAY)


def _read_json(path: Path):
    """Return parsed JSON, or None if the file is missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@dataclass
class StepResult:
    name: str
    status: str = "pending"  # pending, running, ok, failed, not_run
    exit_code: int | None = None
    started: str | None = None
    ended: str | None = None


@dataclass
class RunRecord:
    job_id: str
    run_id: str
    trigger: str
    machine: str
    pid: int
    started: datetime
    heartbeat: datetime
    outcome: str = "running"
    ended: datetime | None = None
    reason: str = ""
    steps: list[StepResult] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    # "YYYY-MM" months read from the names of the inputs a successful run
    # processed (new_file checks with name_period). None: not recorded (a
    # record from before this field, or a job without name_period).
    periods: list[str] | None = None
    # One item per output rule of the job: {"rule", "status", "target",
    # "files", "reason", "key"} (delivery.Delivery); "key" ties the item to
    # its rule. Empty when nothing delivered.
    deliveries: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["started"] = _iso(self.started)
        d["heartbeat"] = _iso(self.heartbeat)
        d["ended"] = _iso(self.ended) if self.ended else None
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "RunRecord":
        return cls(
            job_id=d["job_id"],
            run_id=d["run_id"],
            trigger=d["trigger"],
            machine=d["machine"],
            pid=d["pid"],
            started=datetime.fromisoformat(d["started"]),
            heartbeat=datetime.fromisoformat(d["heartbeat"]),
            outcome=d.get("outcome", "running"),
            ended=datetime.fromisoformat(d["ended"]) if d.get("ended") else None,
            reason=d.get("reason", ""),
            steps=[StepResult(**s) for s in d.get("steps", [])],
            checks=list(d.get("checks", [])),
            periods=(list(d["periods"]) if isinstance(d.get("periods"), list)
                     else None),
            deliveries=list(d.get("deliveries", [])),
        )


class HashCache:
    """Content hashes keyed by "path|size|mtime_ns", so a large input on a
    network share is read once, not on every status poll.

    Best effort: a missing or corrupt file counts as empty, values that are
    not SHA-256 hex are ignored, and a failed write only costs a re-read
    later. Each instance reads the file once; `put` only remembers, and
    `flush` writes all new entries at once, merged with what other
    processes wrote meanwhile.
    """

    def __init__(self, path: Path):
        self.path = path
        self._data: dict[str, str] | None = None
        self._new: dict[str, str] = {}

    def _read(self) -> dict[str, str]:
        data = _read_json(self.path)
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items()
                if isinstance(k, str) and isinstance(v, str)
                and _SHA256_HEX.fullmatch(v)}

    def get(self, key: str) -> str | None:
        if self._data is None:
            self._data = self._read()
        return self._data.get(key)

    def put(self, key: str, digest: str) -> None:
        if self._data is None:
            self._data = self._read()
        self._data[key] = digest
        self._new.pop(key, None)
        self._new[key] = digest

    def flush(self) -> None:
        if not self._new:
            return
        merged = self._read()
        for key, digest in self._new.items():
            merged.pop(key, None)
            merged[key] = digest  # newest last, so trimming drops the oldest
        keep = list(merged.items())[-HASH_CACHE_MAX:]
        self._new = {}
        try:
            _write_atomic(self.path, json.dumps(dict(keep)))
        except OSError:
            pass


class Lock:
    def __init__(self, store: "StateStore", path: Path, pid: int):
        self._store = store
        self._path = path
        self._pid = pid

    def _held_by_me(self) -> bool:
        data = _read_json(self._path)
        return bool(data) and data.get("machine") == self._store.machine \
            and data.get("pid") == self._pid

    def refresh(self, now: datetime) -> None:
        if self._held_by_me():
            _write_atomic(self._path, self._store._lock_text(self._pid, now))

    def release(self) -> None:
        if self._held_by_me():
            try:
                self._path.unlink()
            except FileNotFoundError:
                pass


class StateStore:
    def __init__(self, root: Path, machine: str, pid_alive: Callable[[int], bool]):
        self.root = Path(root)
        self.machine = machine
        self.pid_alive = pid_alive

    # -- liveness -----------------------------------------------------

    def _is_stale(self, machine: str, pid: int, heartbeat: datetime,
                  now: datetime) -> bool:
        if now - heartbeat > STALE_AFTER:
            return True
        return machine == self.machine and not self.pid_alive(pid)

    # -- run records --------------------------------------------------

    def _runs_dir(self, job_id: str) -> Path:
        return self.root / "runs" / job_id

    def _record_path(self, job_id: str, run_id: str) -> Path:
        return self._runs_dir(job_id) / f"{run_id}.json"

    def log_path(self, job_id: str, run_id: str) -> Path:
        return self.root / "logs" / job_id / f"{run_id}.log"

    def new_run(self, job_id: str, trigger: str, step_names: list[str],
                pid: int, now: datetime) -> RunRecord:
        base = now.strftime("%Y%m%d-%H%M%S")
        self._runs_dir(job_id).mkdir(parents=True, exist_ok=True)
        n = 1
        while True:
            run_id = base if n == 1 else f"{base}-{n}"
            rec = RunRecord(job_id, run_id, trigger, self.machine, pid, now, now,
                            steps=[StepResult(s) for s in step_names])
            try:
                # "x" reserves the id atomically, even across machines.
                with open(self._record_path(job_id, run_id), "x",
                          encoding="utf-8", newline="\n") as f:
                    json.dump(rec.to_dict(), f, indent=2)
                return rec
            except FileExistsError:
                n += 1

    def save(self, rec: RunRecord) -> None:
        _write_atomic(self._record_path(rec.job_id, rec.run_id),
                      json.dumps(rec.to_dict(), indent=2))
        if rec.outcome == "no_new_data":
            for other in self._load_all(rec.job_id):
                if other.run_id != rec.run_id and other.outcome == "no_new_data":
                    self._delete_run(other.job_id, other.run_id)
        self.prune(rec.job_id)

    def _load_all(self, job_id: str) -> list[RunRecord]:
        recs = []
        d = self._runs_dir(job_id)
        if not d.is_dir():
            return recs
        for p in d.glob("*.json"):
            data = _read_json(p)
            if not data:
                continue
            try:
                recs.append(RunRecord.from_dict(data))
            except (KeyError, TypeError, ValueError):
                continue
        recs.sort(key=lambda r: (r.started, r.run_id), reverse=True)
        return recs

    def _view(self, rec: RunRecord, now: datetime) -> RunRecord:
        if rec.outcome == "running" and self._is_stale(
                rec.machine, rec.pid, rec.heartbeat, now):
            rec.outcome = "interrupted"
        return rec

    def runs(self, job_id: str, now: datetime) -> list[RunRecord]:
        return [self._view(r, now) for r in self._load_all(job_id)]

    def get(self, job_id: str, run_id: str, now: datetime) -> RunRecord:
        data = _read_json(self._record_path(job_id, run_id))
        if data is None:
            raise FileNotFoundError(f"no run {job_id}/{run_id}")
        return self._view(RunRecord.from_dict(data), now)

    def _delete_run(self, job_id: str, run_id: str) -> None:
        for p in (self._record_path(job_id, run_id), self.log_path(job_id, run_id),
                  self._written_path(job_id, run_id)):
            try:
                p.unlink()
            except FileNotFoundError:
                pass

    def prune(self, job_id: str) -> None:
        for rec in self._load_all(job_id)[KEEP_RUNS:]:
            self._delete_run(job_id, rec.run_id)

    # -- written files ------------------------------------------------

    def _written_path(self, job_id: str, run_id: str) -> Path:
        return self.root / "written" / job_id / f"{run_id}.json"

    def write_written(self, job_id: str, run_id: str, w) -> None:
        """Keep what a run wrote (a `delivery.Written`) next to its record."""
        _write_atomic(self._written_path(job_id, run_id),
                      json.dumps({"entries": w.entries,
                                  "incomplete": w.incomplete,
                                  "unreachable": w.unreachable}, indent=2))

    def read_written(self, job_id: str, run_id: str):
        """The `Written` kept for a run, or None when missing or unreadable."""
        from control_center.delivery import Written
        data = _read_json(self._written_path(job_id, run_id))
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            return None
        inc = data.get("incomplete")
        unreachable = data.get("unreachable", [])
        return Written(list(data["entries"]),
                       inc if isinstance(inc, str) else None,
                       [u for u in unreachable if isinstance(u, str)]
                       if isinstance(unreachable, list) else [])

    # -- history ------------------------------------------------------

    def history_path(self, job_id: str) -> Path:
        return self.root / "history" / f"{job_id}.jsonl"

    def append_history(self, rec: RunRecord) -> None:
        """Append one line for a finished run to the job's history, which is
        never pruned (records and logs keep only the newest KEEP_RUNS). The
        first append also writes the finished records already there."""
        path = self.history_path(rec.job_id)
        if path.exists():
            known = {line.get("run_id") for line in self.history(rec.job_id)}
            todo = [rec]
        else:
            known = set()
            todo = sorted((r for r in self._load_all(rec.job_id)
                           if r.ended is not None and r.outcome != "running"),
                          key=lambda r: (r.started, r.run_id))
            if rec.run_id not in {r.run_id for r in todo}:
                todo.append(rec)
        text = "".join(json.dumps(history_line(r)) + "\n"
                       for r in todo if r.run_id not in known)
        if not text:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def history(self, job_id: str) -> list[dict]:
        """History lines, oldest first; unreadable lines are skipped."""
        try:
            raw = self.history_path(job_id).read_text(encoding="utf-8")
        except OSError:
            return []
        out = []
        for line in raw.splitlines():
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                out.append(data)
        return out

    # -- locks --------------------------------------------------------

    def _lock_text(self, pid: int, now: datetime) -> str:
        return json.dumps({"machine": self.machine, "pid": pid,
                           "heartbeat": _iso(now)})

    def _lock_is_stale(self, path: Path, now: datetime) -> bool:
        """Judge a lock file; empty/unparsable content counts as held until
        its mtime is older than STALE_AFTER (it may be mid-creation)."""
        data = _read_json(path)
        try:
            return self._is_stale(data["machine"], data["pid"],
                                  datetime.fromisoformat(data["heartbeat"]), now)
        except (KeyError, TypeError, ValueError):
            pass
        try:
            age = now.timestamp() - path.stat().st_mtime
        except FileNotFoundError:
            return False  # vanished; the retry loop will try to create it
        return age > STALE_AFTER.total_seconds()

    def _create_lock(self, path: Path, pid: int, now: datetime) -> None:
        with open(path, "x", encoding="utf-8", newline="\n") as f:
            f.write(self._lock_text(pid, now))

    def acquire(self, name: str, pid: int, now: datetime) -> Lock | None:
        """Take the named lock, or None when it is held. A lock file that
        cannot be created or taken over (an OS error that persists through
        the retries) counts as held."""
        try:
            return self._acquire(name, pid, now)
        except _Unavailable:
            return None

    def _acquire(self, name: str, pid: int, now: datetime) -> Lock | None:
        path = self.root / "locks" / f"{name}.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            try:
                _os_retry(lambda: self._create_lock(path, pid, now))
                return Lock(self, path, pid)
            except FileExistsError:
                pass
            if not self._lock_is_stale(path, now):
                if path.exists():
                    return None
                continue
            # Stale takeover: only the process whose rename succeeds proceeds.
            graveyard = path.with_name(f"{path.name}.stale-{uuid.uuid4().hex}")
            try:
                _os_retry(lambda: os.rename(path, graveyard))
            except FileNotFoundError:
                return None  # someone else won the takeover
            if not self._lock_is_stale(graveyard, now):
                # We moved a live lock a racing winner had just created; put it back.
                if not path.exists():
                    try:
                        os.rename(graveyard, path)
                    except OSError:
                        pass
                return None
            try:
                graveyard.unlink()
            except OSError:
                pass
        return None

    # -- seen inputs --------------------------------------------------

    def read_seen(self, job_id: str) -> set[str]:
        data = _read_json(self.root / "seen" / f"{job_id}.json")
        return set(data) if isinstance(data, list) else set()

    def write_seen(self, job_id: str, fingerprints: set[str]) -> None:
        merged = self.read_seen(job_id) | set(fingerprints)
        _write_atomic(self.root / "seen" / f"{job_id}.json",
                      json.dumps(sorted(merged)))

    def hash_cache(self) -> HashCache:
        return HashCache(self.root / "hash-cache.json")

    # -- cancel flags -------------------------------------------------

    def _cancel_path(self, job_id: str, run_id: str) -> Path:
        return self.root / "cancel" / f"{job_id}-{run_id}"

    def cancel_requested(self, job_id: str, run_id: str) -> bool:
        return self._cancel_path(job_id, run_id).exists()

    def request_cancel(self, job_id: str, run_id: str) -> None:
        p = self._cancel_path(job_id, run_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()

    # -- reminder -----------------------------------------------------

    def last_remind(self) -> datetime | None:
        data = _read_json(self.root / "remind.json")
        try:
            return datetime.fromisoformat(data["last_remind"])
        except (TypeError, KeyError, ValueError):
            return None

    def set_last_remind(self, at: datetime) -> None:
        _write_atomic(self.root / "remind.json",
                      json.dumps({"last_remind": _iso(at)}))
