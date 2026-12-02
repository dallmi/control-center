import os
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from control_center import runner, state
from control_center.checks import content_hash, fingerprint
from control_center.config import (
    Check, Config, Job, OutputRule, Schedule, Settings, Step,
)
from control_center.outputs import rule_key
from control_center.runner import run_job
from control_center.state import StateStore
from tests.fakes import FakePlatform

DAILY = Schedule("days", "daily", None, ("08:00",))


def py(code: str) -> str:
    """Command line that runs `code` with this interpreter."""
    if os.name == "nt":
        return subprocess.list2cmdline([sys.executable, "-c", code])
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def make_job(tmp_path, steps, *, id="j", name="Job", pre=(), post=(),
             schedule=DAILY, period="day", group=None) -> Job:
    return Job(id=id, name=name, cwd=tmp_path, period=period,
               schedule=schedule, steps=tuple(steps), pre=tuple(pre),
               post=tuple(post), vars={"CC_TEST_VAR": "hello"}, group=group,
               follow_up="", remind_from_day=None)


def make_cfg(tmp_path, *jobs) -> Config:
    settings = Settings(
        projects=str(tmp_path), conda_root=Path("X:/conda"),
        conda_env="Analytics", conda_python=Path("X:/conda/python.exe"),
        remind_at="08:30", port=8790, holidays=frozenset(), onedrive="")
    return Config(tmp_path / "jobs.toml", settings, tuple(jobs))


@pytest.fixture
def env(tmp_path):
    plat = FakePlatform()
    store = StateStore(tmp_path / "state", "m1", plat.pid_alive)
    return store, plat


def run(cfg, job_id, trigger, store, plat, **kw):
    kw.setdefault("poll_seconds", 0.05)
    return run_job(cfg, job_id, trigger, store, plat,
                   build=lambda step, s: step.cmd, **kw)


def statuses(rec):
    return [s.status for s in rec.steps]


def lock_files(store):
    d = store.root / "locks"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def log_text(store, rec):
    return store.log_path(rec.job_id, rec.run_id).read_bytes().decode(
        "utf-8", errors="replace")


# ------------------------------------------------------------ outcomes

def test_success_writes_seen_and_notifies_on_scheduled(tmp_path, env):
    store, plat = env
    (tmp_path / "in").mkdir()
    src = tmp_path / "in" / "a.csv"
    src.write_text("x")
    job = make_job(
        tmp_path,
        [Step("Load", py("import os; print('loaded', os.environ['CC_TEST_VAR'])")),
         Step("Write", py("open('out.txt', 'w').write('done'); print('RESULT ok')"),
              expect_output="RESULT ok")],
        pre=[Check("new_file", "in/*.csv", "input")],
        post=[Check("modified", "out.txt")])
    cfg = make_cfg(tmp_path, job)

    rec = run(cfg, "j", "scheduled", store, plat)

    assert rec.outcome == "succeeded", rec.reason
    assert rec.reason == ""
    assert statuses(rec) == ["ok", "ok"]
    assert [s.exit_code for s in rec.steps] == [0, 0]
    assert rec.pid == os.getpid()
    assert rec.ended is not None
    assert store.read_seen("j") == {content_hash(src)}
    assert plat.notifications == [("Job: succeeded", "2 steps in 0 min")]
    assert [c["check"] for c in rec.checks] == ["new_file", "modified"]
    assert all(c["ok"] for c in rec.checks)
    saved = store.get("j", rec.run_id, datetime.now())
    assert saved.outcome == "succeeded"
    log = log_text(store, rec)
    assert "=== Load ===" in log and "=== Write ===" in log
    assert "loaded hello" in log
    assert log.index("=== Load ===") < log.index("loaded hello") \
        < log.index("=== Write ===") < log.index("RESULT ok")
    assert lock_files(store) == []
    (line,) = store.history("j")
    assert line["run_id"] == rec.run_id and line["outcome"] == "succeeded"
    assert [s["name"] for s in line["steps"]] == ["Load", "Write"]
    assert all(s["seconds"] is not None for s in line["steps"])


def test_manual_success_does_not_notify(tmp_path, env):
    store, plat = env
    cfg = make_cfg(tmp_path, make_job(tmp_path, [Step("A", py("pass"))]))
    rec = run(cfg, "j", "manual", store, plat)
    assert rec.outcome == "succeeded"
    assert plat.notifications == []


def test_failing_step_marks_rest_not_run(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [
        Step("First", py("print('one')")),
        Step("Second", py("import sys; sys.exit(2)")),
        Step("Third", py("open('third.txt', 'w').write('x')")),
    ])
    cfg = make_cfg(tmp_path, job)

    rec = run(cfg, "j", "manual", store, plat)

    assert rec.outcome == "failed"
    assert statuses(rec) == ["ok", "failed", "not_run"]
    assert rec.steps[1].exit_code == 2
    assert rec.steps[2].exit_code is None
    assert rec.reason == "step 2/3 'Second' exited with 2"
    assert not (tmp_path / "third.txt").exists()
    assert plat.notifications == [("Job: failed", "step 2/3 'Second' exited with 2")]
    assert lock_files(store) == []


def test_expect_output_missing_fails(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [
        Step("Check", py("print('hello')"), expect_output="RESULT: ok")])
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec.outcome == "failed"
    assert rec.reason == "step 1/1 'Check': output lacks 'RESULT: ok'"
    assert statuses(rec) == ["failed"]
    assert rec.steps[0].exit_code == 0
    assert plat.notifications == [("Job: failed", rec.reason)]


def test_expect_output_only_counts_own_step(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [
        Step("Talk", py("print('RESULT: ok')")),
        Step("Quiet", py("pass"), expect_output="RESULT: ok")])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "failed"
    assert rec.reason == "step 2/2 'Quiet': output lacks 'RESULT: ok'"
    assert statuses(rec) == ["ok", "failed"]


def test_exit0_without_output_fails_postcondition(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("Noop", py("print('nothing written')"))],
                   post=[Check("modified", "out/*.csv"),
                         Check("modified", "report.xlsx")])
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec.outcome == "failed"
    assert rec.reason == "exited 0 but did not write: out/*.csv; report.xlsx"
    assert statuses(rec) == ["ok"]
    assert [c["ok"] for c in rec.checks] == [False, False]
    assert plat.notifications == [("Job: failed", rec.reason)]


def test_input_precondition_gives_no_new_data_without_notification(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))],
                   pre=[Check("new_file", "in/*.csv", "input"),
                        Check("exists", "missing.txt", "blocking")])
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec.outcome == "no_new_data"
    assert rec.reason == "no new file for in/*.csv"
    assert statuses(rec) == ["not_run"]
    assert len(rec.checks) == 2  # every precondition is listed
    assert not (tmp_path / "ran.txt").exists()
    assert plat.notifications == []
    assert store.read_seen("j") == set()
    assert lock_files(store) == []


def test_blocking_precondition_skips_and_notifies(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))],
                   pre=[Check("exists", "missing.txt"),
                        Check("http_reachable", "http://example.invalid/")])
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat,
              http_get=lambda url, timeout: None)
    assert rec.outcome == "skipped"
    assert rec.reason == ("missing: missing.txt; "
                          "no answer from http://example.invalid/")
    assert statuses(rec) == ["not_run"]
    assert not (tmp_path / "ran.txt").exists()
    assert plat.notifications == [("Job: skipped", rec.reason)]


def test_cloud_only_input_uses_platform(tmp_path, env):
    store, plat = env
    f = tmp_path / "data.xlsx"
    f.write_text("x")
    plat.cloud_only.add(f)
    job = make_job(tmp_path, [Step("A", py("pass"))],
                   pre=[Check("files_local", "*.xlsx")])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "skipped"
    assert "only in the cloud" in rec.reason
    assert plat.notifications == []  # manual skip is not notified


# ------------------------------------------------------------ short-circuits

def _succeeded_run(store, job_id, at):
    rec = store.new_run(job_id, "scheduled", ["A"], 1, at)
    rec.outcome = "succeeded"
    rec.ended = at
    store.save(rec)
    return rec


def test_scheduled_already_done_returns_none(tmp_path, env, capsys):
    store, plat = env
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "a.csv").write_text("x")
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))],
                   period="month")
    _succeeded_run(store, "j", datetime.now() - timedelta(seconds=5))
    assert run(make_cfg(tmp_path, job), "j", "scheduled", store, plat) is None
    assert len(store.runs("j", datetime.now())) == 1
    assert not (tmp_path / "ran.txt").exists()
    assert plat.notifications == []
    assert capsys.readouterr().out.strip().count("\n") == 0
    assert lock_files(store) == []


def test_succeeded_in_previous_period_does_not_count(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("pass"))], period="day")
    _succeeded_run(store, "j", datetime(2020, 1, 1, 9, 0))
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec is not None and rec.outcome == "succeeded"


def test_manual_runs_even_if_done(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))])
    _succeeded_run(store, "j", datetime.now() - timedelta(seconds=5))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded"
    assert (tmp_path / "ran.txt").exists()


def test_business_day_schedule_not_today_returns_none(tmp_path, env, capsys):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))],
                   schedule=Schedule("days", "business", None, ("08:00",)))
    saturday = datetime(2026, 11, 28, 8, 0)
    assert run(make_cfg(tmp_path, job), "j", "scheduled", store, plat,
               now=lambda: saturday) is None
    assert store.runs("j", saturday) == []
    assert not (tmp_path / "ran.txt").exists()
    assert capsys.readouterr().out.strip() != ""


def test_lock_held_returns_none(tmp_path, env, capsys):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))])
    held = store.acquire("j", os.getppid(), datetime.now())
    assert held is not None
    assert run(make_cfg(tmp_path, job), "j", "manual", store, plat) is None
    assert store.runs("j", datetime.now()) == []
    assert not (tmp_path / "ran.txt").exists()
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and "lock" in out
    assert lock_files(store) == ["j.lock"]  # the other holder keeps it


def test_group_lock_blocks_second_cplan_job(tmp_path, env, capsys):
    store, plat = env
    a = make_job(tmp_path, [Step("A", py("import time; time.sleep(1.5)"))],
                 id="cplan-a", group="cplan")
    b = make_job(tmp_path, [Step("B", py("open('b.txt', 'w')"))],
                 id="cplan-b", group="cplan")
    cfg = make_cfg(tmp_path, a, b)
    result = {}
    t = threading.Thread(
        target=lambda: result.setdefault(
            "a", run(cfg, "cplan-a", "manual", store, plat)))
    t.start()
    deadline = time.time() + 5
    while "group-cplan.lock" not in lock_files(store) and time.time() < deadline:
        time.sleep(0.02)
    assert "group-cplan.lock" in lock_files(store)

    assert run(cfg, "cplan-b", "manual", store, plat) is None
    assert "cplan-b.lock" not in lock_files(store)  # job lock given back
    assert store.runs("cplan-b", datetime.now()) == []
    assert not (tmp_path / "b.txt").exists()
    assert "group" in capsys.readouterr().out

    t.join(10)
    assert result["a"].outcome == "succeeded"
    assert lock_files(store) == []


# ------------------------------------------------------------ cancel, heartbeat, errors

@pytest.mark.skipif(os.name == "nt", reason="FakePlatform kills via killpg")
def test_cancel_kills_and_records_cancelled(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [
        Step("Sleep", py("import time; time.sleep(30)")),
        Step("After", py("open('after.txt', 'w')"))])
    cfg = make_cfg(tmp_path, job)

    def cancel_soon():
        time.sleep(0.3)
        for rec in store.runs("j", datetime.now()):
            store.request_cancel("j", rec.run_id)

    t = threading.Thread(target=cancel_soon)
    started = time.monotonic()
    t.start()
    rec = run(cfg, "j", "scheduled", store, plat)
    t.join()

    assert time.monotonic() - started < 10
    assert rec.outcome == "cancelled"
    assert rec.reason == "cancelled by user"
    assert statuses(rec) == ["failed", "not_run"]
    assert len(plat.killed) == 1
    assert not plat.pid_alive(plat.killed[0])
    assert not (tmp_path / "after.txt").exists()
    assert plat.notifications == []
    assert lock_files(store) == []


def ticker(step: float, start: float = 0.0):
    """Fake monotonic clock that advances `step` seconds per call."""
    t = {"t": start}

    def tick():
        t["t"] += step
        return t["t"]
    return tick


def _spy_saves(store, monkeypatch):
    saves = []
    orig_save = store.save
    monkeypatch.setattr(store, "save",
                        lambda rec: (saves.append(rec.heartbeat), orig_save(rec)))
    return saves


def test_heartbeat_refreshes_record_and_both_locks(tmp_path, env, monkeypatch):
    store, plat = env
    refreshed = []
    orig = state.Lock.refresh

    def spy(self, now):
        refreshed.append(self._path.name)
        return orig(self, now)

    monkeypatch.setattr(state.Lock, "refresh", spy)
    clock = {"t": datetime(2026, 11, 26, 9, 0)}

    def now():
        clock["t"] += timedelta(seconds=1)
        return clock["t"]

    saves = _spy_saves(store, monkeypatch)
    job = make_job(tmp_path, [Step("Wait", py("import time; time.sleep(0.4)"))],
                   group="g")
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat, now=now,
              monotonic=ticker(31))
    assert rec.outcome == "succeeded"
    assert "j.lock" in refreshed and "group-g.lock" in refreshed
    # About 8 polls while the step sleeps, each one past the 30 s interval.
    assert len(saves) >= 8
    assert saves == sorted(saves) and saves[-1] > rec.started


def test_heartbeat_survives_wall_clock_going_back(tmp_path, env, monkeypatch):
    """At the end of daylight saving time the wall clock jumps back an hour;
    the interval is measured on the monotonic clock, so beats continue."""
    store, plat = env
    clock = {"t": datetime(2026, 10, 25, 3, 0)}

    def now():
        clock["t"] -= timedelta(seconds=1)
        return clock["t"]

    saves = _spy_saves(store, monkeypatch)
    job = make_job(tmp_path, [Step("Wait", py("import time; time.sleep(0.4)"))])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat, now=now,
              monotonic=ticker(31))
    assert rec.outcome == "succeeded"
    assert len(saves) >= 8


def test_save_failure_mid_step_does_not_fail_run(tmp_path, env, monkeypatch,
                                                  capsys):
    store, plat = env
    orig_save = store.save
    calls = {"running": 0, "after_failure": 0, "failed": False}

    def flaky(rec):
        if rec.steps[0].status == "running":
            calls["running"] += 1
            if calls["running"] == 2:  # first heartbeat inside the poll loop
                calls["failed"] = True
                raise PermissionError(13, "Access is denied")
            if calls["failed"]:
                calls["after_failure"] += 1
        return orig_save(rec)

    monkeypatch.setattr(store, "save", flaky)
    job = make_job(tmp_path, [Step("Wait", py(
        "import time; time.sleep(0.4); open('out.txt', 'w')"))],
        post=[Check("modified", "out.txt")])
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat,
              monotonic=ticker(31))
    assert calls["failed"] and calls["after_failure"] >= 1  # retried
    assert rec.outcome == "succeeded", rec.reason
    assert statuses(rec) == ["ok"]
    assert plat.killed == []
    assert store.get("j", rec.run_id, datetime.now()).outcome == "succeeded"
    assert "could not write heartbeat" in capsys.readouterr().out


def test_heartbeat_failing_beyond_stale_keeps_step_running(tmp_path, env,
                                                           monkeypatch):
    store, plat = env
    orig_save = store.save

    def down_while_running(rec):
        if rec.steps[0].status == "running":
            raise OSError(64, "The specified network name is no longer available")
        return orig_save(rec)

    monkeypatch.setattr(store, "save", down_while_running)
    job = make_job(tmp_path, [Step("Wait", py(
        "import time; time.sleep(0.4); open('out.txt', 'w')"))],
        post=[Check("modified", "out.txt")])
    # 60 s per tick: well past STALE_AFTER (3 min) within the step.
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat,
              monotonic=ticker(60))
    assert rec.outcome == "succeeded", rec.reason
    assert (tmp_path / "out.txt").exists()
    assert plat.killed == []


def test_final_save_is_retried(tmp_path, env, monkeypatch):
    store, plat = env
    monkeypatch.setattr(runner, "FINISH_RETRY_DELAY", 0)
    orig_save = store.save
    fails = {"left": 2}

    def flaky_final(rec):
        if rec.outcome != "running" and fails["left"]:
            fails["left"] -= 1
            raise PermissionError(13, "Access is denied")
        return orig_save(rec)

    monkeypatch.setattr(store, "save", flaky_final)
    job = make_job(tmp_path, [Step("A", py("pass"))])
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec.outcome == "succeeded"
    assert store.get("j", rec.run_id, datetime.now()).outcome == "succeeded"
    assert plat.notifications == [("Job: succeeded", "1 steps in 0 min")]


def test_final_save_failing_still_notifies_real_outcome(tmp_path, env,
                                                        monkeypatch, capsys):
    store, plat = env
    monkeypatch.setattr(runner, "FINISH_RETRY_DELAY", 0)
    orig_save = store.save
    attempts = []

    def final_down(rec):
        if rec.outcome != "running":
            attempts.append(rec.outcome)
            raise OSError(64, "The specified network name is no longer available")
        return orig_save(rec)

    monkeypatch.setattr(store, "save", final_down)
    job = make_job(tmp_path, [Step("A", py("import sys; sys.exit(3)"))],
                   group="g")
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert attempts == ["failed"] * runner.FINISH_ATTEMPTS
    assert rec.outcome == "failed"
    assert rec.reason == "step 1/1 'A' exited with 3"  # not "internal error"
    assert plat.notifications == [("Job: failed", rec.reason)]
    assert lock_files(store) == []
    assert "could not save the final record" in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="FakePlatform kills via killpg")
def test_kill_failure_is_retried_and_stays_cancelled(tmp_path, env, capsys):
    store, plat = env

    class FlakyKill(FakePlatform):
        def __init__(self):
            super().__init__()
            self.attempts = 0

        def kill_tree(self, pid):
            self.attempts += 1
            if self.attempts == 1:
                raise OSError("taskkill failed")
            super().kill_tree(pid)

    plat = FlakyKill()
    job = make_job(tmp_path, [Step("Sleep", py("import time; time.sleep(30)"))])

    def cancel_soon():
        time.sleep(0.3)
        for rec in store.runs("j", datetime.now()):
            store.request_cancel("j", rec.run_id)

    t = threading.Thread(target=cancel_soon)
    started = time.monotonic()
    t.start()
    # 1 s per tick: the second kill is due 5 ticks after the first failed.
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat,
              monotonic=ticker(1))
    t.join()
    assert time.monotonic() - started < 10
    assert plat.attempts == 2
    assert rec.outcome == "cancelled"
    assert rec.reason == "cancelled by user"
    assert "kill failed" in capsys.readouterr().out
    assert lock_files(store) == []


def test_no_heartbeat_before_interval(tmp_path, env, monkeypatch):
    store, plat = env
    refreshed = []
    monkeypatch.setattr(state.Lock, "refresh",
                        lambda self, now: refreshed.append(now))
    fixed = datetime(2026, 11, 26, 9, 0)
    job = make_job(tmp_path, [Step("Wait", py("import time; time.sleep(0.5)"))])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat,
              now=lambda: fixed)
    assert rec.outcome == "succeeded"
    # About 10 polls, but only the saves at run and step boundaries refresh:
    # the poll loop waits for the 30 s interval.
    assert len(refreshed) < 6


def test_internal_error_ends_failed_and_notifies(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("pass")), Step("B", py("pass"))],
                   group="g")

    def broken(step, settings):
        raise RuntimeError("boom")

    rec = run_job(make_cfg(tmp_path, job), "j", "manual", store, plat,
                  build=broken, poll_seconds=0.05)
    assert rec.outcome == "failed"
    assert rec.reason == "internal error: RuntimeError: boom"
    assert rec.ended is not None
    assert statuses(rec) == ["failed", "not_run"]
    assert store.get("j", rec.run_id, datetime.now()).outcome == "failed"
    assert plat.notifications == [("Job: failed", rec.reason)]
    assert lock_files(store) == []


def test_non_utf8_output_does_not_crash(tmp_path, env):
    store, plat = env
    code = ("import sys; sys.stdout.buffer.write("
            "b'Gr\\xfc\\xdfe RESULT: all files current\\n')")
    job = make_job(tmp_path, [Step("Check", py(code),
                                   expect_output="RESULT: all files current")])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason


def test_input_renamed_by_step_is_not_new_next_time(tmp_path, env):
    """GEDULD step 1 renames its export in place (same size and mtime)."""
    store, plat = env
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "export.xlsx").write_text("data")
    (tmp_path / "in" / "~$export.xlsx").write_text("excel lock")
    rename = py("import os; os.rename(os.path.join('in', 'export.xlsx'), "
                "os.path.join('in', 'GEDULD_2026_11_01.xlsx'))")
    job = make_job(tmp_path, [Step("Rename", rename)],
                   pre=[Check("new_file", "in/*.xlsx", "input")])
    cfg = make_cfg(tmp_path, job)

    first = run(cfg, "j", "manual", store, plat)
    assert first.outcome == "succeeded", first.reason
    assert (tmp_path / "in" / "GEDULD_2026_11_01.xlsx").exists()

    second = run(cfg, "j", "manual", store, plat)
    assert second.outcome == "no_new_data", second.reason
    assert second.steps[0].status == "not_run"


def test_new_run_error_releases_locks_and_propagates(tmp_path, env,
                                                     monkeypatch):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("pass"))], group="g")

    def broken(*a, **k):
        raise OSError("share gone")
    monkeypatch.setattr(store, "new_run", broken)
    with pytest.raises(OSError, match="share gone"):
        run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert lock_files(store) == []
    assert plat.notifications == []


def test_http_check_defaults_to_platform(tmp_path, env):
    store, plat = env
    plat.http_code = None
    job = make_job(tmp_path, [Step("A", py("pass"))],
                   pre=[Check("http_reachable", "https://api.example.org/")])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "skipped"
    assert plat.http_calls == [("https://api.example.org/", 20.0)]
    plat.http_code = 401
    assert run(make_cfg(tmp_path, job), "j", "manual", store,
               plat).outcome == "succeeded"


# ------------------------------------------------------------ content hashes, input-driven runs

def _input_job(tmp_path, steps=None, **kw):
    (tmp_path / "in").mkdir(exist_ok=True)
    return make_job(tmp_path, steps or [Step("A", py("open('ran.txt', 'a').write('x')"))],
                    pre=[Check("new_file", "in/*.csv", "input")], **kw)


def test_scheduled_input_job_in_done_period_runs_on_new_file(tmp_path, env):
    store, plat = env
    job = _input_job(tmp_path, period="month")
    _succeeded_run(store, "j", datetime.now() - timedelta(seconds=5))
    (tmp_path / "in" / "a.csv").write_text("fresh")
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec is not None and rec.outcome == "succeeded", rec
    assert (tmp_path / "ran.txt").exists()


def test_scheduled_input_job_in_done_period_without_file_is_no_new_data(
        tmp_path, env):
    store, plat = env
    job = _input_job(tmp_path, period="month")
    _succeeded_run(store, "j", datetime.now() - timedelta(seconds=5))
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec is not None and rec.outcome == "no_new_data"
    assert not (tmp_path / "ran.txt").exists()
    assert plat.notifications == []
    outcomes = sorted(r.outcome for r in store.runs("j", datetime.now()))
    assert outcomes == ["no_new_data", "succeeded"]


def test_blocking_new_file_job_still_short_circuits(tmp_path, env):
    store, plat = env
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "a.csv").write_text("x")
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))],
                   period="month", pre=[Check("new_file", "in/*.csv")])
    _succeeded_run(store, "j", datetime.now() - timedelta(seconds=5))
    assert run(make_cfg(tmp_path, job), "j", "scheduled", store, plat) is None
    assert not (tmp_path / "ran.txt").exists()


def test_input_job_not_attempt_day_returns_none(tmp_path, env):
    store, plat = env
    job = _input_job(tmp_path,
                     schedule=Schedule("days", "business", None, ("18:00",)))
    (tmp_path / "in" / "a.csv").write_text("x")
    saturday = datetime(2026, 11, 28, 18, 0)
    assert run(make_cfg(tmp_path, job), "j", "scheduled", store, plat,
               now=lambda: saturday) is None


def test_identical_copy_after_success_is_no_new_data(tmp_path, env):
    store, plat = env
    job = _input_job(tmp_path)
    cfg = make_cfg(tmp_path, job)
    (tmp_path / "in" / "a.csv").write_text("same")
    assert run(cfg, "j", "manual", store, plat).outcome == "succeeded"
    (tmp_path / "in" / "a - Copy.csv").write_text("same")
    assert run(cfg, "j", "manual", store, plat).outcome == "no_new_data"
    (tmp_path / "in" / "a.csv").write_text("changed")
    assert run(cfg, "j", "manual", store, plat).outcome == "succeeded"


def test_runner_uses_the_hash_cache(tmp_path, env):
    store, plat = env
    job = _input_job(tmp_path)
    (tmp_path / "in" / "a.csv").write_text("x")
    run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    f = tmp_path / "in" / "a.csv"
    st = f.stat()
    assert store.hash_cache().get(f"{f}|{st.st_size}|{st.st_mtime_ns}") \
        == content_hash(f)


def test_legacy_seen_inputs_get_their_hash_on_success(tmp_path, env):
    store, plat = env
    job = _input_job(tmp_path)
    old = tmp_path / "in" / "old.csv"
    old.write_text("october")
    store.write_seen("j", {fingerprint(old)})  # written by the old version
    (tmp_path / "in" / "new.csv").write_text("november")
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded"
    assert store.read_seen("j") == {
        fingerprint(old), content_hash(old),
        content_hash(tmp_path / "in" / "new.csv")}
    # An identical copy of the old file is now recognised as well.
    (tmp_path / "in" / "old copy.csv").write_text("october")
    assert run(make_cfg(tmp_path, job), "j", "manual", store,
               plat).outcome == "no_new_data"


RX = "GEDULD_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})"
# Behaves like profile_geduld_xlsx.py --rename: the target name comes from
# the snapshot date inside the file, an existing target is never
# overwritten ("not renamed: target exists"), and the step exits 0 anyway.
RENAME_STEP = """
import os, re
for name in sorted(os.listdir('in')):
    if not name.endswith('.xlsx') or re.fullmatch(r'GEDULD_\\d{4}_\\d{2}_\\d{2}\\.xlsx', name):
        continue
    words = open(os.path.join('in', name)).read().split()
    if not words or not re.fullmatch(r'\\d{4}-\\d{2}-\\d{2}', words[0]):
        print(name, 'no snapshot date')
        continue
    target = 'GEDULD_' + words[0].replace('-', '_') + '.xlsx'
    if os.path.exists(os.path.join('in', target)):
        print(name, 'not renamed: target exists')
        continue
    os.rename(os.path.join('in', name), os.path.join('in', target))
    print(name, 'renamed to', target)
"""


def _geduld(tmp_path, schedule=Schedule("days", "business", None, ("18:00",))):
    (tmp_path / "in").mkdir(exist_ok=True)
    (tmp_path / "rename_step.py").write_text(RENAME_STEP)
    if os.name == "nt":
        cmd = subprocess.list2cmdline([sys.executable, "rename_step.py"])
    else:
        cmd = f"{shlex.quote(sys.executable)} rename_step.py"
    return Job(id="g", name="GEDULD", cwd=tmp_path, period="month",
               schedule=schedule, steps=(Step("Rename", cmd),),
               pre=(Check("new_file", "in/*.xlsx", "input", RX),), post=(),
               vars={}, group=None, follow_up="", remind_from_day=5)


def test_runner_records_periods_from_renamed_input(tmp_path, env):
    store, plat = env
    job = _geduld(tmp_path)
    october = tmp_path / "in" / "GEDULD_2026_10_31.xlsx"
    october.write_text("2026-10-31 october")
    store.write_seen("g", {content_hash(october)})  # processed last month
    (tmp_path / "in" / "export.xlsx").write_text("2026-11-30 data")
    rec = run(make_cfg(tmp_path, job), "g", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert (tmp_path / "in" / "GEDULD_2026_11_30.xlsx").exists()
    assert rec.periods == ["2026-11"]
    assert rec.reason == ""
    assert store.get("g", rec.run_id, datetime.now()).periods == ["2026-11"]


def test_input_without_month_name_fails_and_is_retried(tmp_path, env):
    store, plat = env
    job = _geduld(tmp_path)
    raw = tmp_path / "in" / "export.xlsx"
    raw.write_text("no date inside")
    rec = run(make_cfg(tmp_path, job), "g", "scheduled", store, plat)
    assert rec.outcome == "failed"
    assert rec.reason == ("new input not renamed to a month file name "
                          "(target exists?): export.xlsx")
    assert plat.notifications == [("GEDULD: failed", rec.reason)]
    assert content_hash(raw) not in store.read_seen("g")
    assert run(make_cfg(tmp_path, job), "g", "manual", store,
               plat).outcome == "failed"  # still new: retried


def test_replacement_dropped_next_to_month_file_fails_until_fixed(tmp_path, env):
    """C1: the rename step leaves the new export alone (target exists) and
    the later steps would rebuild from the old file. That must not be a
    success, and the new export must stay new."""
    store, plat = env
    job = _geduld(tmp_path)
    cfg = make_cfg(tmp_path, job)
    month = tmp_path / "in" / "GEDULD_2026_11_30.xlsx"
    (tmp_path / "in" / "export.xlsx").write_text("2026-11-30 first")
    assert run(cfg, "g", "manual", store, plat).outcome == "succeeded"
    assert month.read_text() == "2026-11-30 first"

    corrected = tmp_path / "in" / "export (1).xlsx"
    corrected.write_text("2026-11-30 corrected")
    rec = run(cfg, "g", "scheduled", store, plat)
    assert rec.outcome == "failed"
    assert rec.reason.endswith("(target exists?): export (1).xlsx")
    assert ("GEDULD: failed", rec.reason) in plat.notifications
    assert content_hash(corrected) not in store.read_seen("g")

    # The owner fixes it by hand: old month file away, corrected one named.
    month.unlink()
    corrected.rename(month)
    fixed = run(cfg, "g", "manual", store, plat)
    assert fixed.outcome == "succeeded", fixed.reason
    assert fixed.periods == ["2026-11"]
    assert run(cfg, "g", "manual", store, plat).outcome == "no_new_data"


def test_owner_timeline_geduld(tmp_path, env):
    """Nov 10 done; a corrected export dropped next to the month file fails
    loudly; once the old file is moved away it is processed; Dec 1 nothing
    new; Dec 6 overdue and reminded."""
    from control_center.remind import reminder_lines
    from control_center.status import due_state
    store, plat = env
    job = _geduld(tmp_path)
    cfg = make_cfg(tmp_path, job)
    inbox = tmp_path / "in"

    def sched(day, hm="18:00"):
        t = datetime.fromisoformat(f"{day}T{hm}:00")
        return run(cfg, "g", "scheduled", store, plat, now=lambda: t)

    def due(day, hm):
        t = datetime.fromisoformat(f"{day}T{hm}:00")
        return due_state(job, store.runs("g", t), t, frozenset())

    (inbox / "export.xlsx").write_text("2026-11-30 first")
    nov10 = sched("2026-11-10")
    assert nov10.outcome == "succeeded" and nov10.periods == ["2026-11"]
    assert due("2026-11-10", "19:00").state == "done"
    assert sched("2026-11-11").outcome == "no_new_data"
    assert due("2026-11-11", "19:00").state == "done"

    # Saturday the 28th: a corrected export lands next to the month file.
    (inbox / "export.xlsx").write_text("2026-11-30 corrected")
    assert sched("2026-11-28") is None  # business-day schedule: no attempt
    nov30 = sched("2026-11-30")  # Monday: target exists -> failed, notified
    assert nov30.outcome == "failed"
    assert "export.xlsx" in nov30.reason
    assert due("2026-11-30", "19:00").state == "done"  # Nov 10 still holds

    # The owner moves the old month file away; the next attempt processes it.
    (inbox / "GEDULD_2026_11_30.xlsx").unlink()
    dec1 = sched("2026-12-01")
    assert dec1.outcome == "succeeded" and dec1.periods == ["2026-11"]
    assert (inbox / "GEDULD_2026_11_30.xlsx").read_text() == "2026-11-30 corrected"
    assert due("2026-12-01", "19:00").state == "due"  # December not done

    assert sched("2026-12-02").outcome == "no_new_data"
    assert due("2026-12-06", "10:00").state == "overdue"
    t = datetime(2026, 12, 6, 10, 0)
    # The Nov 30 failure was in the reminder at sign-in on Dec 1.
    assert ("GEDULD: failed - " + nov30.reason) in reminder_lines(
        cfg, store, datetime(2026, 12, 1, 8, 30), datetime(2026, 11, 30, 8, 30))
    lines = reminder_lines(cfg, store, t, datetime(2026, 12, 1, 8, 30))
    assert lines == ["GEDULD not run this month - no new file for in/*.xlsx"]


def test_owner_overwrites_month_file_on_attempt_day(tmp_path, env):
    """Copying the corrected file over the month file itself works, and with
    a daily schedule the 18:00 attempt on the 28th runs it."""
    store, plat = env
    job = _geduld(tmp_path, Schedule("days", "daily", None, ("18:00",)))
    cfg = make_cfg(tmp_path, job)
    (tmp_path / "in" / "export.xlsx").write_text("2026-11-30 first")
    t10 = datetime(2026, 11, 10, 18, 0)
    assert run(cfg, "g", "scheduled", store, plat,
               now=lambda: t10).outcome == "succeeded"
    (tmp_path / "in" / "GEDULD_2026_11_30.xlsx").write_text("2026-11-30 fixed")
    t28 = datetime(2026, 11, 28, 18, 0)
    rec = run(cfg, "g", "scheduled", store, plat, now=lambda: t28)
    assert rec.outcome == "succeeded" and rec.periods == ["2026-11"]


def test_unreadable_input_runs_instead_of_no_new_data(tmp_path, env,
                                                      monkeypatch):
    """I2: a file that cannot be hashed (sharing violation) is new by its
    legacy fingerprint; the run proceeds and records that fingerprint."""
    from control_center import checks
    store, plat = env
    job = _input_job(tmp_path)
    f = tmp_path / "in" / "a.csv"
    f.write_text("being copied")
    real = checks.content_hash

    def locked(p):
        if p.name == "a.csv":
            raise PermissionError(13, "sharing violation")
        return real(p)
    monkeypatch.setattr(checks, "content_hash", locked)
    cfg = make_cfg(tmp_path, job)
    rec = run(cfg, "j", "scheduled", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert (tmp_path / "ran.txt").exists()
    assert fingerprint(f) in store.read_seen("j")
    assert run(cfg, "j", "manual", store, plat).outcome == "no_new_data"


def test_cloud_only_input_is_not_hashed_and_blocks(tmp_path, env):
    """I3: a OneDrive placeholder is never opened; it counts as new, so
    files_local blocks with 'only in the cloud' and notifies."""
    store, plat = env
    (tmp_path / "in").mkdir()
    f = tmp_path / "in" / "a.csv"
    f.write_text("placeholder")
    plat.cloud_only.add(f)
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))],
                   pre=[Check("new_file", "in/*.csv", "input"),
                        Check("files_local", "in/*.csv")])
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec.outcome == "skipped"
    assert "only in the cloud" in rec.reason
    assert plat.notifications == [("Job: skipped", rec.reason)]
    cache = store.root / "hash-cache.json"
    assert not cache.exists() or "a.csv" not in cache.read_text()


def test_legacy_migration_skips_cloud_only_files(tmp_path, env):
    store, plat = env
    job = _input_job(tmp_path)
    old = tmp_path / "in" / "old.csv"
    old.write_text("october")
    plat.cloud_only.add(old)
    store.write_seen("j", {fingerprint(old)})
    (tmp_path / "in" / "new.csv").write_text("november")
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded"
    assert content_hash(old) not in store.read_seen("j")


def test_heartbeat_continues_while_hashing_inputs(tmp_path, env, monkeypatch):
    store, plat = env
    job = _input_job(tmp_path)
    for i in range(4):
        (tmp_path / "in" / f"{i}.csv").write_text(f"data {i}")
    orig_save = store.save
    before_steps = []

    def spy(rec):
        if rec.outcome == "running" and rec.steps[0].status == "pending":
            before_steps.append(rec.heartbeat)
        return orig_save(rec)
    monkeypatch.setattr(store, "save", spy)
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat,
              monotonic=ticker(31))
    assert rec.outcome == "succeeded"
    # One beat per hashed file, then the usual one before the first step.
    assert len(before_steps) == 4 + 1


def test_processed_file_turned_cloud_only_stays_seen(tmp_path, env):
    """OneDrive frees up space after the run: no new run, no skip."""
    store, plat = env
    (tmp_path / "in").mkdir()
    f = tmp_path / "in" / "a.csv"
    f.write_text("processed")
    job = make_job(tmp_path, [Step("A", py("open('ran.txt', 'a').write('x')"))],
                   pre=[Check("new_file", "in/*.csv", "input"),
                        Check("files_local", "in/*.csv")])
    cfg = make_cfg(tmp_path, job)
    assert run(cfg, "j", "manual", store, plat).outcome == "succeeded"
    plat.cloud_only.add(f)
    rec = run(cfg, "j", "scheduled", store, plat)
    assert rec.outcome == "no_new_data", rec.reason
    assert plat.notifications == []


# ------------------------------------------------------------ sequences

def test_steps_run_in_their_own_folder(tmp_path, env):
    store, plat = env
    other = tmp_path / "other"
    other.mkdir()
    where = py("import os; open('here.txt', 'w').write(os.getcwd())")
    job = make_job(tmp_path, [Step("A", where),
                              Step("B", where, cwd=other)])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert (tmp_path / "here.txt").exists()
    assert Path((other / "here.txt").read_text()).resolve() == other.resolve()


def test_pause_between_steps_not_before_the_first(tmp_path, env):
    store, plat = env
    stamp = py("import time; open('t.txt', 'a').write(str(time.time()) + '\\n')")
    job = make_job(tmp_path, [Step("One", stamp), Step("Two", stamp),
                              Step("Three", stamp)])
    job = replace(job, pause_seconds=1)
    began = time.monotonic()
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat,
              poll_seconds=0.02)
    took = time.monotonic() - began
    assert rec.outcome == "succeeded", rec.reason
    assert statuses(rec) == ["ok", "ok", "ok"]
    t1, t2, t3 = (float(x) for x in (tmp_path / "t.txt").read_text().split())
    assert t2 - t1 >= 0.95 and t3 - t2 >= 0.95
    assert 2.0 <= took < 8
    log = log_text(store, rec)
    assert log.index("=== One ===") < log.index("--- waiting 1s before Two ---") \
        < log.index("=== Two ===") < log.index("--- waiting 1s before Three ---")
    assert "before One" not in log


def test_no_pause_after_a_failed_step(tmp_path, env):
    store, plat = env
    job = replace(make_job(tmp_path, [Step("Bad", py("raise SystemExit(3)")),
                                      Step("Next", py("print('x')"))]),
                  pause_seconds=30)
    began = time.monotonic()
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert time.monotonic() - began < 10
    assert rec.outcome == "failed" and statuses(rec) == ["failed", "not_run"]
    assert "waiting" not in log_text(store, rec)


def test_step_shows_as_waiting_and_cancel_ends_the_pause(tmp_path, env):
    store, plat = env
    job = replace(make_job(tmp_path, [Step("One", py("print('one')")),
                                      Step("Two", py("open('two.txt', 'w')"))]),
                  pause_seconds=60)
    seen = []

    def cancel_when_waiting():
        for _ in range(200):
            time.sleep(0.05)
            for rec in store.runs("j", datetime.now()):
                if [s.status for s in rec.steps] == ["ok", "waiting"]:
                    seen.append("waiting")
                    store.request_cancel("j", rec.run_id)
                    return

    t = threading.Thread(target=cancel_when_waiting)
    began = time.monotonic()
    t.start()
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    t.join()
    assert seen == ["waiting"]
    assert time.monotonic() - began < 20
    assert rec.outcome == "cancelled" and rec.reason == "cancelled by user"
    assert statuses(rec) == ["ok", "not_run"]
    assert not (tmp_path / "two.txt").exists()
    assert plat.killed == []  # nothing was running


def test_heartbeat_continues_during_the_pause(tmp_path, env, monkeypatch):
    store, plat = env
    job = replace(make_job(tmp_path, [Step("One", py("print('one')")),
                                      Step("Two", py("print('two')"))]),
                  pause_seconds=300)
    saves = []
    orig_save = store.save
    monkeypatch.setattr(store, "save", lambda rec: (
        saves.append([s.status for s in rec.steps]), orig_save(rec)))
    # the fake clock moves 31 s per look, so the 300 s pause takes a few
    # loops and every one of them is due for a heartbeat
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat,
              poll_seconds=0.001, monotonic=ticker(31))
    assert rec.outcome == "succeeded", rec.reason
    waiting = [s for s in saves if s == ["ok", "waiting"]]
    assert len(waiting) >= 3


# ------------------------------------------------------------ keep awake

def test_machine_is_kept_awake_while_steps_run(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("pass")), Step("B", py("pass"))])
    awake_at_step = []

    def build(step, settings):
        awake_at_step.append(plat.awake)
        return step.cmd

    rec = run_job(make_cfg(tmp_path, job), "j", "manual", store, plat,
                  build=build, poll_seconds=0.05)
    assert rec.outcome == "succeeded", rec.reason
    assert awake_at_step == [True, True]
    assert plat.awake_calls == [True, False]


def test_keep_awake_is_released_after_internal_error(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("pass"))])

    def broken(step, settings):
        raise RuntimeError("boom")

    rec = run_job(make_cfg(tmp_path, job), "j", "manual", store, plat,
                  build=broken, poll_seconds=0.05)
    assert rec.outcome == "failed"
    assert plat.awake_calls == [True, False]


def test_keep_awake_failure_never_stops_the_run(tmp_path, env, capsys):
    store, plat = env

    def refuse(on):
        raise OSError("not allowed")

    plat.keep_awake = refuse
    job = make_job(tmp_path, [Step("A", py("pass"))])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert "could not keep the machine awake" in capsys.readouterr().out
    assert lock_files(store) == []


def test_nothing_to_do_does_not_touch_keep_awake(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("pass"))], period="month")
    _succeeded_run(store, "j", datetime.now() - timedelta(seconds=5))
    assert run(make_cfg(tmp_path, job), "j", "scheduled", store, plat) is None
    assert plat.awake_calls == []


def test_held_lock_does_not_touch_keep_awake(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("pass"))])
    held = store.acquire("j", os.getpid(), datetime.now())
    try:
        assert run(make_cfg(tmp_path, job), "j", "manual", store, plat) is None
    finally:
        held.release()
    assert plat.awake_calls == []


# ------------------------------------------------------------ delivery

def _with_outputs(job, *rules):
    return replace(job, outputs=tuple(rules))


def test_setting_rule_env_reaches_step(tmp_path, env):
    store, plat = env
    target = tmp_path / "target"
    target.mkdir()
    step = Step("Write", py(
        "import os, pathlib; d = pathlib.Path(os.environ['OUT_DIR']); "
        "(d / 'x.csv').write_text('x'); "
        "open('seen.txt', 'w').write(os.environ['OUT_DIR'])"))
    job = _with_outputs(
        make_job(tmp_path, [step]),
        OutputRule(source=str(tmp_path / "old"), kind="folder",
                   deliver_to=target, how="env:OUT_DIR",
                   setting_folder=tmp_path / "old"))
    job = replace(job, vars={"OUT_DIR": "from-vars"})
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert (tmp_path / "seen.txt").read_text() == str(target)
    assert rec.deliveries == [{"rule": 0, "status": "delivered",
                               "target": str(target), "files": 1,
                               "reason": "",
                               "key": rule_key(job.outputs[0])}]
    saved = store.get("j", rec.run_id, datetime.now())
    assert saved.deliveries == rec.deliveries


def test_setting_rule_option_is_spliced(tmp_path, env):
    store, plat = env
    target = tmp_path / "target"
    target.mkdir()
    step = Step("Write", py(
        "import sys; open('argv.txt', 'w').write(repr(sys.argv[1:]))")
        + ' --out "elsewhere"')
    job = _with_outputs(
        make_job(tmp_path, [Step("Load", py("pass")), step]),
        OutputRule(source=str(tmp_path / "old"), kind="folder",
                   deliver_to=target, how="option:Write:--out",
                   setting_folder=tmp_path / "old"))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert (tmp_path / "argv.txt").read_text() == repr(["--out", str(target)])
    assert job.steps[1].cmd.endswith('--out "elsewhere"')  # config untouched


def test_setting_ignored_is_copied_instead(tmp_path, env):
    store, plat = env
    target = tmp_path / "target"
    target.mkdir()
    step = Step("Write", py(
        "import pathlib; p = pathlib.Path('old/r/2027_02/x.csv'); "
        "p.parent.mkdir(parents=True); p.write_text('data')"))
    job = _with_outputs(
        make_job(tmp_path, [step]),
        OutputRule(source=str(tmp_path / "old"), kind="folder",
                   deliver_to=target, how="env:OUT_DIR",
                   setting_folder=tmp_path / "old"))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert (target / "r" / "2027_02" / "x.csv").read_text() == "data"
    assert (tmp_path / "old" / "r" / "2027_02" / "x.csv").exists()
    (item,) = rec.deliveries
    assert item["status"] == "copied_instead" and item["files"] == 1
    assert item["reason"] == "setting had no effect - copied instead"
    assert plat.notifications == []


def test_required_rule_not_produced_fails_run(tmp_path, env):
    store, plat = env
    target = tmp_path / "target"
    target.mkdir()
    source = str(tmp_path / "old")  # not there; its parent is
    job = _with_outputs(
        make_job(tmp_path, [Step("A", py("pass"))]),
        OutputRule(source=source, kind="folder", deliver_to=target,
                   how="env:OUT_DIR", setting_folder=tmp_path / "old",
                   required=True))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "failed"
    assert rec.reason == f"exited 0 but did not write: {source}"
    assert rec.deliveries[0]["status"] == "not_produced"
    assert plat.notifications == [("Job: failed", rec.reason)]


def test_not_required_rule_not_produced_still_succeeds(tmp_path, env):
    store, plat = env
    (tmp_path / "target").mkdir()
    job = _with_outputs(
        make_job(tmp_path, [Step("A", py("pass"))]),
        OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                   deliver_to=tmp_path / "target"))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert rec.deliveries[0]["status"] == "not_produced"


def test_run_watches_its_own_target_not_the_delivery_folder(tmp_path, env):
    """A setting rule's run target is watched (the plan's dated folder);
    the delivery folder itself is not, so earlier deliveries never make
    the scan grow."""
    store, plat = env
    cwd, team = tmp_path / "job", tmp_path / "team"
    cwd.mkdir()
    team.mkdir()
    step = Step("Write", py(
        "import os, pathlib; d = pathlib.Path(os.environ['OUT_DIR']); "
        "(d / 'x.csv').write_text('x'); "
        f"pathlib.Path({str(team / 'stray.txt')!r}).write_text('s')"))
    job = _with_outputs(
        make_job(cwd, [step]),
        OutputRule(source=str(cwd / "old"), kind="folder", deliver_to=team,
                   versions="history", subfolder="{YYYY}", how="env:OUT_DIR",
                   setting_folder=cwd / "old"))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    year = team / f"{rec.started.year:04d}"
    written = [e["path"] for e in store.read_written("j", rec.run_id).entries]
    assert written == [str(year / "x.csv")]
    assert rec.deliveries[0]["status"] == "delivered"


def test_missing_setting_folder_skips_run(tmp_path, env):
    store, plat = env
    target = tmp_path / "gone"
    job = _with_outputs(
        make_job(tmp_path, [Step("A", py("open('ran.txt', 'w')"))]),
        OutputRule(source=str(tmp_path / "old"), kind="folder",
                   deliver_to=target, versions="history",
                   subfolder="{YYYY}", how="env:OUT_DIR",
                   setting_folder=tmp_path / "old"))
    rec = run(make_cfg(tmp_path, job), "j", "scheduled", store, plat)
    assert rec.outcome == "skipped"
    assert rec.reason == f"delivery folder missing: {target}"
    assert statuses(rec) == ["not_run"]
    assert not (tmp_path / "ran.txt").exists()
    assert not target.exists()
    assert store.read_written("j", rec.run_id) is None
    assert plat.notifications == [("Job: skipped", rec.reason)]


def test_delivery_failure_keeps_succeeded_and_notifies(tmp_path, env):
    store, plat = env
    target = tmp_path / "gone"
    job = _with_outputs(
        make_job(tmp_path, [Step("A", py(
            "import os; os.makedirs('out'); open('out/a.csv', 'w')"))]),
        OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                   deliver_to=target))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    reason = f"delivery folder missing: {target}"
    assert rec.deliveries[0]["status"] == "failed"
    assert rec.deliveries[0]["reason"] == reason
    assert plat.notifications == [("Job: output not delivered", reason)]
    assert not target.exists()


def test_failed_step_still_records_written(tmp_path, env):
    store, plat = env
    (tmp_path / "target").mkdir()
    job = _with_outputs(
        make_job(tmp_path, [Step("A", py(
            "import os, sys; os.makedirs('out'); open('out/a.csv', 'w'); "
            "sys.exit(1)"))]),
        OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                   deliver_to=tmp_path / "target"))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "failed"
    w = store.read_written("j", rec.run_id)
    assert [Path(e["path"]).name for e in w.entries] == ["a.csv"]
    assert rec.deliveries == []  # failed runs never deliver
    assert list((tmp_path / "target").iterdir()) == []


def test_post_check_failure_records_but_does_not_deliver(tmp_path, env):
    store, plat = env
    (tmp_path / "target").mkdir()
    job = _with_outputs(
        make_job(tmp_path, [Step("A", py(
            "import os; os.makedirs('out'); open('out/a.csv', 'w')"))],
            post=[Check("modified", "missing.txt")]),
        OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                   deliver_to=tmp_path / "target"))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "failed"
    assert store.read_written("j", rec.run_id).entries
    assert rec.deliveries == []
    assert list((tmp_path / "target").iterdir()) == []


def test_copy_rule_delivers_in_the_run(tmp_path, env):
    store, plat = env
    target = tmp_path / "target"
    target.mkdir()
    job = _with_outputs(
        make_job(tmp_path, [Step("A", py(
            "import os; os.makedirs('out', exist_ok=True); "
            "open('out/a.csv', 'w').write('new')"))]),
        OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                   deliver_to=target))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert (target / "a.csv").read_text() == "new"
    assert rec.deliveries[0]["status"] == "delivered"


def test_cancelled_run_records_written(tmp_path, env):
    store, plat = env
    job = make_job(tmp_path, [Step("A", py("open('a.txt', 'w')")),
                              Step("B", py("pass"))])
    orig = store.cancel_requested
    store.cancel_requested = lambda job_id, run_id: (
        (tmp_path / "a.txt").exists() or orig(job_id, run_id))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "cancelled"
    w = store.read_written("j", rec.run_id)
    assert "a.txt" in [Path(e["path"]).name for e in w.entries]


def test_no_new_data_records_nothing(tmp_path, env):
    store, plat = env
    (tmp_path / "in").mkdir()
    job = make_job(tmp_path, [Step("A", py("pass"))],
                   pre=[Check("new_file", "in/*.csv", "input")])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "no_new_data"
    assert store.read_written("j", rec.run_id) is None


@pytest.mark.parametrize("broken", ["record_written", "scan_job"])
def test_recording_errors_never_change_the_outcome(tmp_path, env, monkeypatch,
                                                   capsys, broken):
    store, plat = env

    def boom(*a, **k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(runner, broken, boom)
    job = make_job(tmp_path, [Step("A", py("pass"))])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert "disk on fire" in capsys.readouterr().out


def test_written_store_error_never_changes_the_outcome(tmp_path, env,
                                                       monkeypatch, capsys):
    store, plat = env
    target = tmp_path / "target"
    target.mkdir()

    def boom(*a, **k):
        raise OSError("share gone")

    monkeypatch.setattr(store, "write_written", boom)
    job = _with_outputs(
        make_job(tmp_path, [Step("A", py(
            "import os; os.makedirs('out'); open('out/a.csv', 'w')"))]),
        OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                   deliver_to=target))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert "share gone" in capsys.readouterr().out
    assert (target / "a.csv").exists()  # delivery still used the list


def test_delivery_beats_the_heartbeat(tmp_path, env, monkeypatch):
    store, plat = env
    saves = _spy_saves(store, monkeypatch)
    marks = {}

    def fake_deliver(job, written, run_start, plan, beat):
        marks["before"] = len(saves)
        beat()
        beat()
        marks["after"] = len(saves)
        return runner.Delivery([], [])

    monkeypatch.setattr(runner, "deliver", fake_deliver)
    job = make_job(tmp_path, [Step("A", py("pass"))])
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat,
              monotonic=ticker(100))
    assert rec.outcome == "succeeded", rec.reason
    assert marks["after"] - marks["before"] == 2


def _required_copy_job(tmp_path):
    (tmp_path / "target").mkdir()
    return _with_outputs(
        make_job(tmp_path, [Step("A", py(
            "import os; os.makedirs('out'); open('out/a.csv', 'w')"))]),
        OutputRule(source=str(tmp_path / "out" / "a.csv"), kind="file",
                   deliver_to=tmp_path / "target", required=True))


def test_recording_error_never_fails_a_required_rule(tmp_path, env,
                                                    monkeypatch, capsys):
    store, plat = env

    def boom(*a, **k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(runner, "record_written", boom)
    job = _required_copy_job(tmp_path)
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    reason = "could not record what the run wrote (disk on fire)"
    assert rec.deliveries[0]["status"] == "failed"
    assert rec.deliveries[0]["reason"] == reason
    assert plat.notifications == [("Job: output not delivered", reason)]
    assert "disk on fire" in capsys.readouterr().out


def test_cut_short_recording_never_fails_a_required_rule(tmp_path, env,
                                                        monkeypatch):
    store, plat = env
    monkeypatch.setattr(runner, "record_written",
                        lambda *a, **k: runner.Written([], "cap"))
    job = _required_copy_job(tmp_path)
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    assert rec.deliveries[0]["status"] == "failed"
    assert rec.deliveries[0]["reason"] == \
        "could not record what the run wrote (cap)"


def test_unreachable_folder_unrelated_to_a_required_rule_still_fails(
        tmp_path, env):
    store, plat = env
    job = replace(_required_copy_job(tmp_path),
                  steps=(Step("A", py("pass")),),
                  watch=(tmp_path / "offline" / "share",))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "failed"
    assert rec.reason == ("exited 0 but did not write: "
                          + str(tmp_path / "out" / "a.csv"))
    w = store.read_written("j", rec.run_id)
    assert w.unreachable == [str(tmp_path / "offline" / "share")]


def test_unreachable_folder_overlapping_a_required_rule_is_softened(
        tmp_path, env):
    store, plat = env
    (tmp_path / "target").mkdir()
    share = tmp_path / "offline" / "share"
    job = replace(
        _with_outputs(
            make_job(tmp_path, [Step("A", py("pass"))]),
            OutputRule(source=str(share / "a.csv"), kind="file",
                       deliver_to=tmp_path / "target", required=True)),
        watch=(share,))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded", rec.reason
    reason = f"could not record what the run wrote (unreachable: {share})"
    assert rec.deliveries[0]["status"] == "failed"
    assert rec.deliveries[0]["reason"] == reason
    assert plat.notifications == [("Job: output not delivered", reason)]


def test_month_file_failure_delivers_nothing(tmp_path, env):
    """The run fails because the new input was not renamed: no output of
    that run is delivered."""
    store, plat = env
    team = tmp_path / "team"
    team.mkdir()
    job = replace(_geduld(tmp_path), outputs=(
        OutputRule(source=str(tmp_path / "rename_step.py"), kind="file",
                   deliver_to=team),))
    (tmp_path / "in" / "export.xlsx").write_text("no date inside")
    (tmp_path / "rename_step.py").touch()  # written during the run
    rec = run(make_cfg(tmp_path, job), "g", "scheduled", store, plat)
    assert rec.outcome == "failed"
    assert rec.reason.startswith("new input not renamed")
    assert rec.deliveries == []
    assert list(team.iterdir()) == []


def test_recording_failure_without_message_is_named(tmp_path, env,
                                                    monkeypatch):
    store, plat = env

    def boom(*a, **kw):
        raise RuntimeError()

    monkeypatch.setattr(runner, "record_written", boom)
    job = _with_outputs(make_job(tmp_path, [Step("A", py("pass"))]),
                        OutputRule(source=str(tmp_path / "a.csv"),
                                   kind="file", deliver_to=tmp_path))
    rec = run(make_cfg(tmp_path, job), "j", "manual", store, plat)
    assert rec.outcome == "succeeded"
    assert rec.deliveries[0]["status"] == "failed"
    assert rec.deliveries[0]["reason"] == (
        "could not record what the run wrote (RuntimeError)")
