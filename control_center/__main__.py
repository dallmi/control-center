"""Command line: python -m control_center serve|run|remind|sync-schedules|init.

Without a command it serves (a double-clicked control-center.cmd opens the UI).
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

from control_center.commands import build_command, inner_command
from control_center.convert import ConversionResult, convert_if_needed
from control_center.config import Config, ConfigError, load_config
from control_center.delivery import redeliver
from control_center.platform import Platform, current_platform, log_error
from control_center.remind import remind
from control_center.runner import run_job
from control_center.scheduler import SyncResult, sync_schedules, task_python
from control_center.state import StateStore, machine_id
from control_center.testmode import NoTaskPlatform, is_test_install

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
    d = sub.add_parser("deliver", help="deliver a run's failed outputs again")
    d.add_argument("job")
    d.add_argument("run_id")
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


def _log_conversion(result: ConversionResult, state_root: Path) -> None:
    """Append a conversion result that is not "done" to
    state/conversion.log so a one-time message survives restarts.
    A failure to write the log never stops the command."""
    try:
        state_root.mkdir(parents=True, exist_ok=True)
        with open(state_root / "conversion.log", "a", encoding="utf-8") as f:
            f.write(f"=== {datetime.now().isoformat(timespec='seconds')} "
                    f"{result.state}\n{result.message}\n")
            if result.backups:
                f.write("backups: " + ", ".join(result.backups) + "\n")
            f.write("\n")
    except Exception:
        pass


def _logged_conversion(state_root: Path) -> ConversionResult | None:
    """The newest "converted" or "failed" entry of state/conversion.log,
    or None. Each entry is a block written by _log_conversion:
    "=== <time> <state>", the message lines, an optional "backups: " line
    and a blank line. Never raises."""
    try:
        text = (state_root / "conversion.log").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    found = None
    for block in re.split(r"(?m)^=== ", text)[1:]:
        lines = block.rstrip("\n").split("\n")
        head = lines[0].split(" ")
        if len(head) != 2 or head[1] not in ("converted", "failed"):
            continue
        body, backups = lines[1:], []
        if body and body[-1].startswith("backups: "):
            backups = body.pop()[len("backups: "):].split(", ")
        found = ConversionResult(head[1], "\n".join(body), backups,
                                 logged=head[0])
    return found


def _convert(app_dir: Path, store: StateStore) -> ConversionResult | None:
    """Convert a hand-written jobs.toml once, before the config is loaded.
    Skipped when there is no jobs.toml yet (fresh install before init)."""
    if not (app_dir / "jobs.toml").exists():
        return None
    result = convert_if_needed(app_dir, store, datetime.now())
    if result.state != "done":
        print(f"conversion {result.state}: {result.message}")
        _log_conversion(result, app_dir / "state")
    return result


def _init(platform: Platform, app_dir: Path, test_install: bool = False) -> int:
    jobs = app_dir / "jobs.toml"
    if jobs.exists():
        print("kept existing jobs.toml")
    else:
        shutil.copyfile(app_dir / "jobs.example.toml", jobs)
        print("created jobs.toml from jobs.example.toml - next: start serve and set the Projects folder in Settings")
    if test_install:
        print("test install: no startup shortcut created")
        return 0
    platform.create_startup_shortcut(
        name=SHORTCUT_NAME,
        target=str(task_python(Path(sys.executable))),
        arguments="-m control_center remind",
        workdir=str(app_dir))
    print(f"startup shortcut '{SHORTCUT_NAME}' created")
    return 0


def _serve(args, platform: Platform, app_dir: Path, store: StateStore,
           test_install: bool = False) -> int:
    port = 8790
    conversion = _convert(app_dir, store)
    if conversion is not None and conversion.state == "done":
        # a scheduled run or the reminder may have converted first: the
        # page shows that conversion until it is dismissed there
        conversion = _logged_conversion(app_dir / "state") or conversion
    try:
        cfg = load_config(app_dir / "jobs.toml")
    except ConfigError as err:
        print(f"configuration error: {err}")  # the server shows it as well
    else:
        port = cfg.settings.port
        if not test_install:
            try:
                _sync(cfg, platform, app_dir)
            except RuntimeError as err:
                _scheduling_error(platform, err, app_dir / "state")
    if test_install:
        port += 1
    from control_center.server import make_server
    server = make_server(app_dir, platform, port=port,
                         test_install=test_install, conversion=conversion)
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


def _deliver(cfg: Config, args, store: StateStore, platform: Platform) -> int:
    """Deliver a run's failed outputs again; 0 when none is left failed."""
    job = cfg.job(args.job)
    try:
        before = store.get(args.job, args.run_id, datetime.now())
    except FileNotFoundError:
        print(f"{args.job}: unknown run {args.run_id}")
        return 1
    again = {d["rule"] for d in before.deliveries
             if d.get("status") == "failed"}
    rec = redeliver(cfg, args.job, args.run_id, store, platform)
    if rec is None:
        return 1
    for d in rec.deliveries:
        if d["rule"] in again:
            source = job.outputs[d["rule"]].source
            line = f"{source}: {d['status']} -> {d['target']}"
            print(line + (f" ({d['reason']})" if d["reason"] else ""))
    return 1 if any(d.get("status") == "failed"
                    for d in rec.deliveries) else 0


def main(argv: list[str] | None = None, *, platform: Platform | None = None,
         app_dir: Path | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    args = _parser().parse_args(argv or ["serve"])
    app_dir = Path(app_dir) if app_dir else Path(__file__).resolve().parent.parent
    state_root = app_dir / "state"
    platform = platform or current_platform(state_root)
    test_install = is_test_install(app_dir)
    if test_install:
        platform = NoTaskPlatform(platform)
    store = StateStore(root=state_root,
                       machine=machine_id(platform.computer_name()),
                       pid_alive=platform.pid_alive)

    if args.command == "init":
        return _init(platform, app_dir, test_install)
    if args.command == "serve":
        return _serve(args, platform, app_dir, store, test_install)

    try:
        _convert(app_dir, store)
        cfg = load_config(app_dir / "jobs.toml")
        if args.command == "run":
            rec = run_job(cfg, args.job, args.trigger, store, platform,
                          build=_build_for_os(os.name))
            if rec is None or rec.outcome in OK_OUTCOMES:
                return 0
            return 1
        if args.command == "deliver":
            return _deliver(cfg, args, store, platform)
        if args.command == "remind":
            if test_install:
                print("test install: not scheduled")
                return 0
            try:
                _sync(cfg, platform, app_dir)
            except RuntimeError as err:
                _scheduling_error(platform, err, state_root)
            remind(cfg, store, platform, datetime.now())
            return 0
        # sync-schedules
        if test_install:
            print("test install: not scheduled")
            return 0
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
        if args.command not in ("run", "remind", "deliver"):
            raise  # interactive commands show the traceback in the console
        what = args.job if args.command in ("run", "deliver") else "remind"
        return _crashed(platform, state_root, what, err)


if __name__ == "__main__":
    sys.exit(main())
