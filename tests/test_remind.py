from datetime import datetime
from pathlib import Path

from control_center.config import Config, Schedule, Settings
from control_center.remind import remind, reminder_lines
from control_center.state import StateStore
from tests.fakes import FakePlatform
from tests.test_status import CPLAN_S, GED_S, HOLS, MON, at, job

NOW = at(MON, "12:00")


def make(tmp_path, jobs):
    store = StateStore(tmp_path / "state", "m", lambda pid: True)
    cfg = Config(tmp_path / "jobs.toml",
                 Settings("", Path("."), "e", Path("."), "08:30", 8790, HOLS, ""),
                 tuple(jobs))
    return cfg, store


def put(store, job_id, outcome, started, trigger="scheduled", reason="", checks=None):
    r = store.new_run(job_id, trigger, ["s"], 1, started)
    r.outcome, r.reason, r.checks = outcome, reason, checks or []
    store.save(r)


def test_reminder_lines(tmp_path):
    ged = job(id="g", name="GEDULD", period="month", schedule=GED_S, remind=5)
    cplan = job(id="c", name="CPLAN")
    other = job(id="o", name="Other", schedule=Schedule("days", "daily", None, ("06:00",)))
    cfg, store = make(tmp_path, [cplan, ged, other])
    now = at("2026-12-07", "12:00")  # Monday
    put(store, "g", "no_new_data", at("2026-12-03", "18:00"),
        checks=[{"ok": False, "kind": "input", "detail": "no new file for X"}])
    put(store, "o", "failed", at("2026-12-07", "06:00"), reason="step failed")
    lines = reminder_lines(cfg, store, now, at("2026-12-04", "00:00"))
    assert lines == [
        "CPLAN is overdue",
        "GEDULD not run this month - no new file for X",
        "Other is overdue",
        "Other: failed - step failed",
    ]


def test_weekdays_month_job_uses_month_wording(tmp_path):
    sched = Schedule("weekdays", None, None, ("18:00",), ("mon", "tue"))
    ged = job(id="g", name="GEDULD", period="month", schedule=sched,
              remind=5)
    cfg, store = make(tmp_path, [ged])
    put(store, "g", "no_new_data", at("2026-12-01", "18:00"),
        checks=[{"ok": False, "kind": "input", "detail": "no new file for X"}])
    now = at("2026-12-29", "19:00")  # past remind_from_day
    lines = reminder_lines(cfg, store, now, None)
    assert "GEDULD not run this month - no new file for X" in lines


def test_since_filters_and_none_means_all(tmp_path):
    cfg, store = make(tmp_path, [job(id="o", name="Other",
                      schedule=Schedule("days", "daily", None, ("06:00",)))])
    put(store, "o", "failed", at(MON, "06:00"), reason="r")
    put(store, "o", "interrupted", at(MON, "07:00"))
    now = at("2026-12-01", "05:00")
    assert reminder_lines(cfg, store, now, at(MON, "09:00")) == []
    all_ = reminder_lines(cfg, store, now, None)
    assert "Other: failed - r" in all_
    assert "Other: interrupted - run did not finish" in all_


def test_manual_failures_not_reminded(tmp_path):
    cfg, store = make(tmp_path, [job(id="c", name="CPLAN")])
    put(store, "c", "failed", at(MON, "08:00"), trigger="manual", reason="r")
    put(store, "c", "succeeded", at(MON, "08:05"), trigger="manual")
    assert reminder_lines(cfg, store, NOW, None) == []


def test_no_export_line(tmp_path):
    cfg, store = make(tmp_path, [job(id="c", name="CPLAN")])
    put(store, "c", "no_new_data", at(MON, "11:00"))
    # today, after the last attempt: neutral state, mentioned once
    assert reminder_lines(cfg, store, NOW, None) == [
        "CPLAN: no export arrived on 30.11."]
    # today but before the last attempt: not yet
    assert reminder_lines(cfg, store, at(MON, "10:00"), None) == []
    # next day: past day, still mentioned unless since is later
    tue = at("2026-12-01", "08:30")
    assert reminder_lines(cfg, store, tue, at(MON, "00:00")) == [
        "CPLAN: no export arrived on 30.11."]
    assert reminder_lines(cfg, store, tue, at(MON, "12:00")) == []
    # a success that day suppresses it
    put(store, "c", "succeeded", at(MON, "11:30"), trigger="manual")
    assert reminder_lines(cfg, store, tue, at(MON, "00:00")) == []


def test_remind_notifies_once_and_updates_marker(tmp_path):
    cfg, store = make(tmp_path, [job(id="c", name="CPLAN")])
    plat = FakePlatform()
    lines = remind(cfg, store, plat, NOW)
    assert lines == ["CPLAN is overdue"]
    assert plat.notifications == [("Control Center", "CPLAN is overdue")]
    assert store.last_remind() == NOW


def test_remind_empty_sends_nothing(tmp_path):
    cfg, store = make(tmp_path, [job(id="c", name="CPLAN")])
    plat = FakePlatform()
    assert remind(cfg, store, plat, at(MON, "07:00")) == []
    assert plat.notifications == []
    assert store.last_remind() == at(MON, "07:00")


def test_corrected_november_run_keeps_december_reminder(tmp_path):
    from control_center.config import Check
    rx = "GEDULD_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})"
    ged = job(id="g", name="GEDULD", period="month", schedule=GED_S, remind=5,
              pre=(Check("new_file", "in/*.xlsx", "input", rx),))
    cfg, store = make(tmp_path, [ged])
    r = store.new_run("g", "scheduled", ["s"], 1, at("2026-12-02", "18:00"))
    r.outcome, r.periods = "succeeded", ["2026-11"]
    store.save(r)
    lines = reminder_lines(cfg, store, at("2026-12-06", "10:00"), None)
    assert len(lines) == 1
    assert lines[0].startswith("GEDULD not run this month")


def test_ui_error_adds_reminder_line(tmp_path):
    from dataclasses import replace
    cfg, store = make(tmp_path, [])
    cfg = replace(cfg, ui_error="jobs.ui.toml: invalid TOML")
    lines = reminder_lines(cfg, store, NOW, None)
    assert lines == ["Jobs added in the page are not loaded: "
                     "jobs.ui.toml: invalid TOML"]
