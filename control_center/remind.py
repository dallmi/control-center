"""Sign-in reminder: one notification summarising what needs attention."""
from __future__ import annotations

from datetime import datetime

from control_center.config import Config
from control_center.periods import is_attempt_day
from control_center.platform import Platform
from control_center.state import StateStore
from control_center.status import due_state


def reminder_lines(cfg: Config, store: StateStore, now: datetime,
                   since: datetime | None) -> list[str]:
    """Lines for the reminder; `since` None means all retained history."""
    hols = cfg.settings.holidays
    lines: list[str] = []
    if cfg.ui_error:
        lines.append(f"Jobs added in the page are not loaded: {cfg.ui_error}")
    for job in cfg.jobs:
        runs = store.runs(job.id, now)
        due = due_state(job, runs, now, hols)
        recent = [r for r in runs if since is None or r.started > since]

        if due.state == "overdue":
            if (job.schedule.kind in ("days", "weekdays")
                    and job.period == "month"):
                tail = f" - {due.detail}" if due.detail else ""
                lines.append(f"{job.name} not run this month{tail}")
            else:
                lines.append(f"{job.name} is overdue")

        for r in recent:
            if r.trigger == "scheduled" and r.outcome in ("failed", "skipped"):
                lines.append(f"{job.name}: {r.outcome} - {r.reason}")
        for r in recent:
            if r.outcome == "interrupted":
                lines.append(f"{job.name}: interrupted - "
                             f"{r.reason or 'run did not finish'}")

        # Only the latest no_new_data record is kept per job, so at most one
        # line. A past day counts when no run succeeded on it; today counts
        # only once due_state says so (the last attempt has passed).
        if job.period == "day" and runs:
            latest = next((r for r in runs if r.outcome == "no_new_data"), None)
            if (latest is not None and latest.trigger == "scheduled"
                    and (since is None or latest.started > since)):
                day = latest.started.date()
                succeeded = any(r.outcome == "succeeded"
                                and r.started.date() == day for r in runs)
                if (is_attempt_day(job.schedule, day, hols) and not succeeded
                        and (day < now.date()
                             or due.state == "no_new_data")):
                    lines.append(f"{job.name}: no export arrived on "
                                 f"{day.strftime('%d.%m.')}")
    return lines


def remind(cfg: Config, store: StateStore, platform: Platform,
           now: datetime) -> list[str]:
    lines = reminder_lines(cfg, store, now, store.last_remind())
    if lines:
        platform.notify("Control Center", "\n".join(lines))
    store.set_last_remind(now)
    return lines
