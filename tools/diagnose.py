"""One-shot diagnosis: does the Control Center work when Task Scheduler
starts it in the background (pythonw, no console), not only by hand?

Copy this file next to control-center.cmd (the folder holding jobs.toml and
the control_center package) and run it once with the same interpreter:

    python diagnose.py

It runs the same checks twice - here in the console, and inside a temporary
scheduled task started right away (CCDiag-worker, deleted afterwards) - and
prints one compact table, small enough for a single photo. The full text is
also written to diagnose.txt next to this file.

Side effects, all harmless: the CC-* tasks are re-registered from jobs.toml
(what every start of the Control Center does), a dummy task CCDiag-dummy is
created and deleted, and two test notifications appear.
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

WORKER_TASK = "CCDiag-worker"
DUMMY_TASK = "CCDiag-dummy"
WAIT_SECONDS = 180


def _short(text, n=34):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 2] + ".."


def _check(name, fn, results):
    t0 = time.monotonic()
    try:
        ok, detail = fn()
    except BaseException as e:  # noqa: BLE001 - report everything
        ok, detail = False, f"{type(e).__name__}: {e}"
        results.setdefault("_tracebacks", {})[name] = traceback.format_exc()
    secs = time.monotonic() - t0
    if secs >= 5:
        detail = f"{detail} ({secs:.0f}s)"
    results[name] = {"ok": bool(ok), "detail": str(detail)}


def run_checks(context):
    """All checks in this process; returns {name: {ok, detail}}."""
    from control_center.platform import (TaskSpec, TaskTrigger,
                                         WindowsPlatform, toast_script)
    plat = WindowsPlatform(state_root=HERE / "state")
    res = {}

    def handles():
        h = ctypes.windll.kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        return True, f"stdin={'None' if sys.stdin is None else 'ok'} h={h}"

    def sub_default():
        r = plat._run(["cmd", "/c", "echo ok"])
        return r.returncode == 0 and "ok" in r.stdout, f"rc={r.returncode}"

    def sub_devnull():
        r = subprocess.run(["cmd", "/c", "echo ok"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0 and "ok" in r.stdout, f"rc={r.returncode}"

    def powershell():
        r = plat._run_ps("Write-Output 'ps-ok'")
        out = (r.stdout or "") + (r.stderr or "")
        return r.returncode == 0 and "ps-ok" in out, f"rc={r.returncode} {out}"

    def toast():
        s = toast_script("Control Center diagnose", f"test from {context}")
        s = s.replace("    $notifier.Show($toast)",
                      "    $notifier.Show($toast)\n    Write-Output 'toast-shown'")
        s = s.replace("} catch {",
                      "} catch {\n    Write-Output ('toast-error: ' + "
                      "$_.Exception.Message)", 1)
        r = plat._run_ps(s)
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        return "toast-shown" in out, f"rc={r.returncode} {out or '(no output)'}"

    def list_tasks():
        names = plat.list_tasks("CC-")
        return bool(names), f"{len(names)}: {','.join(n[3:] for n in names)}"

    def register_delete():
        spec = TaskSpec(name=DUMMY_TASK, execute="cmd.exe",
                        arguments="/c exit 0", workdir=str(HERE),
                        triggers=(TaskTrigger("daily", "23:59"),))
        plat.register_task(spec)
        plat.delete_task(DUMMY_TASK)
        return True, "ok"

    def reminder():
        from control_center.config import load_config
        from control_center.remind import reminder_lines
        from control_center.state import StateStore, machine_id
        cfg = load_config(HERE / "jobs.toml")
        store = StateStore(root=HERE / "state",
                           machine=machine_id(plat.computer_name()),
                           pid_alive=plat.pid_alive)
        lines = reminder_lines(cfg, store, datetime.now(), None)
        return True, f"{len(lines)} line(s)"

    def full_sync():
        from control_center.config import load_config
        from control_center.scheduler import sync_schedules
        cfg = load_config(HERE / "jobs.toml")
        r = sync_schedules(cfg, plat, Path(sys.executable), HERE)
        return True, f"reg {len(r.registered)} rm {','.join(r.removed) or '-'}"

    for name, fn in [("std handles", handles), ("subprocess", sub_default),
                     ("subproc+devnull", sub_devnull), ("powershell", powershell),
                     ("toast", toast), ("list tasks", list_tasks),
                     ("register+delete", register_delete),
                     ("config+reminder", reminder), ("full sync", full_sync)]:
        _check(name, fn, res)
    return res


def worker(out_path):
    try:
        res = run_checks("scheduled task")
        res["_python"] = sys.executable
    except BaseException:  # noqa: BLE001
        res = {"_fatal": traceback.format_exc()}
    Path(out_path).write_text(json.dumps(res), encoding="utf-8")


def _ps(plat, script):
    r = plat._run_ps(script)
    return ((r.stdout or "") + (r.stderr or "")).strip()


def main():
    from control_center.platform import TaskSpec, TaskTrigger, WindowsPlatform
    from control_center.scheduler import task_python
    plat = WindowsPlatform(state_root=HERE / "state")
    out = []
    say = out.append
    say(f"Control Center diagnose {datetime.now():%d.%m.%Y %H:%M}  "
        f"Python {sys.version.split()[0]}")

    # what the real reminder task looks like and what it left behind
    info = _ps(plat, (
        "$t = Get-ScheduledTask -TaskName 'CC-remind' -ErrorAction Stop; "
        "$i = $t | Get-ScheduledTaskInfo; $a = $t.Actions[0]; "
        "'{0} {1} | last {2:dd.MM. HH:mm} 0x{3:X}' -f "
        "(Split-Path $a.Execute -Leaf), $a.Arguments, $i.LastRunTime, "
        "$i.LastTaskResult; 'wd ' + $a.WorkingDirectory"))
    for line in info.splitlines()[:2]:
        say("CC-remind: " + _short(line, 70))
    say("this folder: " + _short(str(HERE), 66))
    state = HERE / "state"
    rj = state / "remind.json"
    last = "missing"
    if rj.exists():
        try:
            last = json.loads(rj.read_text(encoding="utf-8")).get("last_remind", "?")
        except ValueError:
            last = "unreadable"
    log = state / "cli-errors.log"
    say(f"last reminder finished: {last}   cli-errors.log: "
        f"{f'{log.stat().st_size} bytes' if log.exists() else 'missing'}")

    print("checking in this console ...", flush=True)
    here = run_checks("console")

    print("checking inside a scheduled task (up to 3 min) ...", flush=True)
    result_file = HERE / "diagnose-worker.json"
    if result_file.exists():
        result_file.unlink()
    spec = TaskSpec(name=WORKER_TASK,
                    execute=str(task_python(Path(sys.executable))),
                    arguments=f'"{Path(__file__).resolve()}" --worker '
                              f'"{result_file}"',
                    workdir=str(HERE),
                    triggers=(TaskTrigger("daily", "23:59"),))
    task = {}
    try:
        plat.register_task(spec)
        plat._run(["schtasks", "/Run", "/TN", WORKER_TASK])
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline and not result_file.exists():
            time.sleep(2)
        time.sleep(1)
        if result_file.exists():
            task = json.loads(result_file.read_text(encoding="utf-8"))
        else:
            status = _ps(plat, (
                f"$i = Get-ScheduledTaskInfo -TaskName '{WORKER_TASK}'; "
                "'last {0:HH:mm:ss} 0x{1:X}' -f $i.LastRunTime, $i.LastTaskResult"))
            task = {"_fatal": f"no result after {WAIT_SECONDS}s, task {status}"}
    except BaseException as e:  # noqa: BLE001
        task = {"_fatal": f"{type(e).__name__}: {e}"}
    finally:
        try:
            plat.delete_task(WORKER_TASK)
        except Exception:
            pass
        try:
            result_file.unlink()
        except OSError:
            pass

    say("")
    say(f"{'check':<16} {'console':<28} scheduled task")
    for name in [k for k in here if not k.startswith("_")]:
        a = here[name]
        b = task.get(name)
        ca = ("OK " if a["ok"] else "FAIL ") + _short(a["detail"], 22)
        cb = ("-" if b is None else
              ("OK " if b["ok"] else "FAIL ") + _short(b["detail"], 50))
        say(f"{name:<16} {_short(ca, 28):<28} {cb}")
    if "_fatal" in task:
        say("scheduled task: " + _short(task["_fatal"].splitlines()[-1], 64))

    text = "\n".join(out)
    print()
    print(text)
    full = [text, "", "--- details ---"]
    for label, res in (("console", here), ("scheduled task", task)):
        for k, v in res.items():
            full.append(f"[{label}] {k}: {v}")
    (HERE / "diagnose.txt").write_text("\n".join(full), encoding="utf-8")
    print("\nfull details: diagnose.txt")
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        sys.exit(main())
