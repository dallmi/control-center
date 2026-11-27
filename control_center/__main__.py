"""Command line: python -m control_center serve|run|remind|sync-schedules|init.

Without a command it serves (a double-clicked control-center.cmd opens the UI).
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

from control_center.commands import build_command, inner_command
from control_center.config import Config, ConfigError, load_config
from control_center.platform import Platform, current_platform, log_error
from control_center.remind import remind
from control_center.runner import run_job
from control_center.scheduler import SyncResult, sync_schedules, task_python
from control_center.state import StateStore, machine_id

OK_OUTCOMES = ("succeeded", "no_new_data")
SHORTCUT_NAME = "Control Center sign-in"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="control_center")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("serve", help="start the local web UI")
    s.add_argument("--no-browser", action="store_true")
    r = sub.add_parser("run", help="run one job once")
    r.add_argument("job")
    r.add_argument("--trigger", choices=("manual", "scheduled"),
                   default="manual")
    sub.add_parser("remind", help="sync schedules, then show the reminder")
    sub.add_parser("sync-schedules", help="register jobs with Task Scheduler")
    sub.add_parser("init", help="create jobs.toml and the sign-in shortcut")
    return p


def _build_for_os(os_name: str):
    """Step command builder: the default on Windows; on a POSIX dev machine
    the bare inner command, so no cmd.exe is needed."""
    if os_name == "nt":
        return build_command
    return lambda step, settings: inner_command(step)


def _sync(cfg: Config, platform: Platform, app_dir: Path) -> SyncResult:
    return sync_schedules(cfg, platform, Path(sys.executable), app_dir)


def _scheduling_error(platform: Platform, err: Exception,
                      state_root: Path) -> None:
    print(f"scheduling error: {err}")
    try:
        log_error(state_root, "scheduling error", str(err))
    except Exception:
        pass
    platform.notify("Control Center: scheduling error", str(err))


def _crashed(platform: Platform, state_root: Path, what: str,
             err: Exception) -> int:
    """Report an unexpected error of a run or the reminder. Under pythonw
    nobody sees a console, so: a notification plus a traceback appended to
    state/cli-errors.log. Never raises."""
    text = "".join(traceback.format_exception(err))
    try:
        # a no-op under pythonw (stdout is None); under a cp1252 stdout a
        # non-encodable character raises, which must not stop the log/notify
        print(text)
    except Exception:
        pass
    try:
        state_root.mkdir(parents=True, exist_ok=True)
        with open(state_root / "cli-errors.log", "a", encoding="utf-8") as f:
            f.write(f"=== {datetime.now().isoformat(timespec='seconds')} "
                    f"{what}\n{text}\n")
    except Exception:
        pass
    try:
        platform.notify(f"Control Center: {what} could not run",
                        f"{type(err).__name__}: {err}")
    except Exception:
        pass
    return 1


def _init(platform: Platform, app_dir: Path) -> int:
    jobs = app_dir / "jobs.toml"
    if jobs.exists():
        print("kept existing jobs.toml")
    else:
        shutil.copyfile(app_dir / "jobs.example.toml", jobs)
        print("created jobs.toml from jobs.example.toml - edit it before use")
    platform.create_startup_shortcut(
        name=SHORTCUT_NAME,
        target=str(task_python(Path(sys.executable))),
        arguments="-m control_center remind",
        workdir=str(app_dir))
    print(f"startup shortcut '{SHORTCUT_NAME}' created")
    return 0


def _serve(args, platform: Platform, app_dir: Path) -> int:
    port = 8790
    try:
        cfg = load_config(app_dir / "jobs.toml")
    except ConfigError as err:
        print(f"configuration error: {err}")  # the server shows it as well
    else:
        port = cfg.settings.port
        try:
            _sync(cfg, platform, app_dir)
        except RuntimeError as err:
            _scheduling_error(platform, err, app_dir / "state")
    from control_center.server import make_server
    server = make_server(app_dir, platform, port=port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Control Center at {url}")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None, *, platform: Platform | None = None,
         app_dir: Path | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    args = _parser().parse_args(argv or ["serve"])
    app_dir = Path(app_dir) if app_dir else Path(__file__).resolve().parent.parent
    state_root = app_dir / "state"
    platform = platform or current_platform(state_root)
    store = StateStore(root=state_root,
                       machine=machine_id(platform.computer_name()),
                       pid_alive=platform.pid_alive)

    if args.command == "init":
        return _init(platform, app_dir)
    if args.command == "serve":
        return _serve(args, platform, app_dir)

    try:
        cfg = load_config(app_dir / "jobs.toml")
        if args.command == "run":
            rec = run_job(cfg, args.job, args.trigger, store, platform,
                          build=_build_for_os(os.name))
            if rec is None or rec.outcome in OK_OUTCOMES:
                return 0
            return 1
        if args.command == "remind":
            try:
                _sync(cfg, platform, app_dir)
            except RuntimeError as err:
                _scheduling_error(platform, err, state_root)
            remind(cfg, store, platform, datetime.now())
            return 0
        # sync-schedules
        try:
            result = _sync(cfg, platform, app_dir)
        except RuntimeError as err:
            _scheduling_error(platform, err, state_root)
            return 1
        print("registered: " + (", ".join(result.registered) or "-"))
        print("removed: " + (", ".join(result.removed) or "-"))
        if cfg.ui_error:
            print(f"warning: {cfg.ui_error}")
        return 0
    except ConfigError as err:
        print(f"configuration error: {err}")
        platform.notify("Control Center: configuration error", str(err))
        return 2
    except Exception as err:
        if args.command not in ("run", "remind"):
            raise  # interactive commands show the traceback in the console
        what = args.job if args.command == "run" else "remind"
        return _crashed(platform, state_root, what, err)


if __name__ == "__main__":
    sys.exit(main())
