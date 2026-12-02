"""Due state and per-job status (what the owner sees as done/due/overdue)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from control_center.checks import CheckResult, cached_hasher, evaluate_pre
from control_center.config import (
    UI_JOBS_FILE, Config, ConfigError, Job, Schedule,
)
from control_center.periods import (
    attempts_on, day_target, is_attempt_day, next_attempt, nth_business_day,
    period_start,
)
from control_center.platform import Platform
from control_center.state import RunRecord, StateStore
from control_center.ui_jobs import page_job


@dataclass
class DueState:
    state: str  # manual, not_due, due, overdue, done, no_new_data
    detail: str = ""


def _unmet_input_detail(rec: RunRecord) -> str:
    for c in rec.checks:
        if not c.get("ok", True) and c.get("kind") == "input":
            return str(c.get("detail", ""))
    return ""


def _month_target_date(job: Job, now: datetime, holidays) -> date | None:
    s = job.schedule
    if s.kind == "business_day":
        return nth_business_day(now.year, now.month, s.n, holidays)
    return day_target(now.year, now.month, s.n, holidays)


def month_from_names(job: Job) -> bool:
    """A month job whose new_file input names carry the month they hold."""
    return job.period == "month" and any(
        c.check == "new_file" and c.name_period for c in job.pre)


def period_done(job: Job, runs: list[RunRecord], now: datetime) -> bool:
    """Has the period of `now` been done?

    Normally: a succeeded run started in the period (a run crossing
    midnight counts for the day it started). For a month job that reads
    the month from its input names: a succeeded run processed a file of
    this month, whenever that run started. A succeeded record without
    periods (written before they were recorded) keeps the normal rule, so
    an upgrade does not reopen a month that is already done.
    """
    start = period_start(job.period, now)
    if not month_from_names(job):
        return any(r.outcome == "succeeded" and r.started >= start
                   for r in runs)
    month = now.strftime("%Y-%m")
    return any(r.outcome == "succeeded"
               and (month in r.periods if r.periods is not None
                    else r.started >= start)
               for r in runs)


def input_driven(job: Job) -> bool:
    """A job that runs whenever a new input file is there, even in a
    period that is already done (a replaced export is processed promptly;
    without new input the attempt ends as no_new_data)."""
    return any(c.check == "new_file" and c.kind == "input" for c in job.pre)


def _next_period_start(period: str, now: datetime) -> datetime:
    start = period_start(period, now)
    if period == "month":
        return (start + timedelta(days=32)).replace(day=1)
    return start + timedelta(days=1)


def next_run(job: Job, runs: list[RunRecord], now: datetime,
             holidays) -> datetime | None:
    """The next scheduled attempt that will actually run the job: attempts
    left in a period that is already done skip (unless the job is input
    driven), so they are passed over."""
    after = now
    if not input_driven(job) and period_done(job, runs, now):
        after = _next_period_start(job.period, now) - timedelta(seconds=1)
    return next_attempt(job.schedule, after, holidays)


UPCOMING_DAYS = 62   # how far ahead the board looks: always the whole next month
UPCOMING_MAX = 400   # attempts listed per job
REASON_MAX = 200     # characters of a run's reason carried in the listing


def upcoming_runs(job: Job, runs: list[RunRecord], now: datetime, holidays,
                  days: int = UPCOMING_DAYS,
                  limit: int = UPCOMING_MAX) -> list[datetime]:
    """Scheduled attempts after `now`, through `days` days ahead, that will
    actually run the job as things stand: like next_run, attempts in a
    period that is already done are passed over (unless input driven)."""
    if job.schedule.kind == "manual":
        return []
    always = input_driven(job)
    out: list[datetime] = []
    for offset in range(days + 1):
        day = now.date() + timedelta(days=offset)
        for attempt in attempts_on(job.schedule, day, holidays):
            if attempt <= now:
                continue
            if always or not period_done(job, runs, attempt):
                out.append(attempt)
                if len(out) >= limit:
                    return out
    return out


def brief_run(rec: RunRecord) -> dict:
    """The few fields of a run the board and the activity list show."""
    return {
        "run_id": rec.run_id,
        "started": rec.started.isoformat(timespec="seconds"),
        "ended": rec.ended.isoformat(timespec="seconds") if rec.ended else None,
        "outcome": rec.outcome,
        "trigger": rec.trigger,
        "reason": rec.reason[:REASON_MAX],
        "failed_step": next((s.name for s in rec.steps
                             if s.status == "failed"), ""),
    }


def due_state(job: Job, runs: list[RunRecord], now: datetime,
              holidays) -> DueState:
    """Decide the due state. `runs` are newest first (StateStore.runs)."""
    s = job.schedule
    if s.kind == "manual":
        return DueState("manual")
    start = period_start(job.period, now)
    in_period = [r for r in runs if r.started >= start]
    if period_done(job, runs, now):
        return DueState("done")
    if any(r.outcome == "running" for r in in_period):
        return DueState("due", "running")

    if job.period == "day":
        attempts = attempts_on(s, now.date(), holidays)
        if not attempts or now < attempts[0]:
            return DueState("not_due")
        if now <= attempts[-1]:
            return DueState("due")
        today = [r for r in in_period if r.started.date() == now.date()]
        scheduled = [r for r in today if r.trigger == "scheduled"]
        if (scheduled and scheduled[0].outcome == "no_new_data"
                and not any(r.outcome in ("failed", "skipped") for r in today)):
            return DueState("no_new_data", "no export today")
        return DueState("overdue")

    # period == "month"
    if s.kind in ("days", "weekdays"):
        detail = ""
        if runs and runs[0].outcome == "no_new_data":
            detail = _unmet_input_detail(runs[0])
        if not detail and month_from_names(job):
            detail = f"no file for {now.strftime('%Y-%m')} processed yet"
        if job.remind_from_day is not None and now.day >= job.remind_from_day:
            return DueState("overdue", detail)
        return DueState("due", detail)
    target = _month_target_date(job, now, holidays)
    if target is None or now.date() < target:
        return DueState("not_due")
    attempts = attempts_on(s, target, holidays)
    if not attempts or (now.date() == target and now < attempts[0]):
        return DueState("not_due")
    if now.date() == target and now <= attempts[-1]:
        return DueState("due")
    return DueState("overdue")


def duration_stats(lines: list[dict]) -> dict:
    """Typical durations from the history (oldest first): succeeded runs
    only, as failed or empty attempts end early. Seconds, rounded."""
    ok = [l for l in lines if l.get("outcome") == "succeeded"
          and isinstance(l.get("seconds"), (int, float))]
    secs = [l["seconds"] for l in ok]
    per_step: dict[str, list] = {}
    for l in reversed(ok):  # newest first decides the order of the steps
        for st in l.get("steps") or []:
            if st.get("status") == "ok" and isinstance(st.get("seconds"), (int, float)):
                per_step.setdefault(st.get("name", ""), []).append(st["seconds"])
    return {
        "runs": len(ok), "all_runs": len(lines),
        "avg": round(sum(secs) / len(secs)) if secs else None,
        "longest": max(secs) if secs else None,
        "last": secs[-1] if secs else None,
        "steps": [{"name": name, "runs": len(v), "avg": round(sum(v) / len(v)),
                   "longest": max(v)} for name, v in per_step.items()],
    }


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}" + {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def schedule_text(s: Schedule) -> str:
    if s.kind == "manual":
        return "manual"
    times = sorted(s.times)
    clock = times[0] + (f" (+{len(times) - 1})" if len(times) > 1 else "")
    if s.kind == "days":
        return f"{'workdays' if s.days == 'business' else 'daily'} {clock}"
    if s.kind == "weekdays":
        return f"{', '.join(w.capitalize() for w in s.weekdays)} {clock}"
    if s.kind == "business_day":
        return f"{_ordinal(s.n)} business day {clock}"
    return f"day {s.n} (or next business day), {clock}"


@dataclass
class JobStatus:
    job_id: str
    name: str
    schedule: str
    due: DueState
    last: RunRecord | None
    running: RunRecord | None
    next_attempt: datetime | None
    unmet: list[CheckResult] = field(default_factory=list)
    follow_up: str = ""
    period: str = "day"
    schedule_raw: Schedule = field(default_factory=lambda: Schedule("manual"))
    # Start of the newest no_new_data attempt, shown under `last` when newer.
    last_check: datetime | None = None
    source: str = "jobs.toml"
    script: str = ""  # page jobs: the (first) script path and its arguments
    args: str = ""
    # page jobs: every script in run order, as {"path", "args"}
    scripts: list[dict] = field(default_factory=list)
    pause_seconds: int = 0  # wait before each step after the first
    # The board: every kept run, newest first, and the attempts ahead.
    recent: list[RunRecord] = field(default_factory=list)
    upcoming: list[datetime] = field(default_factory=list)
    # The steps in jobs.toml now, which the next run uses, as
    # {"name", "new"}; "new" when the latest run did not have that step.
    # Names only: a command is expanded from the environment.
    steps: list[dict] = field(default_factory=list)
    steps_changed: bool = False  # differs from the latest run's step list

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "name": self.name,
            "schedule": self.schedule,
            "due": {"state": self.due.state, "detail": self.due.detail},
            "last": self.last.to_dict() if self.last else None,
            "running": self.running.to_dict() if self.running else None,
            "next_attempt": (self.next_attempt.isoformat(timespec="seconds")
                             if self.next_attempt else None),
            "unmet": [u.to_dict() for u in self.unmet],
            "follow_up": self.follow_up,
            "period": self.period,
            "schedule_raw": {
                "kind": self.schedule_raw.kind,
                "days": self.schedule_raw.days,
                "n": self.schedule_raw.n,
                "times": list(self.schedule_raw.times),
                "weekdays": list(self.schedule_raw.weekdays),
            },
            "last_check": (self.last_check.isoformat(timespec="seconds")
                           if self.last_check else None),
            "source": self.source,
            "script": self.script,
            "args": self.args,
            "scripts": self.scripts,
            "pause_seconds": self.pause_seconds,
            "recent": [brief_run(r) for r in self.recent],
            "upcoming": [a.isoformat(timespec="seconds")
                         for a in self.upcoming],
            "steps": self.steps,
            "steps_changed": self.steps_changed,
        }


def _never_called(url: str, timeout: float) -> int | None:
    raise AssertionError("http_get must not be called in a status listing")


def _unmet_now(job: Job, store: StateStore, platform: Platform,
               hasher) -> list[CheckResult]:
    """Read-only precondition check; http_reachable is deferred to run time."""
    local = [c for c in job.pre if c.check != "http_reachable"]
    done = iter(evaluate_pre(local, job.cwd, store.read_seen(job.id),
                             is_cloud_only=platform.is_cloud_only,
                             http_get=_never_called, hasher=hasher,
                             peek=hasher.peek))
    results = []
    for c in job.pre:
        if c.check == "http_reachable":
            results.append(CheckResult(c.check, c.target, c.kind, True,
                                       "checked at run time"))
        else:
            results.append(next(done))
    return [r for r in results if not r.ok]


def _last(runs: list[RunRecord]) -> RunRecord | None:
    """Newest finished run that did something; a no_new_data attempt only
    when there is nothing else, so later empty attempts never hide a
    morning success or failure."""
    finished = [r for r in runs if r.outcome != "running"]
    return next((r for r in finished if r.outcome != "no_new_data"),
                finished[0] if finished else None)


def _step_fields(job: Job, latest: RunRecord | None) -> dict:
    """The configured steps, compared with the run the page shows as the
    latest one: a run's own step list is fixed when it starts, so steps
    added to jobs.toml afterwards appear only here until the next run."""
    names = [s.name for s in job.steps]
    before = [s.name for s in latest.steps] if latest else None
    return {
        "steps": [{"name": n, "new": before is not None and n not in before}
                  for n in names],
        "steps_changed": before is not None and before != names,
    }


def _page_fields(job: Job) -> dict:
    """script/args of a page job; empty for every other job (a hand-edited
    job in jobs.ui.toml is not in page form and shows no script)."""
    if job.source != UI_JOBS_FILE:
        return {}
    try:
        pj = page_job(job)
    except ConfigError:
        return {}
    return {"script": pj.script, "args": pj.args,
            "scripts": [{"path": s.path, "args": s.args} for s in pj.scripts]}


def job_statuses(cfg: Config, store: StateStore, platform: Platform,
                 now: datetime) -> list[JobStatus]:
    out = []
    cache = store.hash_cache()  # one read and at most one write per listing
    hasher = cached_hasher(cache)
    for job in cfg.jobs:
        runs = store.runs(job.id, now)
        running = next((r for r in runs if r.outcome == "running"), None)
        last = _last(runs)
        out.append(JobStatus(
            job_id=job.id,
            name=job.name,
            schedule=schedule_text(job.schedule),
            due=due_state(job, runs, now, cfg.settings.holidays),
            last=last,
            running=running,
            next_attempt=next_run(job, runs, now, cfg.settings.holidays),
            unmet=_unmet_now(job, store, platform, hasher),
            follow_up=job.follow_up,
            period=job.period,
            schedule_raw=job.schedule,
            last_check=next((r.started for r in runs
                             if r.outcome == "no_new_data"), None),
            source=job.source,
            pause_seconds=job.pause_seconds,
            recent=runs,
            upcoming=upcoming_runs(job, runs, now, cfg.settings.holidays),
            **_step_fields(job, running or last),
            **_page_fields(job),
        ))
    cache.flush()
    return out
