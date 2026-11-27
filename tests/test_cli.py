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
                        lambda args, platform, app_dir:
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
