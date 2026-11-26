import os
import shlex
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from control_center import runner, state
from control_center.checks import fingerprint
from control_center.config import Check, Config, Job, Schedule, Settings, Step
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
    assert store.read_seen("j") == {fingerprint(src)}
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
