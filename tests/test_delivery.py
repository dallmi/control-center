"""Recording what a run wrote, and the folders that are watched."""
import os
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from control_center.config import (
    Check, Config, Job, OutputRule, Schedule, Settings, Step,
)
from control_center.delivery import (
    Written, copy_into, deliver, later_step_reads, plan_settings,
    propose_setting_folder, record_written, redeliver, setting_value,
    watched_folders,
)
from control_center.outputs import rule_key
from control_center.state import StateStore
from tests.fakes import FakePlatform
from control_center.script_scan import PathLiteral, ScanResult, Setting

START = datetime(2026, 3, 2, 9, 0, 0)
DAILY = Schedule("days", "daily", None, ("08:00",))


def put(path, text="x", when=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if when is not None:
        ts = when.timestamp()
        os.utime(path, (ts, ts))


def names(w):
    return sorted(Path(e["path"]).name for e in w.entries)


def test_records_only_files_changed_since_start(tmp_path):
    put(tmp_path / "old.csv", when=datetime(2026, 3, 1, 8, 0, 0))
    put(tmp_path / "new.csv", "abc", when=datetime(2026, 3, 2, 9, 0, 0))
    w = record_written([tmp_path], START, tmp_path / "state")
    assert names(w) == ["new.csv"]
    e = w.entries[0]
    assert e["size"] == 3 and e["mtime"] == "2026-03-02T09:00:00"
    assert w.incomplete is None


def test_depth_and_cap(tmp_path):
    put(tmp_path / "a" / "b" / "c.txt", when=datetime(2026, 3, 2, 10))
    assert names(record_written([tmp_path], START, tmp_path / "s", depth=1)) == []
    assert names(record_written([tmp_path], START, tmp_path / "s", depth=3)) == ["c.txt"]
    for i in range(5):
        put(tmp_path / f"f{i}.txt", when=datetime(2026, 3, 2, 10))
    w = record_written([tmp_path], START, tmp_path / "s", cap=2)
    assert len(w.entries) == 2 and w.incomplete == "cap"


def test_roots_are_walked_one_after_another(tmp_path):
    """The job's own folders come first: a full scan of them is not cut off
    by a big folder listed later (the cap, or the time, runs out there)."""
    own, later = tmp_path / "own", tmp_path / "later"
    put(own / "a" / "b" / "deep.csv", when=datetime(2026, 3, 2, 10))
    for i in range(3):
        put(later / f"f{i}.csv", when=datetime(2026, 3, 2, 10))
    w = record_written([own, later], START, tmp_path / "state", cap=1)
    assert names(w) == ["deep.csv"] and w.incomplete == "cap"


def test_time_budget(tmp_path):
    put(tmp_path / "f.txt", when=datetime(2026, 3, 2, 10))
    ticks = iter([0, 0, 31, 31, 31])
    w = record_written([tmp_path], START, tmp_path / "state",
                       monotonic=lambda: next(ticks))
    assert w.incomplete == "time"


def test_unreachable_folder_is_named(tmp_path):
    gone = tmp_path / "gone" / "deeper"  # its parent is absent too
    w = record_written([gone], START, tmp_path / "state")
    assert w.entries == [] and w.incomplete.startswith("unreachable:")
    assert "gone" in w.incomplete
    assert w.unreachable == [str(gone)]


def test_missing_root_with_existing_parent_is_no_blind_spot(tmp_path):
    put(tmp_path / "new.csv", when=datetime(2026, 3, 2, 10))
    w = record_written([tmp_path, tmp_path / "not-yet"], START,
                       tmp_path / "state")
    assert names(w) == ["new.csv"]
    assert w.incomplete is None and w.unreachable == []


def test_state_folder_is_never_listed(tmp_path):
    put(tmp_path / "state" / "runs" / "r.json", when=datetime(2026, 3, 2, 10))
    put(tmp_path / "keep.txt", when=datetime(2026, 3, 2, 10))
    w = record_written([tmp_path, tmp_path / "state"], START, tmp_path / "state")
    assert names(w) == ["keep.txt"]


def test_watched_folders_origins(tmp_path):
    job = Job(
        id="j", name="Job", cwd=tmp_path / "job", period="day", schedule=DAILY,
        steps=(Step("s", "run.py", cwd=tmp_path / "step"),),
        pre=(), post=(Check("new_file", str(tmp_path / "post") + "/*.csv"),),
        vars={}, group=None, follow_up="", remind_from_day=None,
        outputs=(OutputRule(source="out/*.csv", kind="file",
                            deliver_to=tmp_path / "target",
                            how="env:OUT_DIR",
                            setting_folder=tmp_path / "setf"),
                 OutputRule(source="out/c.csv", kind="file",
                            deliver_to=tmp_path / "copies")),
        watch=(tmp_path / "added", tmp_path / "JOB"))
    scan = ScanResult(
        settings=(Setting("env:OUT_DIR", "OUT_DIR", "/data/out", "a.py", 1, True, 0),
                  Setting("env:NOPE", "NOPE", "/data/no", "a.py", 2, False, 0),
                  Setting("env:REL", "REL", "out", "a.py", 3, True, 0)),
        paths=(PathLiteral("/data/written", "a.py", 5, 0),))
    got = watched_folders(job, scan)
    assert got == [
        (tmp_path / "job", "job folder"),
        (tmp_path / "step", "step folder"),
        (tmp_path / "post", "post-check"),
        (Path("/data/out"), "setting default"),
        (Path("/data/written"), "written in a.py"),
        (tmp_path / "setf", "setting folder"),
        (tmp_path / "added", "added"),
    ]
    # a run watches the target it set the setting to; a copy rule's
    # target never (it only grows with each delivery)
    run_target = tmp_path / "target" / "2026_03"
    got = watched_folders(job, scan, {0: run_target})
    assert (run_target, "delivery target") in got
    assert got.index((tmp_path / "setf", "setting folder")) \
        < got.index((run_target, "delivery target"))
    assert all(f not in (tmp_path / "target", tmp_path / "copies")
               for f, _ in got)


def test_relative_post_check_is_watched_in_the_job_folder(tmp_path):
    job = Job(id="j", name="Job", cwd=tmp_path, period="day", schedule=DAILY,
              steps=(), pre=(), post=(Check("new_file", "out/*.csv"),),
              vars={}, group=None, follow_up="", remind_from_day=None)
    got = watched_folders(job, ScanResult(settings=(), paths=()))
    assert (tmp_path / "out", "post-check") in got


# ------------------------------------------------------------ delivery

RUN = datetime(2027, 1, 15, 9, 30, 0)


def job_with(tmp_path, *rules, steps=()):
    return Job(id="j", name="Job", cwd=tmp_path, period="day", schedule=DAILY,
               steps=tuple(steps), pre=(), post=(), vars={}, group=None,
               follow_up="", remind_from_day=None, outputs=tuple(rules))


def wrote(*paths):
    return Written([{"path": str(p), "size": p.stat().st_size,
                     "mtime": "2027-01-15T09:31:00"} for p in paths])


def no_beat():
    pass


def test_copy_rule_delivers_newest_only(tmp_path):
    target = tmp_path / "T"
    put(target / "other.csv", "keep")
    rule = OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                      deliver_to=target)
    job = job_with(tmp_path, rule)
    src = tmp_path / "out" / "a.csv"
    put(src, "first")
    d = deliver(job, wrote(src), RUN, plan_settings(job, RUN), no_beat)
    assert d.items == [{"rule": 0, "status": "delivered",
                        "target": str(target), "files": 1, "reason": "",
                        "key": rule_key(rule)}]
    put(src, "second")
    deliver(job, wrote(src), RUN, plan_settings(job, RUN), no_beat)
    assert (target / "a.csv").read_text() == "second"
    assert (target / "other.csv").read_text() == "keep"
    assert sorted(p.name for p in target.iterdir()) == ["a.csv", "other.csv"]


def test_copy_rule_only_delivers_files_this_run_wrote(tmp_path):
    rule = OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                      deliver_to=tmp_path / "T")
    (tmp_path / "T").mkdir()
    put(tmp_path / "out" / "a.csv")
    other = tmp_path / "out" / "b.csv"
    put(other)
    job = job_with(tmp_path, rule)
    d = deliver(job, wrote(other), RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "not_produced"
    assert d.items[0]["files"] == 0
    assert d.missing_required == []
    assert list((tmp_path / "T").iterdir()) == []


def test_history_goes_to_dated_subfolder(tmp_path):
    (tmp_path / "T").mkdir()
    rule = OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                      deliver_to=tmp_path / "T", versions="history",
                      subfolder="{YYYY}_{MM}", shift=1, shift_unit="month")
    src = tmp_path / "out" / "a.csv"
    put(src, "data")
    job = job_with(tmp_path, rule)
    d = deliver(job, wrote(src), RUN, plan_settings(job, RUN), no_beat)
    assert (tmp_path / "T" / "2027_02" / "a.csv").read_text() == "data"
    assert d.items[0]["target"] == str(tmp_path / "T" / "2027_02")


def test_folder_rule_keeps_relative_paths_and_source_date(tmp_path):
    (tmp_path / "T").mkdir()
    rule = OutputRule(source=str(tmp_path / "rep" / "<date>"), kind="folder",
                      deliver_to=tmp_path / "T", versions="history",
                      subfolder="{YYYY}", date="source")
    a = tmp_path / "rep" / "2026_12" / "sub" / "x.csv"
    put(a, "x")
    job = job_with(tmp_path, rule)
    d = deliver(job, wrote(a), RUN, plan_settings(job, RUN), no_beat)
    assert (tmp_path / "T" / "2026" / "sub" / "x.csv").read_text() == "x"
    assert d.items[0]["status"] == "delivered"


def raise_permission_error(src, dst):
    raise PermissionError(13, "The process cannot access the file", str(dst))


def test_copy_into_locked_target_keeps_old_file(tmp_path, monkeypatch):
    target = tmp_path / "T"
    put(target / "a.csv", "old")
    src = tmp_path / "out" / "a.csv"
    put(src, "new")
    rule = OutputRule(source=str(src), kind="file", deliver_to=target)
    job = job_with(tmp_path, rule)
    monkeypatch.setattr(os, "replace", raise_permission_error)
    d = deliver(job, wrote(src), RUN, plan_settings(job, RUN), no_beat)
    item = d.items[0]
    assert item["status"] == "failed"
    assert str(target / "a.csv") in item["reason"]
    assert "cannot access" in item["reason"]
    assert (target / "a.csv").read_text() == "old"
    assert list(tmp_path.rglob("*.cc-tmp")) == []


def test_missing_source_is_named_as_such(tmp_path):
    # Deliver again after the source was moved or deleted: the reason must
    # point at the source, not suggest the target cannot be written.
    target = tmp_path / "T"
    target.mkdir()
    src = tmp_path / "out" / "a.csv"
    put(src, "new")
    rule = OutputRule(source=str(src), kind="file", deliver_to=target)
    job = job_with(tmp_path, rule)
    w = wrote(src)
    src.unlink()
    item = deliver(job, w, RUN, plan_settings(job, RUN), no_beat).items[0]
    assert item["status"] == "failed"
    assert item["reason"] == f"source file no longer exists: {src}"
    assert list(tmp_path.rglob("*.cc-tmp")) == []


def test_copy_into_removes_temp_file_on_error_and_reraises(tmp_path):
    src = tmp_path / "a.csv"
    put(src, "abc")

    def broken_beat():
        raise OSError("network gone")

    with pytest.raises(OSError, match="network gone"):
        copy_into(src, tmp_path / "T", Path("a.csv"), broken_beat)
    assert list((tmp_path / "T").iterdir()) == []


def test_one_failed_copy_fails_the_item_and_keeps_the_others(tmp_path,
                                                            monkeypatch):
    target = tmp_path / "T"
    target.mkdir()
    a, b = tmp_path / "out" / "a.csv", tmp_path / "out" / "b.csv"
    put(a, "a")
    put(b, "b")
    rule = OutputRule(source=str(tmp_path / "out"), kind="folder",
                      deliver_to=target)
    job = job_with(tmp_path, rule)
    real = os.replace

    def lock_b(src, dst):
        if Path(dst).name == "b.csv":
            raise PermissionError(13, "locked", str(dst))
        real(src, dst)

    monkeypatch.setattr(os, "replace", lock_b)
    d = deliver(job, wrote(a, b), RUN, plan_settings(job, RUN), no_beat)
    item = d.items[0]
    assert item["status"] == "failed" and item["files"] == 1
    assert str(target / "b.csv") in item["reason"]
    assert (target / "a.csv").read_text() == "a"
    assert not (target / "b.csv").exists()


def test_missing_deliver_to_is_failed_not_created(tmp_path):
    src = tmp_path / "out" / "a.csv"
    put(src)
    target = tmp_path / "gone" / "T"
    rule = OutputRule(source=str(src), kind="file", deliver_to=target,
                      versions="history", subfolder="{YYYY}")
    job = job_with(tmp_path, rule)
    d = deliver(job, wrote(src), RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "failed"
    assert d.items[0]["reason"] == f"delivery folder missing: {target}"
    assert not (tmp_path / "gone").exists()


def test_long_copy_beats(tmp_path):
    src = tmp_path / "big.bin"
    src.write_bytes(b"x" * (3 * 1024 * 1024))
    beats = []
    (tmp_path / "T").mkdir()
    copy_into(src, tmp_path / "T", Path("sub") / "big.bin",
              lambda: beats.append(1))
    assert len(beats) >= 3
    assert (tmp_path / "T" / "sub" / "big.bin").stat().st_size == 3 * 1024 * 1024
    assert list(tmp_path.rglob("*.cc-tmp")) == []


def test_plan_settings_env_option_and_dated_folder(tmp_path):
    (tmp_path / "T").mkdir()
    rules = (
        OutputRule(source=str(tmp_path / "old"), kind="folder",
                   deliver_to=tmp_path / "T", versions="history",
                   subfolder="{YYYY}_{MM}", how="env:OUT_DIR",
                   setting_folder=tmp_path / "old"),
        OutputRule(source=str(tmp_path / "o2"), kind="folder",
                   deliver_to=tmp_path / "T2", how="option:Write:--out",
                   setting_folder=tmp_path / "o2"),
        OutputRule(source=str(tmp_path / "a.csv"), kind="file",
                   deliver_to=tmp_path / "T3"),
    )
    job = job_with(tmp_path, *rules,
                   steps=[Step("Load", "load.py"),
                          Step("Write", 'write.py --out "x" -v')])
    plan = plan_settings(job, RUN)
    assert plan.env == {"OUT_DIR": str(tmp_path / "T" / "2027_01")}
    assert plan.cmds == {1: f'write.py --out "{tmp_path / "T2"}" -v'}
    assert plan.targets == {0: tmp_path / "T" / "2027_01", 1: tmp_path / "T2"}
    assert plan.missing == [str(tmp_path / "T2")]
    assert (tmp_path / "T" / "2027_01").is_dir()
    assert not (tmp_path / "T2").exists() and not (tmp_path / "T3").exists()


def test_setting_rule_written_under_target_is_delivered(tmp_path):
    target = tmp_path / "T"
    target.mkdir()
    rule = OutputRule(source=str(tmp_path / "old"), kind="folder",
                      deliver_to=target, how="env:OUT_DIR",
                      setting_folder=tmp_path / "old", required=True)
    job = job_with(tmp_path, rule)
    f = target / "R" / "x.csv"
    put(f)
    d = deliver(job, wrote(f), RUN, plan_settings(job, RUN), no_beat)
    assert d.items == [{"rule": 0, "status": "delivered",
                        "target": str(target), "files": 1, "reason": "",
                        "key": rule_key(rule)}]
    assert d.missing_required == []


def test_setting_rule_compares_paths_case_insensitively(tmp_path):
    target = tmp_path / "T"
    target.mkdir()
    rule = OutputRule(source=str(tmp_path / "OLD"), kind="folder",
                      deliver_to=target, how="env:OUT_DIR",
                      setting_folder=tmp_path / "OLD")
    job = job_with(tmp_path, rule)
    f = tmp_path / "old" / "R" / "x.csv"
    put(f, "x")
    d = deliver(job, wrote(f), RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "copied_instead"
    assert d.items[0]["reason"] == "setting had no effect - copied instead"
    assert (target / "R" / "x.csv").read_text() == "x"


def test_required_rule_with_nothing_is_reported(tmp_path):
    (tmp_path / "T").mkdir()
    rule = OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                      deliver_to=tmp_path / "T", required=True)
    job = job_with(tmp_path, rule)
    d = deliver(job, Written([]), RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "not_produced"
    assert d.missing_required == [str(tmp_path / "out" / "a.csv")]


def test_copied_instead_never_creates_a_missing_deliver_to(tmp_path):
    target = tmp_path / "gone"
    rule = OutputRule(source=str(tmp_path / "old"), kind="folder",
                      deliver_to=target, how="env:OUT_DIR",
                      setting_folder=tmp_path / "old")
    job = job_with(tmp_path, rule)
    f = tmp_path / "old" / "R" / "x.csv"
    put(f)
    d = deliver(job, wrote(f), RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "failed"
    assert d.items[0]["reason"] == f"delivery folder missing: {target}"
    assert not target.exists()


def test_unreadable_deliver_to_counts_as_missing(tmp_path, monkeypatch):
    rule = OutputRule(source=str(tmp_path / "old"), kind="folder",
                      deliver_to=tmp_path / "T", how="env:OUT_DIR",
                      setting_folder=tmp_path / "old")
    real = Path.is_dir

    def denied(self):
        if self == tmp_path / "T":
            raise PermissionError(13, "denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "is_dir", denied)
    plan = plan_settings(job_with(tmp_path, rule), RUN)
    assert plan.missing == [str(tmp_path / "T")]


def test_ignored_redirect_below_the_target_is_noticed(tmp_path):
    target = tmp_path / "Out"
    default = target / "Default"
    default.mkdir(parents=True)
    rule = OutputRule(source=str(default), kind="folder", deliver_to=target,
                      how="env:OUT_DIR", setting_folder=default)
    job = job_with(tmp_path, rule)
    f = default / "x.csv"
    put(f, "x")
    d = deliver(job, wrote(f), RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "copied_instead"
    assert (target / "x.csv").read_text() == "x"


def test_target_below_the_setting_folder_is_delivered(tmp_path):
    old = tmp_path / "Old"
    target = old / "Pub"
    target.mkdir(parents=True)
    rule = OutputRule(source=str(old), kind="folder", deliver_to=target,
                      how="env:OUT_DIR", setting_folder=old)
    job = job_with(tmp_path, rule)
    f = target / "x.csv"
    put(f, "x")
    d = deliver(job, wrote(f), RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "delivered"


def test_incomplete_recording_never_counts_as_not_produced(tmp_path):
    (tmp_path / "T").mkdir()
    rules = (OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                        deliver_to=tmp_path / "T", required=True),
             OutputRule(source=str(tmp_path / "out" / "b.csv"), kind="file",
                        deliver_to=tmp_path / "T"))
    job = job_with(tmp_path, *rules)
    b = tmp_path / "out" / "b.csv"
    put(b, "b")
    w = wrote(b)
    w.incomplete = "cap"
    d = deliver(job, w, RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "failed"
    assert d.items[0]["reason"] == "could not record what the run wrote (cap)"
    assert d.items[1]["status"] == "delivered"  # matched files still go
    assert d.missing_required == []


def test_unreachable_folder_unrelated_to_the_rule_is_not_produced(tmp_path):
    (tmp_path / "T").mkdir()
    source = str(tmp_path / "out" / "a.csv")
    rule = OutputRule(source=source, kind="file", deliver_to=tmp_path / "T",
                      required=True)
    job = job_with(tmp_path, rule)
    w = Written([], "unreachable: Q:/Elsewhere", ["Q:/Elsewhere"])
    d = deliver(job, w, RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "not_produced"
    assert d.missing_required == [source]


@pytest.mark.parametrize("source, kind, blind", [
    ("rep/<date>/a.csv", "file", "rep"),           # folder before the marker
    ("rep/a_<date>.csv", "file", "REP"),           # marker in the file name
    ("rep/a.csv", "file", "rep/a.csv/.."),         # no marker: the file's folder
    ("rep/a.csv", "file", "."),                    # unreachable above the rule
    ("rep/<date>", "folder", "rep/2027_01/sub"),   # unreachable below the rule
    ("rep/out", "folder", "rep/out"),
])
def test_unreachable_folder_overlapping_the_rule_softens_it(tmp_path, source,
                                                           kind, blind):
    (tmp_path / "T").mkdir()
    rule = OutputRule(source=str(tmp_path / source), kind=kind,
                      deliver_to=tmp_path / "T", required=True)
    job = job_with(tmp_path, rule)
    folder = os.path.normpath(str(tmp_path / blind))
    w = Written([], f"unreachable: {folder}", [folder])
    d = deliver(job, w, RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "failed"
    assert d.items[0]["reason"] == \
        f"could not record what the run wrote (unreachable: {folder})"
    assert d.missing_required == []


@pytest.mark.parametrize("which", ["setting", "target"])
def test_unreachable_setting_or_target_softens_a_setting_rule(tmp_path, which):
    (tmp_path / "T").mkdir()
    rule = OutputRule(source=str(tmp_path / "old"), kind="folder",
                      deliver_to=tmp_path / "T", how="env:OUT_DIR",
                      setting_folder=tmp_path / "old", required=True)
    job = job_with(tmp_path, rule)
    folder = str(tmp_path / ("old" if which == "setting" else "T"))
    w = Written([], f"unreachable: {folder}", [folder])
    d = deliver(job, w, RUN, plan_settings(job, RUN), no_beat)
    assert d.items[0]["status"] == "failed"
    assert d.missing_required == []


# -- deliver again ------------------------------------------------------

def _redeliver_env(tmp_path, job, written):
    settings = Settings(
        projects=str(tmp_path), conda_root=Path("X:/conda"),
        conda_env="Analytics", conda_python=Path("X:/conda/python.exe"),
        remind_at="08:30", port=8790, holidays=frozenset(), onedrive="")
    cfg = Config(tmp_path / "jobs.toml", settings, (job,))
    plat = FakePlatform()
    store = StateStore(tmp_path / "state", "m1", plat.pid_alive)
    rec = store.new_run("j", "manual", [], 1, RUN)
    store.write_written("j", rec.run_id, written)
    return cfg, store, plat, rec


def test_redeliver_retries_only_failed_items(tmp_path):
    src_a, src_b = tmp_path / "out" / "a.csv", tmp_path / "out" / "b.csv"
    put(src_a, "A")
    put(src_b, "B")
    target_a, target_b = tmp_path / "TA", tmp_path / "TB"
    target_a.mkdir()  # TB is missing: the second rule failed
    job = job_with(
        tmp_path,
        OutputRule(source=str(src_a), kind="file", deliver_to=target_a),
        OutputRule(source=str(src_b), kind="file", deliver_to=target_b))
    cfg, store, plat, rec = _redeliver_env(tmp_path, job, wrote(src_a, src_b))
    rec.started = RUN
    rec.outcome = "succeeded"
    first = deliver(job, wrote(src_a, src_b), RUN, plan_settings(job, RUN),
                    no_beat)
    rec.deliveries = first.items
    store.save(rec)
    assert [d["status"] for d in rec.deliveries] == ["delivered", "failed"]
    (target_a / "a.csv").write_text("kept by the owner")  # must not be copied again
    target_b.mkdir()

    out = redeliver(cfg, "j", rec.run_id, store, plat)

    assert [d["status"] for d in out.deliveries] == ["delivered", "delivered"]
    assert [d["rule"] for d in out.deliveries] == [0, 1]
    assert (target_b / "b.csv").read_text() == "B"
    assert (target_a / "a.csv").read_text() == "kept by the owner"
    saved = store.get("j", rec.run_id, RUN)
    assert [d["status"] for d in saved.deliveries] == ["delivered"] * 2
    assert saved.outcome == "succeeded"
    assert plat.notifications == []
    assert os.listdir(tmp_path / "state" / "locks") == []


def test_redeliver_still_failing_notifies(tmp_path):
    src = tmp_path / "out" / "a.csv"
    put(src)
    target = tmp_path / "gone"
    job = job_with(tmp_path, OutputRule(source=str(src), kind="file",
                                        deliver_to=target))
    cfg, store, plat, rec = _redeliver_env(tmp_path, job, wrote(src))
    rec.started = RUN
    rec.deliveries = deliver(job, wrote(src), RUN, plan_settings(job, RUN),
                             no_beat).items
    store.save(rec)
    out = redeliver(cfg, "j", rec.run_id, store, plat)
    assert out.deliveries[0]["status"] == "failed"
    assert plat.notifications == [
        ("Job: output not delivered", f"delivery folder missing: {target}")]


def test_redeliver_without_written_list_changes_nothing(tmp_path):
    src = tmp_path / "out" / "a.csv"
    put(src)
    job = job_with(tmp_path, OutputRule(source=str(src), kind="file",
                                        deliver_to=tmp_path / "gone"))
    cfg, store, plat, rec = _redeliver_env(tmp_path, job, wrote(src))
    rec.started = RUN
    rec.deliveries = deliver(job, wrote(src), RUN, plan_settings(job, RUN),
                             no_beat).items
    store.save(rec)
    (tmp_path / "state" / "written" / "j" / f"{rec.run_id}.json").unlink()
    (tmp_path / "gone").mkdir()
    out = redeliver(cfg, "j", rec.run_id, store, plat)
    assert out.deliveries == rec.deliveries
    assert not (tmp_path / "gone" / "a.csv").exists()


def test_redeliver_busy_lock_returns_none(tmp_path):
    src = tmp_path / "out" / "a.csv"
    put(src)
    job = job_with(tmp_path, OutputRule(source=str(src), kind="file",
                                        deliver_to=tmp_path / "gone"))
    cfg, store, plat, rec = _redeliver_env(tmp_path, job, wrote(src))
    rec.started = RUN
    rec.deliveries = [{"rule": 0, "status": "failed", "target": "x",
                       "files": 0, "reason": "r",
                       "key": rule_key(job.outputs[0])}]
    store.save(rec)
    held = store.acquire("j", 1, RUN)
    assert held is not None
    assert redeliver(cfg, "j", rec.run_id, store, plat) is None
    assert plat.notifications == []


def test_redeliver_matches_items_to_rules_by_key(tmp_path):
    """A removed rule takes no other rule's failed item with it, and a
    rule that moved up is delivered again under its new number."""
    src_a, src_b = tmp_path / "out" / "a.csv", tmp_path / "out" / "b.csv"
    put(src_a, "A")
    put(src_b, "B")
    target_a, target_b = tmp_path / "TA", tmp_path / "TB"  # both missing
    rule_a = OutputRule(source=str(src_a), kind="file", deliver_to=target_a)
    rule_b = OutputRule(source=str(src_b), kind="file", deliver_to=target_b)
    job = job_with(tmp_path, rule_a, rule_b)
    cfg, store, plat, rec = _redeliver_env(tmp_path, job, wrote(src_a, src_b))
    rec.started = RUN
    rec.deliveries = deliver(job, wrote(src_a, src_b), RUN,
                             plan_settings(job, RUN), no_beat).items
    store.save(rec)
    assert [d["status"] for d in rec.deliveries] == ["failed", "failed"]
    target_a.mkdir()
    target_b.mkdir()
    # rule a is removed: b is output 1 now
    cfg = replace(cfg, jobs=(replace(job, outputs=(rule_b,)),))

    out = redeliver(cfg, "j", rec.run_id, store, plat)

    assert not (target_a / "a.csv").exists()  # the removed rule is not run
    assert (target_b / "b.csv").read_text() == "B"
    by_key = {d["key"]: d for d in out.deliveries}
    assert by_key[rule_key(rule_b)]["status"] == "delivered"
    assert by_key[rule_key(rule_b)]["rule"] == 0
    assert by_key[rule_key(rule_a)]["status"] == "failed"  # left as it was


def test_redeliver_ignores_items_without_a_current_rule(tmp_path):
    src = tmp_path / "out" / "a.csv"
    put(src)
    target = tmp_path / "T"
    rule = OutputRule(source=str(src), kind="file", deliver_to=target)
    other = OutputRule(source=str(tmp_path / "out" / "z.csv"), kind="file",
                       deliver_to=target)
    job = job_with(tmp_path, rule)
    cfg, store, plat, rec = _redeliver_env(tmp_path, job, wrote(src))
    rec.started = RUN
    rec.deliveries = deliver(job, wrote(src), RUN, plan_settings(job, RUN),
                             no_beat).items
    rec.deliveries.append({"rule": 1, "status": "failed", "target": "x",
                           "files": 0, "reason": "legacy"})  # no key
    store.save(rec)
    target.mkdir()
    cfg = replace(cfg, jobs=(replace(job, outputs=(other,)),))
    out = redeliver(cfg, "j", rec.run_id, store, plat)
    assert not (target / "a.csv").exists()
    assert not (target / "z.csv").exists()
    assert [d["status"] for d in out.deliveries] == ["failed", "failed"]
    assert plat.notifications == []


# --------------------------------------------- setting folder and readers

def _w(*paths):
    return Written([{"path": str(p), "size": 1, "mtime": "x"} for p in paths])


def test_propose_setting_folder_climbs_dates_then_to_siblings(tmp_path):
    a = tmp_path / "_Reports" / "A" / "2027_02" / "a.csv"
    b = tmp_path / "_Reports" / "B" / "2027_02" / "b.csv"
    c = tmp_path / "csv" / "c.csv"
    # the run also wrote elsewhere in the job folder: that does not pull
    # the proposal up to the job folder
    assert propose_setting_folder(_w(a, b, c), str(a), "file", tmp_path) \
        == tmp_path / "_Reports"
    # alone, the dated folder's parent
    assert propose_setting_folder(_w(a, c), str(a), "file", tmp_path) \
        == tmp_path / "_Reports" / "A"
    # the source as a saved rule holds it
    gen = str(tmp_path / "_Reports" / "A" / "<date>" / "a.csv")
    assert propose_setting_folder(_w(a, b), gen, "file", tmp_path) \
        == tmp_path / "_Reports"
    x = tmp_path / "out" / "x.csv"
    assert propose_setting_folder(_w(x), str(x), "file", tmp_path) \
        == tmp_path / "out"
    # a folder output starts at the folder itself
    assert propose_setting_folder(_w(x), str(tmp_path / "out"), "folder",
                                  tmp_path) == tmp_path / "out"


def _prop(source, *others, found_in=r"D:\Tools"):
    w = Written([{"path": x, "size": 1, "mtime": "x"}
                 for x in (source,) + others])
    return str(propose_setting_folder(w, source, "file", Path(found_in)))


def test_propose_setting_folder_climbs_only_for_siblings_of_the_same_shape():
    a = r"D:\Tools\_Reports\A\2027_02\a.csv"
    b = r"D:\Tools\_Reports\B\2027_02\b.csv"
    assert _prop(a, b) == r"D:\Tools\_Reports"
    # no date climbed: no extra level, whatever else was written
    x = r"D:\Tools\out\x.csv"
    assert _prop(x, r"D:\Tools\log\run.log") == r"D:\Tools\out"
    assert _prop(x, r"D:\Tools\__pycache__\m.pyc") == r"D:\Tools\out"
    # a date climbed, but the sibling has another shape
    assert _prop(r"D:\Tools\out\2027_02\x.csv",
                 r"D:\Tools\log\run.log") == r"D:\Tools\out"
    c = r"D:\Tools\csv\c.csv"
    assert _prop(c, a, b) == r"D:\Tools\csv"
    # sibling of the right depth but without the date
    assert _prop(a, r"D:\Tools\_Reports\B\notes.txt") \
        == r"D:\Tools\_Reports\A"


def test_propose_setting_folder_stays_at_or_below_the_watched_folder(
        tmp_path):
    a = tmp_path / "_Reports" / "A" / "2027_02" / "a.csv"
    b = tmp_path / "_Reports" / "B" / "2027_02" / "b.csv"
    watched = tmp_path / "_Reports" / "A"
    assert propose_setting_folder(_w(a, b), str(a), "file", watched) \
        == watched
    top = tmp_path / "2027" / "a.csv"  # dates climb no higher either
    assert propose_setting_folder(_w(top), str(top), "file", tmp_path) \
        == tmp_path


def test_propose_setting_folder_ignores_letter_case():
    w = Written([
        {"path": r"D:\Tools\Out\A\2027_02\a.csv", "size": 1, "mtime": "x"},
        {"path": r"d:\tools\out\B\2027_02\b.csv", "size": 1, "mtime": "x"}])
    assert str(propose_setting_folder(
        w, r"D:\Tools\Out\A\2027_02\a.csv", "file", Path(r"D:\Tools"))) \
        == r"D:\Tools\Out"


def test_setting_value_reads_a_relative_value_in_the_step_folder(tmp_path):
    job = replace(job_with(tmp_path, steps=(
        Step("a", "a.py"), Step("b", "b.py", cwd=tmp_path / "sub"))),
        vars={"VAR_DIR": "from-var"})
    rel = Setting("env:OUT", "OUT", "output", "a.py", 1, True, 0)
    assert setting_value(job, rel) == str(tmp_path / "output")
    assert setting_value(job, replace(rel, step=1)) == str(
        tmp_path / "sub" / "output")
    assert setting_value(job, replace(rel, default=r"D:\T")) == r"D:\T"
    assert setting_value(job, replace(rel, default=None)) is None
    var = Setting("env:VAR_DIR", "VAR_DIR", r"D:\T", "a.py", 1, True, 0)
    assert setting_value(job, var) == str(tmp_path / "from-var")
    opt = Setting("option:a:--out", "--out", "./o", "a.py", 1, True, 0)
    assert setting_value(job, opt) == str(tmp_path / "o")


def test_later_step_reads_counts_only_later_steps_at_or_below():
    scan = ScanResult((), (PathLiteral(r"D:\Tools\Reports\Sub", "a.py", 3, 1),
                           PathLiteral(r"D:\Tools\Reports", "b.py", 4, 0)))
    job = job_with(Path("."))
    assert later_step_reads(job, scan, 0, Path(r"d:\tools\reports"))
    assert not later_step_reads(job, scan, 1, Path(r"D:\Tools\Reports"))
    assert not later_step_reads(job, scan, 0, Path(r"D:\Tools\Reports\Sub\X"))
    assert not later_step_reads(job, scan, 0, Path(r"D:\Tools\Other"))
