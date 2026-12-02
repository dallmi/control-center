import io
import shlex
import sys

from control_center import __main__ as cli
from control_center.runner import run_job as real_run_job
from tests.fakes import FakePlatform, write_config


def job_toml(job_id: str, code: str, schedule: str = "'manual'") -> str:
    cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
    return (
        "[[job]]\n"
        f"id = '{job_id}'\n"
        f"name = 'Job {job_id}'\n"
        f"cwd = '{{projects}}'\n"
        "period = 'day'\n"
        f"schedule = {schedule}\n"
        f"steps = [{{ name = 'Go', cmd = '''{cmd}''' }}]\n"
    )


def posix_build(step, settings):
    return step.cmd


def patch_run_job(monkeypatch):
    def run(cfg, job_id, trigger, store, platform, **kw):
        kw.pop("build", None)
        return real_run_job(cfg, job_id, trigger, store, platform,
                            build=posix_build, **kw)
    monkeypatch.setattr(cli, "run_job", run)


def test_init_creates_config_and_shortcut_once(tmp_path, capsys):
    (tmp_path / "jobs.example.toml").write_text("# example\n", encoding="utf-8")
    plat = FakePlatform()
    assert cli.main(["init"], platform=plat, app_dir=tmp_path) == 0
    assert (tmp_path / "jobs.toml").read_text(encoding="utf-8") == "# example\n"
    assert len(plat.shortcuts) == 1
    name, target, arguments, workdir = plat.shortcuts[0]
    assert name == "Control Center sign-in"
    assert arguments == "-m control_center remind"
    assert workdir == str(tmp_path)

    (tmp_path / "jobs.toml").write_text("# edited\n", encoding="utf-8")
    assert cli.main(["init"], platform=plat, app_dir=tmp_path) == 0
    assert (tmp_path / "jobs.toml").read_text(encoding="utf-8") == "# edited\n"
    assert "kept existing jobs.toml" in capsys.readouterr().out


def test_run_exit_codes(tmp_path, monkeypatch):
    patch_run_job(monkeypatch)
    write_config(tmp_path,
                 job_toml("ok", "print('fine')") + "\n"
                 + job_toml("bad", "import sys; sys.exit(3)"))
    plat = FakePlatform()
    assert cli.main(["run", "ok"], platform=plat, app_dir=tmp_path) == 0
    assert cli.main(["run", "bad"], platform=plat, app_dir=tmp_path) == 1


def test_run_none_result_is_success(tmp_path, monkeypatch):
    write_config(tmp_path, job_toml("ok", "print('fine')"))
    monkeypatch.setattr(cli, "run_job", lambda *a, **k: None)
    assert cli.main(["run", "ok", "--trigger", "scheduled"],
                    platform=FakePlatform(), app_dir=tmp_path) == 0


def test_config_error_notifies_and_exits_2(tmp_path, capsys):
    (tmp_path / "jobs.toml").write_text("[settings\n", encoding="utf-8")
    for argv in (["run", "x"], ["remind"], ["sync-schedules"]):
        plat = FakePlatform()
        assert cli.main(argv, platform=plat, app_dir=tmp_path) == 2
        assert plat.notifications[0][0] == "Control Center: configuration error"
        assert "invalid TOML" in plat.notifications[0][1]
        assert "invalid TOML" in capsys.readouterr().out


def test_unknown_job_is_config_error(tmp_path):
    write_config(tmp_path, job_toml("ok", "print('fine')"))
    plat = FakePlatform()
    assert cli.main(["run", "nope"], platform=plat, app_dir=tmp_path) == 2
    assert plat.notifications[0][0] == "Control Center: configuration error"


def test_remind_syncs_schedules_first(tmp_path):
    write_config(tmp_path, job_toml(
        "daily", "print('x')",
        schedule="{ days = 'daily', times = ['07:30'] }"))
    plat = FakePlatform()
    assert cli.main(["remind"], platform=plat, app_dir=tmp_path) == 0
    assert sorted(plat.tasks) == ["CC-daily", "CC-remind"]


def test_remind_continues_when_sync_fails(tmp_path):
    write_config(tmp_path, job_toml("ok", "print('x')"))
    plat = FakePlatform()

    def boom(spec):
        raise RuntimeError("registering failed")
    plat.register_task = boom
    assert cli.main(["remind"], platform=plat, app_dir=tmp_path) == 0
    assert plat.notifications == [
        ("Control Center: scheduling error", "registering failed")]


def test_sync_schedules_prints_result(tmp_path, capsys):
    write_config(tmp_path, job_toml(
        "daily", "print('x')",
        schedule="{ days = 'daily', times = ['07:30'] }"))
    plat = FakePlatform()
    assert cli.main(["sync-schedules"], platform=plat, app_dir=tmp_path) == 0
    out = capsys.readouterr().out
    assert "registered: CC-daily, CC-remind" in out
    assert "removed: -" in out


def test_sync_schedules_prints_ui_error(tmp_path, capsys):
    write_config(tmp_path, job_toml("ok", "print('x')"))
    (tmp_path / "jobs.ui.toml").write_text("[[job]]\nid = ",
                                           encoding="utf-8")
    plat = FakePlatform()
    assert cli.main(["sync-schedules"], platform=plat, app_dir=tmp_path) == 0
    out = capsys.readouterr().out
    assert "warning: jobs.ui.toml: " in out


def test_sync_schedules_runtime_error_exits_1(tmp_path, capsys):
    write_config(tmp_path, job_toml("ok", "print('x')"))
    plat = FakePlatform()

    def boom(spec):
        raise RuntimeError("registering failed")
    plat.register_task = boom
    assert cli.main(["sync-schedules"], platform=plat, app_dir=tmp_path) == 1
    assert "registering failed" in capsys.readouterr().out
    assert plat.notifications[0][0] == "Control Center: scheduling error"


def test_build_for_os_selects_builder():
    from control_center.commands import build_command
    from control_center.config import Step
    assert cli._build_for_os("nt") is build_command
    posix = cli._build_for_os("posix")
    assert posix(Step("s", "echo hi"), None) == "echo hi"


# ------------------------------------------------ catch-all (final review)

def _raise(exc):
    def f(*a, **k):
        raise exc
    return f


def test_run_crash_notifies_logs_and_exits_1(tmp_path, monkeypatch):
    write_config(tmp_path, job_toml("ok", "print('fine')"))
    monkeypatch.setattr(cli, "run_job", _raise(OSError("share gone")))
    plat = FakePlatform()
    assert cli.main(["run", "ok"], platform=plat, app_dir=tmp_path) == 1
    assert plat.notifications == [
        ("Control Center: ok could not run", "OSError: share gone")]
    log = (tmp_path / "state" / "cli-errors.log").read_text(encoding="utf-8")
    assert "Traceback" in log and "OSError: share gone" in log
    assert log.startswith("=== 20")  # timestamped entry


def test_remind_crash_notifies_logs_and_exits_1(tmp_path, monkeypatch):
    write_config(tmp_path, job_toml("ok", "print('fine')"))
    monkeypatch.setattr(cli, "remind", _raise(KeyError("x")))
    plat = FakePlatform()
    assert cli.main(["remind"], platform=plat, app_dir=tmp_path) == 1
    assert plat.notifications == [
        ("Control Center: remind could not run", "KeyError: 'x'")]
    assert "KeyError" in (tmp_path / "state" / "cli-errors.log").read_text(
        encoding="utf-8")


def test_crash_log_failure_never_raises(tmp_path, monkeypatch):
    write_config(tmp_path, job_toml("ok", "print('fine')"))
    (tmp_path / "state").write_text("a file, so no log can go below it")
    monkeypatch.setattr(cli, "run_job", _raise(RuntimeError("boom")))
    plat = FakePlatform()
    assert cli.main(["run", "ok"], platform=plat, app_dir=tmp_path) == 1
    assert plat.notifications[0][0] == "Control Center: ok could not run"


def test_crash_report_survives_unencodable_stdout(tmp_path, monkeypatch):
    write_config(tmp_path, job_toml("ok", "print('fine')"))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(
        io.BytesIO(), encoding="cp1252", errors="strict"))
    monkeypatch.setattr(cli, "run_job", _raise(RuntimeError("bad \u2192 char")))
    plat = FakePlatform()
    assert cli.main(["run", "ok"], platform=plat, app_dir=tmp_path) == 1
    assert plat.notifications
    assert (tmp_path / "state" / "cli-errors.log").exists()


def test_scheduled_trigger_reaches_run_job(tmp_path, monkeypatch):
    write_config(tmp_path, job_toml("ok", "print('fine')"))
    seen = []
    monkeypatch.setattr(cli, "run_job",
                        lambda cfg, job, trigger, *a, **k:
                        seen.append((job, trigger)))
    assert cli.main(["run", "ok", "--trigger", "scheduled"],
                    platform=FakePlatform(), app_dir=tmp_path) == 0
    assert cli.main(["run", "ok"], platform=FakePlatform(),
                    app_dir=tmp_path) == 0
    assert seen == [("ok", "scheduled"), ("ok", "manual")]


def test_no_command_serves(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_serve",
                        lambda args, *rest:
                        seen.append(args.no_browser) or 0)
    assert cli.main([], platform=FakePlatform(), app_dir=tmp_path) == 0
    assert seen == [False]


def test_scheduling_error_is_logged(tmp_path):
    write_config(tmp_path, job_toml("ok", "print('x')"))
    plat = FakePlatform()

    def boom(spec):
        raise RuntimeError("registering failed")
    plat.register_task = boom
    assert cli.main(["remind"], platform=plat, app_dir=tmp_path) == 0
    log = (tmp_path / "state" / "cli-errors.log").read_text(encoding="utf-8")
    assert "scheduling error" in log and "registering failed" in log


# ------------------------------------------------------------ test install

from control_center.testmode import NoTaskPlatform, is_test_install  # noqa: E402


SCHED = "{ days = 'business', times = ['07:30'] }"


def _test_app(tmp_path, schedule=SCHED):
    (tmp_path / "TEST_INSTALL").write_text("x", encoding="utf-8")
    (tmp_path / "jobs.example.toml").write_text("# example\n", encoding="utf-8")
    write_config(tmp_path, job_toml("a", "print(1)", schedule),
                 settings_extra="port = 8800")


def test_is_test_install(tmp_path):
    assert not is_test_install(tmp_path)
    (tmp_path / "TEST_INSTALL").write_text("x")
    assert is_test_install(tmp_path)


def test_no_task_platform_blocks_tasks_and_delegates(tmp_path):
    inner = FakePlatform()
    plat = NoTaskPlatform(inner)
    plat.register_task(object())
    plat.delete_task("CC-a")
    plat.create_startup_shortcut(name="n", target="t", arguments="a",
                                 workdir="w")
    assert plat.list_tasks("CC-") == []
    assert inner.tasks == {} and inner.deleted == [] and inner.shortcuts == []
    plat.notify("t", "b")
    assert inner.notifications == [("t", "b")]
    assert plat.computer_name() == inner.computer_name()


def test_test_install_never_touches_tasks(tmp_path, monkeypatch, capsys):
    _test_app(tmp_path)
    inner = FakePlatform()
    inner.tasks["CC-live"] = object()  # a live task must survive
    from control_center import server as srv
    seen = {}

    class Stop(Exception):
        pass

    def fake_make_server(app_dir, platform, port=None, **kw):
        seen.update(port=port, platform=platform, **kw)
        raise Stop

    monkeypatch.setattr(srv, "make_server", fake_make_server)
    try:
        cli.main(["serve", "--no-browser"], platform=inner, app_dir=tmp_path)
    except Stop:
        pass
    assert isinstance(seen["platform"], NoTaskPlatform)
    assert seen["port"] == 8801
    assert seen["test_install"] is True
    assert cli.main(["remind"], platform=inner, app_dir=tmp_path) == 0
    assert cli.main(["sync-schedules"], platform=inner, app_dir=tmp_path) == 0
    assert capsys.readouterr().out.count("test install: not scheduled") == 2
    assert cli.main(["init"], platform=inner, app_dir=tmp_path) == 0
    assert list(inner.tasks) == ["CC-live"]
    assert inner.deleted == [] and inner.shortcuts == []


def test_live_serve_passes_flags_and_syncs(tmp_path, monkeypatch):
    write_config(tmp_path, job_toml("a", "print(1)", SCHED),
                 settings_extra="port = 8800")
    inner = FakePlatform()
    from control_center import server as srv
    seen = {}

    class Stop(Exception):
        pass

    def fake_make_server(app_dir, platform, port=None, **kw):
        seen.update(port=port, **kw)
        raise Stop

    monkeypatch.setattr(srv, "make_server", fake_make_server)
    try:
        cli.main(["serve", "--no-browser"], platform=inner, app_dir=tmp_path)
    except Stop:
        pass
    assert seen["port"] == 8800 and seen["test_install"] is False
    assert "CC-a" in inner.tasks


def test_cli_converts_before_loading(tmp_path, monkeypatch):
    (tmp_path / "jobs.toml").write_text(
        "[settings]\n"
        f"projects = '{tmp_path}'\n"
        "conda_root = 'D:\\Tools\\Anaconda'\nconda_env = 'Analytics'\n\n"
        + job_toml("a", "print(1)"), encoding="utf-8")
    patch_run_job(monkeypatch)
    plat = FakePlatform()
    assert cli.main(["run", "a"], platform=plat, app_dir=tmp_path) == 0
    text = (tmp_path / "jobs.toml").read_text(encoding="utf-8")
    assert text.startswith("# jobs.toml - written by the Control Center page")
    assert (tmp_path / "state" / "backup").is_dir()
    log = (tmp_path / "state" / "conversion.log").read_text(encoding="utf-8")
    assert "converted" in log


def test_no_conversion_without_jobs_toml(tmp_path):
    plat = FakePlatform()
    assert cli.main(["sync-schedules"], platform=plat, app_dir=tmp_path) == 2
    assert not (tmp_path / "state" / "conversion.log").exists()


def test_conversion_log_writes_block_and_survives_failure(tmp_path):
    from control_center.convert import ConversionResult
    res = ConversionResult("failed", "boom", ["jobs-before-page-1.toml"])
    cli._log_conversion(res, tmp_path / "state")
    log = (tmp_path / "state" / "conversion.log").read_text(encoding="utf-8")
    assert "failed" in log and "boom" in log and "jobs-before-page-1" in log
    blocker = tmp_path / "blocked"
    blocker.write_text("a file, not a folder")
    cli._log_conversion(res, blocker)  # must not raise


def _serve_conversion(tmp_path, monkeypatch):
    """What serve hands make_server as `conversion`."""
    from control_center import server as srv
    seen = {}

    class Stop(Exception):
        pass

    def fake_make_server(app_dir, platform, port=None, **kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(srv, "make_server", fake_make_server)
    try:
        cli.main(["serve", "--no-browser"], platform=FakePlatform(),
                 app_dir=tmp_path)
    except Stop:
        pass
    return seen["conversion"]


def test_serve_shows_a_conversion_a_scheduled_run_made(tmp_path, monkeypatch):
    """A run converted before serve started: serve finds the file done and
    hands the page the logged conversion instead."""
    (tmp_path / "jobs.toml").write_text(
        "[settings]\n"
        f"projects = '{tmp_path}'\n"
        "conda_root = 'D:\\Tools\\Anaconda'\nconda_env = 'Analytics'\n\n"
        + job_toml("a", "print(1)"), encoding="utf-8")
    patch_run_job(monkeypatch)
    assert cli.main(["run", "a"], platform=FakePlatform(),
                    app_dir=tmp_path) == 0
    backups = sorted(p.name for p in (tmp_path / "state" / "backup").iterdir()
                     if "before-page" in p.name)
    conv = _serve_conversion(tmp_path, monkeypatch)
    assert conv.state == "converted"
    assert conv.backups == backups and conv.logged


def test_logged_conversion_takes_the_newest_converted_or_failed(tmp_path):
    from control_center.convert import ConversionResult
    state_root = tmp_path / "state"
    assert cli._logged_conversion(state_root) is None
    cli._log_conversion(ConversionResult(
        "converted", backups=["jobs-before-page-1.toml"]), state_root)
    cli._log_conversion(ConversionResult(
        "failed", "jobs.toml was converted, but\nit could not be put back",
        ["jobs-before-page-2.toml", "jobs.ui-before-page-2.toml"]),
        state_root)
    cli._log_conversion(ConversionResult("busy", "another process"),
                        state_root)
    got = cli._logged_conversion(state_root)
    assert got.state == "failed"
    assert got.message == "jobs.toml was converted, but\nit could not be put back"
    assert got.backups == ["jobs-before-page-2.toml",
                           "jobs.ui-before-page-2.toml"]
    assert got.logged
    cli._log_conversion(ConversionResult(
        "converted", backups=["jobs-before-page-3.toml"]), state_root)
    got = cli._logged_conversion(state_root)
    assert (got.state, got.message, got.backups) == (
        "converted", "", ["jobs-before-page-3.toml"])


def test_serve_without_a_logged_conversion_passes_done(tmp_path, monkeypatch):
    from control_center.config import PAGE_HEADER
    path = write_config(tmp_path, job_toml("a", "print(1)"))
    path.write_text(PAGE_HEADER + path.read_text(encoding="utf-8"),
                    encoding="utf-8")
    conv = _serve_conversion(tmp_path, monkeypatch)
    assert conv.state == "done"


def test_cli_deliver_exit_codes(tmp_path, capsys):
    import os
    from datetime import datetime
    from control_center.delivery import Written
    from control_center.state import StateStore, machine_id
    src = tmp_path / "out" / "a.csv"
    src.parent.mkdir()
    src.write_text("x")
    target = tmp_path / "T"
    write_config(tmp_path, (
        job_toml("j", "pass") +
        "outputs = [{ source = '" + str(src) + "', kind = 'file', "
        "deliver_to = '" + str(target) + "' }]\n"))
    plat = FakePlatform()
    store = StateStore(tmp_path / "state", machine_id(plat.computer_name()),
                       plat.pid_alive)
    rec = store.new_run("j", "manual", ["Go"], 1, datetime(2027, 1, 15, 9))
    rec.outcome = "succeeded"
    rec.deliveries = [{"rule": 0, "status": "failed", "target": str(target),
                       "files": 0, "reason": "delivery folder missing",
                       "key": f"file|{src}|copy|{target}"}]
    store.save(rec)
    store.write_written("j", rec.run_id, Written(
        [{"path": str(src), "size": 1, "mtime": "2027-01-15T09:31:00"}]))
    args = ["deliver", "j", rec.run_id]
    assert cli.main(args, platform=plat, app_dir=tmp_path) == 1
    assert "failed" in capsys.readouterr().out
    target.mkdir()
    assert cli.main(args, platform=plat, app_dir=tmp_path) == 0
    assert "delivered" in capsys.readouterr().out
    assert (target / "a.csv").read_text() == "x"
    assert os.path.exists(target / "a.csv")


def test_cli_deliver_after_the_rule_was_removed(tmp_path, capsys):
    """The failed item's rule is gone: nothing is delivered, no crash."""
    from datetime import datetime
    from control_center.delivery import Written
    from control_center.state import StateStore, machine_id
    src = tmp_path / "out" / "a.csv"
    src.parent.mkdir()
    src.write_text("x")
    target = tmp_path / "T"
    target.mkdir()
    write_config(tmp_path, job_toml("j", "pass"))  # no outputs any more
    plat = FakePlatform()
    store = StateStore(tmp_path / "state", machine_id(plat.computer_name()),
                       plat.pid_alive)
    rec = store.new_run("j", "manual", ["Go"], 1, datetime(2027, 1, 15, 9))
    rec.outcome = "succeeded"
    rec.deliveries = [{"rule": 0, "status": "failed", "target": str(target),
                       "files": 0, "reason": "delivery folder missing",
                       "key": f"file|{src}|copy|{target}"}]
    store.save(rec)
    store.write_written("j", rec.run_id, Written(
        [{"path": str(src), "size": 1, "mtime": "2027-01-15T09:31:00"}]))
    assert cli.main(["deliver", "j", rec.run_id], platform=plat,
                    app_dir=tmp_path) == 0
    assert not (target / "a.csv").exists()
    assert "Traceback" not in capsys.readouterr().out
