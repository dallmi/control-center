"""Business-day and attempt-time rules (pure date logic)."""
from datetime import date, datetime, time, timedelta

from control_center.config import WEEKDAY_NAMES, Schedule

_SEARCH_DAYS = 62


def is_business_day(d: date, holidays: frozenset[date]) -> bool:
    return d.weekday() < 5 and d not in holidays


def nth_business_day(year: int, month: int, n: int, holidays: frozenset[date]) -> date:
    d = date(year, month, 1)
    count = 0
    while True:
        if is_business_day(d, holidays):
            count += 1
            if count == n:
                return d
        d += timedelta(days=1)


def period_start(period: str, at: datetime) -> datetime:
    if period == "month":
        return datetime(at.year, at.month, 1)
    return datetime(at.year, at.month, at.day)


def is_attempt_day(schedule: Schedule, d: date, holidays: frozenset[date]) -> bool:
    kind = schedule.kind
    if kind == "days":
        return True if schedule.days == "daily" else is_business_day(d, holidays)
    if kind == "weekdays":
        return WEEKDAY_NAMES[d.weekday()] in schedule.weekdays
    if kind == "business_day":
        return d == nth_business_day(d.year, d.month, schedule.n, holidays)
    if kind == "day":
        return d.day == schedule.n
    return False


def attempts_on(schedule: Schedule, d: date, holidays: frozenset[date]) -> list[datetime]:
    if not is_attempt_day(schedule, d, holidays):
        return []
    out = []
    for t in sorted(schedule.times):
        h, m = t.split(":")
        out.append(datetime.combine(d, time(int(h), int(m))))
    return out


def next_attempt(schedule: Schedule, after: datetime, holidays: frozenset[date]) -> datetime | None:
    if schedule.kind == "manual":
        return None
    for offset in range(_SEARCH_DAYS + 1):
        for dt in attempts_on(schedule, after.date() + timedelta(days=offset), holidays):
            if dt > after:
                return dt
    return None
