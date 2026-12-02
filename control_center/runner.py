"""Execute one run of one job end to end (spec section 6.3).

A run never shows success unless every step exited 0, printed its expected
text and the postconditions saw fresh output; a failure always notifies.
"""
from __future__ import annotations

import os
import subprocess
import time
from dataclasses import replace
from datetime import datetime
from typing import BinaryIO, Callable

from control_center.checks import (
    CheckResult, cached_hasher, evaluate_post, evaluate_pre,
    legacy_seen_hashes, month_files, unmet,
)
from control_center.commands import build_command, step_env
from control_center.config import Config, Job, Settings, Step
from control_center.delivery import (
    Delivery, SettingPlan, Written, deliver, plan_settings, record_written,
    watched_folders,
)
from control_center.periods import is_attempt_day
from control_center.platform import Platform
from control_center.script_scan import ScanResult, scan_job
from control_center.state import HEARTBEAT_EVERY, Lock, RunRecord, StateStore
from control_center.status import input_driven, month_from_names, period_done

FINISH_ATTEMPTS = 5
FINISH_RETRY_DELAY = 1.0
KILL_RETRY_EVERY = 5.0


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _already_done(job: Job, store: StateStore, at: datetime) -> bool:
    return period_done(job, store.runs(job.id, at), at)


def _should_notify(trigger: str, outcome: str) -> bool:
    if outcome == "failed":
        return True
    return trigger == "scheduled" and outcome in ("succeeded", "skipped")


def _keep_awake(platform: Platform, on: bool, job_id: str) -> None:
    """Ask the machine to stay awake (or let it sleep again); a refusal is
    reported and never stops the run."""
    try:
        platform.keep_awake(on)
    except Exception as exc:
        print(f"{job_id}: could not keep the machine awake: {exc}")


def _details(results: list[CheckResult]) -> str:
    return "; ".join(r.detail for r in results)


def _popen_options() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    # Own process group, so kill_tree can take the shell and its children.
    return {"shell": True, "start_new_session": True}


class _Run:
    """State of one run while it executes."""

    def __init__(self, cfg: Config, job: Job, store: StateStore,
                 platform: Platform, rec: RunRecord, locks: list[Lock],
                 now: Callable[[], datetime],
                 build: Callable[[Step, Settings], str],
                 http_get, poll_seconds: float,
                 monotonic: Callable[[], float]):
        self.cfg = cfg
        self.job = job
        self.store = store
        self.platform = platform
        self.rec = rec
        self.locks = locks
        self.now = now
        self.build = build
        self.http_get = http_get
        self.poll_seconds = poll_seconds
        self.monotonic = monotonic
        self.proc: subprocess.Popen | None = None
        self.plan = SettingPlan()
        self.last_beat = monotonic()
        self._cache = store.hash_cache()
        self._hash = cached_hasher(self._cache)

    def hasher(self, p) -> str:
        """Content hash of an input. Reading many large files on a share
        can take minutes, so the heartbeat goes on between files."""
        self.beat_if_due()
        return self._hash(p)

    def beat_if_due(self) -> None:
        """Beat when the last heartbeat is HEARTBEAT_EVERY old; cheap enough
        to call between the chunks of a long copy."""
        if self.monotonic() - self.last_beat >= HEARTBEAT_EVERY.total_seconds():
            self.beat()

    # -- bookkeeping --------------------------------------------------

    def beat(self) -> None:
        """Save the record with a fresh heartbeat and refresh every lock.

        A failed write (network share, file held open by a reader) is
        reported and retried at the next poll; it never stops the job.
        """
        t = self.now()
        self.rec.heartbeat = t
        try:
            self.store.save(self.rec)
            for lock in self.locks:
                lock.refresh(t)
        except OSError as exc:
            print(f"{self.job.id}: could not write heartbeat, retrying: {exc}")
            return
        self.last_beat = self.monotonic()

    def finish(self, outcome: str, reason: str = "") -> None:
        """Set the final outcome and save it; never raises OSError, so the
        caller still releases the locks and notifies the real outcome."""
        for s in self.rec.steps:
            if s.status in ("pending", "waiting"):
                s.status = "not_run"
        self.rec.outcome = outcome
        self.rec.reason = reason
        self.rec.ended = self.now()
        self.rec.heartbeat = self.rec.ended
        self._cache.flush()  # best effort, never raises OSError
        for attempt in range(1, FINISH_ATTEMPTS + 1):
            try:
                self.store.save(self.rec)
                break
            except OSError as exc:
                if attempt == FINISH_ATTEMPTS:
                    print(f"{self.job.id}: could not save the final record "
                          f"({outcome}): {exc}")
                    return
                time.sleep(FINISH_RETRY_DELAY)
        try:
            self.store.append_history(self.rec)
        except OSError as exc:
            print(f"{self.job.id}: could not write the run history: {exc}")

    def cancel_requested(self) -> bool:
        return self.store.cancel_requested(self.job.id, self.rec.run_id)

    # -- the run ------------------------------------------------------

    def execute(self) -> None:
        job, rec = self.job, self.rec
        seen = self.store.read_seen(job.id)
        pre = evaluate_pre(job.pre, job.cwd, seen,
                           is_cloud_only=self.platform.is_cloud_only,
                           http_get=self.http_get, hasher=self.hasher,
                           peek=self._hash.peek)
        self._cache.flush()
        rec.checks = [r.to_dict() for r in pre]
        missing_input = unmet(pre, "input")
        if missing_input:
            self.finish("no_new_data", _details(missing_input))
            return
        blocked = unmet(pre, "blocking")
        if blocked:
            self.finish("skipped", _details(blocked))
            return
        self.plan = plan_settings(job, rec.started)
        if self.plan.missing:
            self.finish("skipped", "delivery folder missing: "
                        + ", ".join(self.plan.missing))
            return
        self.beat()

        log_path = self.store.log_path(job.id, rec.run_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        failure: tuple[str, str] | None = None
        with open(log_path, "ab") as log:
            for i, step in enumerate(job.steps):
                if self.cancel_requested() or (
                        i and job.pause_seconds and self.pause(i, step, log)):
                    failure = ("cancelled", "cancelled by user")
                    break
                failure = self.run_step(i, step, log)
                if failure is not None:
                    break
        written = self.record()
        if failure is not None:
            self.finish(*failure)
            return

        # Truncated to whole seconds: file systems may store coarse mtimes.
        started = rec.started.replace(microsecond=0)
        post = evaluate_post(job.post, job.cwd, started)
        rec.checks.extend(r.to_dict() for r in post)
        not_written = [r for r in post if not r.ok]
        if not_written:
            self.finish("failed", "exited 0 but did not write: "
                        + "; ".join(r.target for r in not_written))
            return

        ids = {i for r in pre if r.check == "new_file" for i in r.fingerprints}
        cloud = self.platform.is_cloud_only
        if ids:
            months = month_files(job.pre, pre, job.cwd, self.hasher, cloud)
            if months.missing:
                # Step 1 left a new export under its own name (for GEDULD:
                # a file for that month already exists). Later steps only
                # read month-named files, so this run did not process it:
                # fail loudly and keep it new, so the next attempt retries.
                # Nothing of this run is delivered.
                self.finish("failed",
                            "new input not renamed to a month file name "
                            "(target exists?): " + ", ".join(months.missing))
                return

        delivery = self.deliver_outputs(written)
        if delivery.missing_required:
            self.finish("failed", "exited 0 but did not write: "
                        + "; ".join(delivery.missing_required))
            return

        if ids:
            if month_from_names(job):
                rec.periods = months.periods
            # Content hashes: an input a step renamed keeps its hash and so
            # stays seen. Inputs seen only by a legacy fingerprint get their
            # hash too, so identical copies of them count as seen as well.
            ids |= months.ids
            ids |= legacy_seen_hashes(job.pre, job.cwd, seen, self.hasher,
                                      cloud)
            self.store.write_seen(job.id, ids)
        self.finish("succeeded")

    def record(self) -> Written:
        """Record the files the run wrote in its watched folders and keep
        the list with the run. Any error is reported and never changes the
        run's outcome; the list is then empty and marked incomplete."""
        job = self.job
        try:
            scan = scan_job(job)
        except Exception as exc:
            print(f"{job.id}: could not scan the job's scripts: {exc}")
            scan = ScanResult(settings=(), paths=())
        try:
            folders = [f for f, _ in watched_folders(job, scan,
                                                     self.plan.targets)]
            written = record_written(folders, self.rec.started,
                                     self.store.root)
        except Exception as exc:
            print(f"{job.id}: could not record the written files: {exc}")
            return Written([], str(exc) or type(exc).__name__)
        try:
            self.store.write_written(job.id, self.rec.run_id, written)
        except Exception as exc:
            print(f"{job.id}: could not keep the written files: {exc}")
        return written

    def deliver_outputs(self, written: Written) -> Delivery:
        """Deliver the outputs; a problem is a `failed` item on the record,
        never a change of the run's outcome."""
        try:
            delivery = deliver(self.job, written, self.rec.started,
                               self.plan, self.beat_if_due)
        except Exception as exc:  # deliver() turns problems into items
            print(f"{self.job.id}: delivery failed: {exc}")
            delivery = Delivery([], [])
        self.rec.deliveries = delivery.items
        return delivery

    def pause(self, i: int, step: Step, log: BinaryIO) -> bool:
        """Wait job.pause_seconds before step i: a network drive may need a
        moment to show what the step before wrote. The step shows as
        "waiting" meanwhile. Returns True when the run was cancelled."""
        seconds = self.job.pause_seconds
        log.write(f"--- waiting {seconds}s before {step.name} ---\n"
                  .encode("utf-8"))
        log.flush()
        self.rec.steps[i].status = "waiting"
        self.beat()
        every = HEARTBEAT_EVERY.total_seconds()
        end = self.monotonic() + seconds
        while True:
            left = end - self.monotonic()
            if left <= 0:
                return False
            time.sleep(min(self.poll_seconds, left))
            if self.monotonic() - self.last_beat >= every:
                self.beat()
            if self.cancel_requested():
                return True

    def run_step(self, i: int, step: Step,
                 log: BinaryIO) -> tuple[str, str] | None:
        """Run one step; return (outcome, reason) when the run must end."""
        n = len(self.job.steps)
        res = self.rec.steps[i]
        log.write(f"=== {step.name} ===\n".encode("utf-8"))
        log.flush()
        offset = os.fstat(log.fileno()).st_size
        res.status = "running"
        res.started = _iso(self.now())
        self.beat()

        if i in self.plan.cmds:  # an output rule's option for this run
            step = replace(step, cmd=self.plan.cmds[i])
        cmd = self.build(step, self.cfg.settings)
        self.proc = subprocess.Popen(
            cmd, cwd=step.cwd or self.job.cwd,
            env=step_env(self.job, os.environ, self.cfg.settings,
                         overrides=self.plan.env),
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            **_popen_options())
        cancelled = False
        kill_due: float | None = None  # monotonic time of the next kill try
        every = HEARTBEAT_EVERY.total_seconds()
        while self.proc.poll() is None:
            time.sleep(self.poll_seconds)
            if self.monotonic() - self.last_beat >= every:
                self.beat()
            if not cancelled and self.cancel_requested():
                cancelled = True
                kill_due = self.monotonic()
            if kill_due is not None and self.monotonic() >= kill_due:
                try:
                    self.platform.kill_tree(self.proc.pid)
                    kill_due = None
                except Exception as exc:
                    print(f"{self.job.id}: kill failed, retrying: {exc}")
                    kill_due = self.monotonic() + KILL_RETRY_EVERY
        code = self.proc.returncode
        self.proc = None

        res.exit_code = code
        res.ended = _iso(self.now())
        res.status = "ok" if code == 0 and not cancelled else "failed"
        if cancelled:
            return "cancelled", "cancelled by user"
        if code != 0:
            return "failed", f"step {i + 1}/{n} '{step.name}' exited with {code}"
        if step.expect_output is not None:
            with open(log.name, "rb") as f:
                f.seek(offset)
                text = f.read().decode("utf-8", errors="replace")
            if step.expect_output not in text:
                res.status = "failed"
                return ("failed", f"step {i + 1}/{n} '{step.name}': "
                        f"output lacks '{step.expect_output}'")
        self.beat()
        return None

    def fail_internal(self, exc: Exception) -> None:
        """End the run as failed after an unexpected error; never raises."""
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.platform.kill_tree(self.proc.pid)
            except Exception:
                pass
        for s in self.rec.steps:
            if s.status == "running":
                s.status = "failed"
        try:
            self.finish("failed",
                        f"internal error: {type(exc).__name__}: {exc}")
        except Exception:
            pass  # the record may be unwritable; the notification still goes


def run_job(cfg: Config, job_id: str, trigger: str, store: StateStore,
            platform: Platform, *, now: Callable[[], datetime] = datetime.now,
            build: Callable[[Step, Settings], str] = build_command,
            http_get: Callable[[str, float], int | None] | None = None,
            poll_seconds: float = 1.0,
            monotonic: Callable[[], float] = time.monotonic,
            ) -> RunRecord | None:
    """Run one job once. Returns None when there was nothing to do.

    `http_get` defaults to the platform's check, which on Windows goes
    through the system proxy the way the probe verified.
    """
    job = cfg.job(job_id)
    if http_get is None:
        http_get = platform.http_status
    at = now()
    if trigger == "scheduled":
        if not is_attempt_day(job.schedule, at.date(), cfg.settings.holidays):
            print(f"{job.id}: {at.date()} is not an attempt day; nothing to do")
            return None
        if not input_driven(job) and _already_done(job, store, at):
            print(f"{job.id}: already succeeded this {job.period}; "
                  "nothing to do")
            return None

    pid = os.getpid()
    job_lock = store.acquire(job.id, pid, at)
    if job_lock is None:
        print(f"{job.id}: another run holds the job lock; not started")
        return None
    locks = [job_lock]
    rec: RunRecord | None = None
    try:
        if job.group:
            group_lock = store.acquire(f"group-{job.group}", pid, at)
            if group_lock is None:
                print(f"{job.id}: another run holds the group lock "
                      f"'{job.group}'; not started")
                return None
            locks.append(group_lock)

        # An error here propagates to the caller after the locks are
        # released; there is no record yet to finish or notify.
        rec = store.new_run(job.id, trigger, [s.name for s in job.steps],
                            pid, at)
        run = _Run(cfg, job, store, platform, rec, locks, now, build,
                   http_get, poll_seconds, monotonic)
        # From the checks to the final record: hashing inputs on a share
        # can take minutes too. Sleep would freeze the steps mid-run.
        _keep_awake(platform, True, job.id)
        try:
            run.execute()
        except Exception as exc:
            run.fail_internal(exc)
        finally:
            _keep_awake(platform, False, job.id)
    finally:
        for lock in reversed(locks):
            try:
                lock.release()
            except Exception as exc:
                print(f"{job.id}: could not release lock: {exc}")

    if _should_notify(trigger, rec.outcome):
        body = rec.reason
        if not body and rec.ended is not None:
            minutes = round((rec.ended - rec.started).total_seconds() / 60)
            body = f"{len(job.steps)} steps in {minutes} min"
        try:
            platform.notify(f"{job.name}: {rec.outcome}", body)
        except Exception as exc:
            print(f"{job.id}: notification failed: {exc}")
    undelivered = [d["reason"] for d in rec.deliveries
                   if d.get("status") == "failed"]
    if undelivered:
        try:
            platform.notify(f"{job.name}: output not delivered",
                            "; ".join(undelivered))
        except Exception as exc:
            print(f"{job.id}: notification failed: {exc}")
    return rec
