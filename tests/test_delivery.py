"""Recording what a run wrote, and the folders that are watched."""
import os
from datetime import datetime
from pathlib import Path

from control_center.config import Check, Job, OutputRule, Schedule, Step
from control_center.delivery import record_written, watched_folders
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


def test_time_budget(tmp_path):
    put(tmp_path / "f.txt", when=datetime(2026, 3, 2, 10))
    ticks = iter([0, 0, 31, 31, 31])
    w = record_written([tmp_path], START, tmp_path / "state",
                       monotonic=lambda: next(ticks))
    assert w.incomplete == "time"


def test_unreachable_folder_is_named(tmp_path):
    w = record_written([tmp_path / "gone"], START, tmp_path / "state")
    assert w.entries == [] and w.incomplete.startswith("unreachable:")
    assert "gone" in w.incomplete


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
                            setting_folder=tmp_path / "setf"),),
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
        (tmp_path / "target", "delivery target"),
        (tmp_path / "setf", "delivery target"),
        (tmp_path / "added", "added"),
    ]


def test_relative_post_check_is_watched_in_the_job_folder(tmp_path):
    job = Job(id="j", name="Job", cwd=tmp_path, period="day", schedule=DAILY,
              steps=(), pre=(), post=(Check("new_file", "out/*.csv"),),
              vars={}, group=None, follow_up="", remind_from_day=None)
    got = watched_folders(job, ScanResult(settings=(), paths=()))
    assert (tmp_path / "out", "post-check") in got
