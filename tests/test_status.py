from datetime import datetime, timedelta
from pathlib import Path

from control_center.config import Check, Config, Job, Schedule, Settings, Step
from control_center.state import RunRecord, StateStore
from control_center.status import (
    DueState, due_state, duration_stats, job_statuses, next_run, schedule_text,
    upcoming_runs,
)
from tests.fakes import FakePlatform

HOLS = frozenset()
CPLAN_S = Schedule("days", "business", None, ("07:30", "09:00", "11:00"))
BC_S = Schedule("business_day", None, 1, ("18:00",))
GED_S = Schedule("days", "business", None, ("18:00",))


def job(id="j", period="day", schedule=CPLAN_S, remind=None, pre=(), name=None):
    return Job(id, name or id, Path("."), period, schedule,
               (Step("s", "x"),), tuple(pre), (), {}, None, "", remind)


def rec(outcome, started, trigger="scheduled", checks=None, reason="", job_id="j"):
    return RunRecord(job_id, started.strftime("%H%M%S"), trigger, "m", 1,
                     started, started, outcome=outcome, reason=reason,
                     checks=checks or [])


def at(day, hm):
    return datetime.fromisoformat(f"{day}T{hm}:00")


MON = "2026-11-30"  # Monday


def test_manual():
    j = job(schedule=Schedule("manual"))
    assert due_state(j, [], at(MON, "10:00"), HOLS) == DueState("manual")


def test_cplan_times():
    j = job()
    assert due_state(j, [], at(MON, "07:00"), HOLS).state == "not_due"
    assert due_state(j, [], at(MON, "08:00"), HOLS).state == "due"
    assert due_state(j, [], at("2026-11-28", "12:00"), HOLS).state == "not_due"


def test_cplan_no_new_data_failed_done():
    j = job()
    nnd = [rec("no_new_data", at(MON, "11:00")), rec("no_new_data", at(MON, "09:00"))]
    s = due_state(j, nnd, at(MON, "11:30"), HOLS)
    assert s == DueState("no_new_data", "no export today")
    failed = [rec("failed", at(MON, "09:00"))]
    assert due_state(j, failed, at(MON, "11:30"), HOLS).state == "overdue"
    mixed = [rec("no_new_data", at(MON, "11:00")), rec("failed", at(MON, "09:00"))]
    assert due_state(j, mixed, at(MON, "11:30"), HOLS).state == "overdue"
    ok = [rec("succeeded", at(MON, "07:31"))]
    assert due_state(j, ok, at(MON, "11:30"), HOLS).state == "done"
    assert due_state(j, [], at(MON, "11:30"), HOLS).state == "overdue"


def test_running_is_due_never_overdue():
    j = job()
    s = due_state(j, [rec("running", at(MON, "11:00"))], at(MON, "11:30"), HOLS)
    assert s == DueState("due", "running")


def test_interrupted_is_not_success():
    j = job()
    s = due_state(j, [rec("interrupted", at(MON, "09:00"))], at(MON, "11:30"), HOLS)
    assert s.state == "overdue"


def test_brightcove_like():
    j = job(period="month", schedule=BC_S)
    d1 = "2026-12-01"
    assert due_state(j, [], at(d1, "09:00"), HOLS).state == "not_due"
    assert due_state(j, [], at(d1, "18:30"), HOLS).state == "overdue"
    run = [rec("running", at(d1, "18:00"))]
    assert due_state(j, run, at(d1, "18:30"), HOLS).state == "due"
    assert due_state(j, [], at("2026-12-02", "10:00"), HOLS).state == "overdue"
    ok = [rec("succeeded", at(d1, "18:00"))]
    assert due_state(j, ok, at("2026-12-02", "10:00"), HOLS).state == "done"
    assert due_state(j, [], at(d1, "18:00"), HOLS).state == "due"
    assert due_state(j, [], at("2026-11-01", "10:00"), HOLS).state == "not_due"


def test_month_fixed_day():
    j = job(period="month", schedule=Schedule("day", None, 3, ("18:30",)))
    assert due_state(j, [], at("2026-12-02", "20:00"), HOLS).state == "not_due"
    assert due_state(j, [], at("2026-12-03", "19:00"), HOLS).state == "overdue"
    assert due_state(j, [], at("2026-12-03", "10:00"), HOLS).state == "not_due"
    assert due_state(j, [], at("2026-12-03", "18:00"), HOLS).state == "not_due"
    feb = job(period="month", schedule=Schedule("day", None, 31, ("18:30",)))
    # no 31st and Sat 28th: Fri 27th is the attempt day
    assert due_state(feb, [], at("2026-02-27", "10:00"), HOLS).state == "not_due"
    assert due_state(feb, [], at("2026-02-28", "20:00"), HOLS).state == "overdue"
    sat = job(period="month", schedule=Schedule("day", None, 5, ("18:30",)))
    assert due_state(sat, [], at("2026-12-05", "20:00"), HOLS).state == "not_due"
    assert due_state(sat, [], at("2026-12-07", "20:00"), HOLS).state == "overdue"


def test_schedule_text_day_n_says_it_moves():
    assert schedule_text(Schedule("day", None, 5, ("18:30",))) == "day 5 (or next business day), 18:30"


def test_geduld_like():
    j = job(period="month", schedule=GED_S, remind=5)
    assert due_state(j, [], at("2026-12-03", "10:00"), HOLS).state == "due"
    assert due_state(j, [], at("2026-12-06", "10:00"), HOLS).state == "overdue"
    nnd = [rec("no_new_data", at("2026-12-03", "18:00"),
               checks=[{"ok": False, "kind": "input", "detail": "no new file for X"}])]
    s = due_state(j, nnd, at("2026-12-06", "10:00"), HOLS)
    assert s == DueState("overdue", "no new file for X")
    s = due_state(j, nnd, at("2026-12-04", "10:00"), HOLS)
    assert s == DueState("due", "no new file for X")


def test_run_crossing_midnight_counts_for_start_day():
    runs = [rec("succeeded", at("2026-11-30", "23:50"))]
    now = at("2026-12-01", "08:00")
    assert due_state(job(period="month", schedule=BC_S), runs, now, HOLS).state != "done"
    assert due_state(job(), runs, now, HOLS).state != "done"


def test_schedule_text():
    assert schedule_text(Schedule("manual")) == "manual"
    assert schedule_text(CPLAN_S) == "workdays 07:30 (+2)"
    assert schedule_text(Schedule("days", "daily", None, ("06:00",))) == "daily 06:00"
    assert schedule_text(BC_S) == "1st business day 18:00"
    assert schedule_text(Schedule("business_day", None, 2, ("08:00",))) == "2nd business day 08:00"
    assert schedule_text(Schedule("business_day", None, 3, ("08:00",))) == "3rd business day 08:00"
    assert schedule_text(Schedule("business_day", None, 11, ("08:00",))) == "11th business day 08:00"
    assert schedule_text(Schedule("day", None, 3, ("18:30",))) == "day 3 (or next business day), 18:30"


def test_schedule_text_weekdays():
    s = Schedule("weekdays", times=("09:00", "14:00"), weekdays=("tue", "thu"))
    assert schedule_text(s) == "Tue, Thu 09:00 (+1)"


WD_S = Schedule("weekdays", times=("09:00",), weekdays=("tue", "thu"))


def test_due_state_weekdays_day_period():
    j = job(schedule=WD_S)
    assert due_state(j, [], at("2026-12-02", "10:00"), HOLS).state == "not_due"  # Wed
    assert due_state(j, [], at("2026-12-01", "08:00"), HOLS).state == "not_due"  # Tue early
    assert due_state(j, [], at("2026-12-01", "10:00"), HOLS).state == "overdue"  # Tue late


def test_due_state_weekdays_month_period():
    j = job(period="month", schedule=WD_S, remind=5)
    assert due_state(j, [], at("2026-12-03", "10:00"), HOLS).state == "due"
    assert due_state(j, [], at("2026-12-06", "10:00"), HOLS).state == "overdue"


def test_job_statuses(tmp_path):
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    cloud = tmp_path / "a.csv"
    cloud.write_text("x")
    pre = (Check("files_local", str(tmp_path / "*.csv"), "input"),
           Check("http_reachable", "http://127.0.0.1:1/x", "blocking"),
           Check("exists", str(tmp_path / "missing"), "blocking"))
    j = job(id="a", name="Alpha", pre=pre)
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 (j,))
    now = at(MON, "08:00")
    r = store.new_run("a", "scheduled", ["s"], 1, now - timedelta(hours=1))
    r.outcome = "failed"
    store.save(r)
    plat = FakePlatform(cloud_only={cloud})
    (st,) = job_statuses(cfg, store, plat, now)
    assert st.name == "Alpha" and st.schedule == "workdays 07:30 (+2)"
    assert st.due.state == "due"
    assert st.last.outcome == "failed" and st.running is None
    assert st.next_attempt == at(MON, "09:00")
    assert [u.check for u in st.unmet] == ["files_local", "exists"]
    d = st.to_dict()
    assert d["next_attempt"] == "2026-11-30T09:00:00"
    assert d["due"] == {"state": "due", "detail": ""}


def test_to_dict_carries_raw_schedule_and_period(tmp_path):
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    jobs = (job(id="a"),
            job(id="b", period="month", schedule=BC_S),
            job(id="c", schedule=Schedule("manual")))
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 jobs)
    a, b, c = (s.to_dict() for s in
               job_statuses(cfg, store, FakePlatform(), at(MON, "08:00")))
    assert a["schedule"] == "workdays 07:30 (+2)"
    assert a["schedule_raw"] == {"kind": "days", "days": "business", "n": None,
                                 "times": ["07:30", "09:00", "11:00"], "weekdays": []}
    assert a["period"] == "day"
    assert b["schedule_raw"] == {"kind": "business_day", "days": None, "n": 1,
                                 "times": ["18:00"], "weekdays": []}
    assert b["period"] == "month"
    assert c["schedule_raw"] == {"kind": "manual", "days": None, "n": None,
                                 "times": [], "weekdays": []}


# ------------------------------------------------ month done by file name

RX = "GEDULD_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})"
GED_PRE = (Check("new_file", "in/*.xlsx", "input", RX),)


def ged_named():
    return job(id="g", name="GEDULD", period="month", schedule=GED_S,
               remind=5, pre=GED_PRE)


def done_rec(started, periods):
    r = rec("succeeded", started)
    r.periods = list(periods)
    return r


def test_name_period_month_done_only_for_its_own_month():
    j = ged_named()
    nov = [done_rec(at("2026-11-10", "18:00"), ["2026-11"])]
    assert due_state(j, nov, at("2026-11-11", "10:00"), HOLS).state == "done"
    # On Dec 1 the November run does not make December done.
    assert due_state(j, nov, at("2026-12-01", "10:00"), HOLS).state == "due"
    # A corrected November file processed on Dec 1: December still open.
    corr = [done_rec(at("2026-12-01", "18:00"), ["2026-11"])] + nov
    s = due_state(j, corr, at("2026-12-01", "19:00"), HOLS)
    assert s.state == "due"
    assert "2026-12" in s.detail
    assert due_state(j, corr, at("2026-12-06", "10:00"), HOLS).state == "overdue"
    dec = [done_rec(at("2026-12-01", "18:00"), ["2026-12"])]
    assert due_state(j, dec, at("2026-12-01", "19:00"), HOLS).state == "done"


def test_name_period_counts_regardless_of_run_start():
    j = ged_named()
    early = [done_rec(at("2026-11-30", "18:00"), ["2026-12"])]
    assert due_state(j, early, at("2026-12-06", "10:00"), HOLS).state == "done"


def test_name_period_succeeded_without_periods_is_not_done():
    j = ged_named()
    runs = [done_rec(at("2026-12-02", "18:00"), [])]
    assert due_state(j, runs, at("2026-12-03", "10:00"), HOLS).state == "due"


def test_name_period_no_new_data_detail_wins():
    j = ged_named()
    nnd = rec("no_new_data", at("2026-12-03", "18:00"),
              checks=[{"ok": False, "kind": "input", "detail": "no new file for X"}])
    s = due_state(j, [nnd], at("2026-12-06", "10:00"), HOLS)
    assert s == DueState("overdue", "no new file for X")


def test_without_name_period_month_rule_is_unchanged():
    j = job(id="g", period="month", schedule=GED_S, remind=5,
            pre=(Check("new_file", "in/*.xlsx", "input"),))
    runs = [rec("succeeded", at("2026-12-01", "18:00"))]
    assert due_state(j, runs, at("2026-12-06", "10:00"), HOLS).state == "done"
    s = due_state(j, [], at("2026-12-04", "10:00"), HOLS)
    assert s == DueState("due", "")


# ------------------------------------------------ last run vs. last check

def _listing(tmp_path, outcomes):
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    for outcome, started in outcomes:
        r = store.new_run("a", "scheduled", ["s"], 1, started)
        r.outcome = outcome
        store.save(r)
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 (job(id="a"),))
    (st,) = job_statuses(cfg, store, FakePlatform(), at(MON, "12:00"))
    return st


def test_last_skips_later_no_new_data(tmp_path):
    st = _listing(tmp_path, [("succeeded", at(MON, "07:30")),
                             ("no_new_data", at(MON, "09:00")),
                             ("no_new_data", at(MON, "11:00"))])
    assert st.last.outcome == "succeeded"
    assert st.last.started == at(MON, "07:30")
    d = st.to_dict()
    assert d["last"]["outcome"] == "succeeded"
    assert d["last_check"] == "2026-11-30T11:00:00"


def test_last_is_no_new_data_when_nothing_else(tmp_path):
    st = _listing(tmp_path, [("no_new_data", at(MON, "07:30"))])
    assert st.last.outcome == "no_new_data"
    assert st.to_dict()["last_check"] == "2026-11-30T07:30:00"


def test_last_check_none_without_no_new_data(tmp_path):
    st = _listing(tmp_path, [("failed", at(MON, "07:30"))])
    assert st.last.outcome == "failed"
    assert st.to_dict()["last_check"] is None
    assert _listing(tmp_path / "x", []).to_dict()["last_check"] is None



def test_name_period_legacy_record_uses_start_rule():
    """Records written before periods existed: started in the month = done."""
    j = ged_named()
    legacy = rec("succeeded", at("2026-12-02", "18:00")).to_dict()
    del legacy["periods"]
    old = RunRecord.from_dict(legacy)
    assert old.periods is None
    assert due_state(j, [old], at("2026-12-06", "10:00"), HOLS).state == "done"
    assert due_state(j, [old], at("2027-01-06", "10:00"), HOLS).state == "overdue"


FRI = "2026-11-27"  # Friday


def test_next_run_skips_the_rest_of_a_done_day():
    j = job()  # workdays 07:30, 09:00, 11:00; period day
    runs = [rec("succeeded", at(FRI, "07:30"))]
    # done today: the 09:00 and 11:00 attempts skip, so Monday 07:30 is next
    assert next_run(j, runs, at(FRI, "08:00"), HOLS) == at(MON, "07:30")
    # not done (failed): the next attempt today
    assert next_run(j, [rec("failed", at(FRI, "07:30"))], at(FRI, "08:00"),
                    HOLS) == at(FRI, "09:00")


def test_next_run_skips_the_rest_of_a_done_month():
    j = job(period="month", schedule=GED_S)  # workdays 18:00, period month
    runs = [rec("succeeded", at("2026-12-01", "18:00"))]
    assert next_run(j, runs, at("2026-12-02", "10:00"), HOLS) == at("2027-01-01", "18:00")


def test_next_run_input_driven_job_keeps_every_attempt():
    j = job(period="month", schedule=GED_S,
            pre=(Check("new_file", "*.xlsx", "input"),))
    runs = [rec("succeeded", at("2026-12-01", "18:00"))]
    assert next_run(j, runs, at("2026-12-02", "10:00"), HOLS) == at("2026-12-02", "18:00")


def test_next_run_manual_is_none():
    assert next_run(job(schedule=Schedule("manual")), [], at(FRI, "08:00"), HOLS) is None


# ------------------------------------------------ board data: upcoming, recent

def test_upcoming_runs_starts_with_the_next_run_and_skips_a_done_day():
    j = job()  # workdays 07:30, 09:00, 11:00; period day
    runs = [rec("succeeded", at(FRI, "07:30"))]
    up = upcoming_runs(j, runs, at(FRI, "08:00"), HOLS, days=4)
    assert up[0] == next_run(j, runs, at(FRI, "08:00"), HOLS) == at(MON, "07:30")
    assert up[:4] == [at(MON, "07:30"), at(MON, "09:00"), at(MON, "11:00"),
                      at("2026-12-01", "07:30")]
    # not done: the rest of today is still ahead
    failed = [rec("failed", at(FRI, "07:30"))]
    assert upcoming_runs(j, failed, at(FRI, "08:00"), HOLS, days=0) == [
        at(FRI, "09:00"), at(FRI, "11:00")]


def test_upcoming_runs_done_month_resumes_next_month():
    j = job(period="month", schedule=GED_S)
    runs = [rec("succeeded", at("2026-12-01", "18:00"))]
    up = upcoming_runs(j, runs, at("2026-12-30", "10:00"), HOLS, days=5)
    assert up == [at("2027-01-01", "18:00"), at("2027-01-04", "18:00")]


def test_upcoming_runs_input_driven_keeps_every_attempt_and_manual_has_none():
    j = job(period="month", schedule=GED_S,
            pre=(Check("new_file", "*.xlsx", "input"),))
    runs = [rec("succeeded", at("2026-12-01", "18:00"))]
    assert upcoming_runs(j, runs, at("2026-12-02", "10:00"), HOLS, days=1) == [
        at("2026-12-02", "18:00"), at("2026-12-03", "18:00")]
    assert upcoming_runs(job(schedule=Schedule("manual")), [],
                         at(FRI, "08:00"), HOLS) == []


def test_upcoming_runs_is_capped():
    assert len(upcoming_runs(job(), [], at(FRI, "08:00"), HOLS,
                             days=30, limit=5)) == 5


def test_listing_carries_recent_runs_and_upcoming(tmp_path):
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 (job(id="a"),))
    now = at(MON, "08:00")
    ok = store.new_run("a", "scheduled", ["one", "two"], 1,
                       now - timedelta(days=3))
    ok.outcome = "succeeded"
    ok.ended = ok.started + timedelta(minutes=4)
    store.save(ok)
    bad = store.new_run("a", "manual", ["one", "two"], 1,
                        now - timedelta(minutes=30))
    bad.outcome = "failed"
    bad.ended = bad.started + timedelta(minutes=1)
    bad.reason = "x" * 500
    bad.steps[0].status = "ok"
    bad.steps[1].status = "failed"
    store.save(bad)
    (st,) = job_statuses(cfg, store, FakePlatform(), now)
    d = st.to_dict()
    assert [r["outcome"] for r in d["recent"]] == ["failed", "succeeded"]
    newest = d["recent"][0]
    assert newest["run_id"] == bad.run_id and newest["trigger"] == "manual"
    assert newest["started"] == "2026-11-30T07:30:00"
    assert newest["ended"] == "2026-11-30T07:31:00"
    assert newest["failed_step"] == "two" and len(newest["reason"]) == 200
    assert d["recent"][1]["failed_step"] == ""
    assert d["upcoming"][:2] == ["2026-11-30T09:00:00", "2026-11-30T11:00:00"]



# ------------------------------------------------ configured steps

def five_then_seven(tmp_path, running=False):
    """Brightcove-like: the latest run had five steps, jobs.toml now has
    seven."""
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    names = ["CMS", "Viewed", "Daily", "Combine", "Parquet"]
    j = Job("bc", "Brightcove", Path("."), "month", BC_S,
            tuple(Step(n, "x") for n in names + ["Dashboard", "Copy"]),
            (), (), {}, None, "", None)
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 (j,))
    now = at(MON, "08:00")
    r = store.new_run("bc", "scheduled", names, 1, now - timedelta(hours=15))
    r.outcome = "running" if running else "succeeded"
    store.save(r)
    (st,) = job_statuses(cfg, store, FakePlatform(), now)
    return st.to_dict()


def test_listing_carries_the_configured_steps_and_marks_new_ones(tmp_path):
    d = five_then_seven(tmp_path)
    assert [s["name"] for s in d["steps"]] == [
        "CMS", "Viewed", "Daily", "Combine", "Parquet", "Dashboard", "Copy"]
    assert [s["name"] for s in d["steps"] if s["new"]] == ["Dashboard", "Copy"]
    assert d["steps_changed"] is True
    # names only: a command is expanded from the environment and stays home
    assert all(set(s) == {"name", "new"} for s in d["steps"])


def test_steps_compare_with_a_running_run_too(tmp_path):
    d = five_then_seven(tmp_path, running=True)
    assert [s["name"] for s in d["steps"] if s["new"]] == ["Dashboard", "Copy"]


def test_steps_unchanged_and_without_runs(tmp_path):
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 (job(id="a"), job(id="b")))
    now = at(MON, "08:00")
    r = store.new_run("a", "scheduled", ["s"], 1, now - timedelta(hours=1))
    r.outcome = "succeeded"
    store.save(r)
    a, b = (s.to_dict() for s in job_statuses(cfg, store, FakePlatform(), now))
    assert a["steps"] == [{"name": "s", "new": False}]
    assert a["steps_changed"] is False
    # never run: nothing to compare with, so nothing is new
    assert b["steps"] == [{"name": "s", "new": False}]
    assert b["steps_changed"] is False


def test_a_removed_step_counts_as_changed(tmp_path):
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 (job(id="a"),))
    now = at(MON, "08:00")
    r = store.new_run("a", "scheduled", ["s", "gone"], 1, now - timedelta(hours=1))
    r.outcome = "failed"
    store.save(r)
    (st,) = job_statuses(cfg, store, FakePlatform(), now)
    d = st.to_dict()
    assert d["steps"] == [{"name": "s", "new": False}]
    assert d["steps_changed"] is True


# ------------------------------------------------ typical durations

def hist(outcome, secs, steps):
    return {"run_id": "x", "outcome": outcome, "seconds": secs,
            "steps": [{"name": n, "status": st, "seconds": d} for n, st, d in steps]}


def test_duration_stats_counts_only_succeeded_runs():
    lines = [
        hist("succeeded", 100, [("Load", "ok", 40), ("Write", "ok", 60)]),
        hist("succeeded", 200, [("Load", "ok", 80), ("Write", "ok", 120)]),
        hist("failed", 5, [("Load", "failed", 5), ("Write", "not_run", None)]),
        hist("no_new_data", 1, [("Load", "not_run", None), ("Write", "not_run", None)]),
        hist("succeeded", 300, [("Load", "ok", 90), ("Extra", "ok", 210)]),
    ]
    st = duration_stats(lines)
    assert st["runs"] == 3 and st["all_runs"] == 5
    assert st["avg"] == 200 and st["longest"] == 300 and st["last"] == 300
    # steps in the order of the newest succeeded run, then older names
    assert st["steps"] == [
        {"name": "Load", "runs": 3, "avg": 70, "longest": 90},
        {"name": "Extra", "runs": 1, "avg": 210, "longest": 210},
        {"name": "Write", "runs": 2, "avg": 90, "longest": 120},
    ]


def test_duration_stats_empty():
    assert duration_stats([]) == {"runs": 0, "all_runs": 0, "avg": None,
                                  "longest": None, "last": None, "steps": []}


def test_to_dict_has_source_but_no_page_script_fields(tmp_path):
    """Page jobs are ordinary jobs now: the listing carries where a job
    came from, but no script/args split of its steps."""
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 (job(id="a"),))
    (st,) = job_statuses(cfg, store, FakePlatform(), at(MON, "08:00"))
    d = st.to_dict()
    assert d["source"] == "jobs.toml"
    assert not {"script", "args", "scripts"} & set(d)


def test_brief_run_counts_undelivered_outputs():
    from control_center.status import brief_run
    r = rec("succeeded", datetime(2026, 11, 30, 13, 40))
    r.deliveries = [{"rule": 0, "status": "failed"},
                    {"rule": 1, "status": "delivered"}]
    assert brief_run(r)["undelivered"] == 1
    r.deliveries = []
    assert brief_run(r)["undelivered"] == 0
