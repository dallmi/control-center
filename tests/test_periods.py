from datetime import date, datetime

from control_center.config import Schedule
from control_center.periods import (
    attempts_on, day_target, is_attempt_day, next_attempt, nth_business_day,
    period_start,
)

NONE = frozenset()
BIZ = Schedule(kind="days", days="business", times=("07:30", "09:00", "11:00"))


def test_nth_business_day():
    assert nth_business_day(2026, 2, 1, NONE) == date(2026, 2, 2)
    assert nth_business_day(2026, 2, 1, frozenset({date(2026, 2, 2)})) == date(2026, 2, 3)


def test_attempts_business_days():
    assert attempts_on(BIZ, date(2026, 2, 7), NONE) == []
    assert attempts_on(BIZ, date(2026, 2, 9), NONE) == [
        datetime(2026, 2, 9, 7, 30),
        datetime(2026, 2, 9, 9, 0),
        datetime(2026, 2, 9, 11, 0),
    ]


def test_attempts_day_n():
    s = Schedule(kind="day", n=31, times=("08:00",))
    # April has no 31st: the last day (Thu 30th) instead
    assert attempts_on(s, date(2026, 4, 30), NONE) == [datetime(2026, 4, 30, 8, 0)]
    # Sun 31 May: the next business day is in June, so Fri 29 May
    assert attempts_on(s, date(2026, 5, 31), NONE) == []
    assert attempts_on(s, date(2026, 5, 29), NONE) == [datetime(2026, 5, 29, 8, 0)]


def test_day_target_moves_weekends_and_holidays_to_the_next_business_day():
    assert day_target(2026, 12, 3, NONE) == date(2026, 12, 3)     # Thu
    assert day_target(2026, 12, 5, NONE) == date(2026, 12, 7)     # Sat -> Mon
    assert day_target(2026, 11, 28, NONE) == date(2026, 11, 30)   # Sat -> Mon
    assert day_target(2026, 12, 5, frozenset({date(2026, 12, 7)})) == date(2026, 12, 8)


def test_day_target_stays_in_its_month():
    assert day_target(2026, 11, 31, NONE) == date(2026, 11, 30)   # no 31st: Mon 30th
    assert day_target(2026, 2, 31, NONE) == date(2026, 2, 27)     # Sat 28th -> back to Fri
    assert day_target(2027, 1, 31, NONE) == date(2027, 1, 29)     # Sun 31st -> back to Fri


def test_is_attempt_day_day_n_skips_the_weekend_date():
    s = Schedule(kind="day", n=5, times=("08:00",))
    assert not is_attempt_day(s, date(2026, 12, 5), NONE)
    assert is_attempt_day(s, date(2026, 12, 7), NONE)


def test_next_attempt():
    s = Schedule(kind="days", days="business", times=("07:30",))
    assert next_attempt(s, datetime(2026, 2, 6, 12, 0), NONE) == datetime(2026, 2, 9, 7, 30)
    assert next_attempt(Schedule(kind="manual"), datetime(2026, 2, 6, 12, 0), NONE) is None


def test_period_start():
    assert period_start("month", datetime(2026, 3, 15, 10, 0)) == datetime(2026, 3, 1)
    assert period_start("day", datetime(2026, 3, 15, 10, 0)) == datetime(2026, 3, 15)


def test_is_attempt_day_weekdays_ignores_holidays():
    s = Schedule("weekdays", times=("09:00",), weekdays=("tue", "thu"))
    hol = frozenset({date(2026, 12, 1)})  # a Tuesday
    assert is_attempt_day(s, date(2026, 12, 1), hol)
    assert not is_attempt_day(s, date(2026, 12, 2), hol)
    assert is_attempt_day(s, date(2026, 12, 3), hol)
