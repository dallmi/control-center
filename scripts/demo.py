"""Serve the Control Center against made-up jobs and run history.

For working on the page and for screenshots: nothing here touches a real
jobs.toml or state/. The demo app folder gets its own copy of the package (so
Run on the page starts real, short demo runs), a page-owned jobs.toml
(seven configured jobs and two that were added on the page) and about four
weeks of invented runs in every outcome. The page itself is served from this
checkout, so an edit to static/index.html shows on reload.

    python scripts/demo.py                 # temp folder, port 8791
    python scripts/demo.py <folder>        # reuse/refresh that folder
    python scripts/demo.py --no-serve      # only write the demo folder
    python scripts/demo.py --old-layout    # the former hand-written pair
                                           # (jobs.toml + jobs.ui.toml), so
                                           # serve's one-time conversion can
                                           # be watched

macOS/Linux only (development machine); needs `python` on PATH for the steps.
"""
from __future__ import annotations

import argparse
import os
import random
import shutil
import sys
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from control_center.__main__ import main as cc_main  # noqa: E402
from control_center.config import load_config  # noqa: E402
from control_center.config_doc import read_doc, render  # noqa: E402
from control_center.outputs import rule_key  # noqa: E402
from control_center.periods import is_business_day, nth_business_day  # noqa: E402
from control_center.platform import current_platform  # noqa: E402
from control_center.state import StateStore, machine_id  # noqa: E402

STEP_SCRIPT = '''"""Demo step: prints a few lines over some seconds, then exits."""
import argparse
import sys
import time

p = argparse.ArgumentParser()
p.add_argument("--seconds", type=float, default=4)
p.add_argument("--lines", type=int, default=6)
p.add_argument("--label", default="step")
p.add_argument("--fail", action="store_true")
a = p.parse_args()
for i in range(a.lines):
    print(f"{a.label}: part {i + 1} of {a.lines}", flush=True)
    time.sleep(a.seconds / a.lines)
if a.fail:
    print("Traceback (most recent call last):", file=sys.stderr)
    print('  File "step.py", line 12, in <module>', file=sys.stderr)
    print("ConnectionError: source system did not answer", file=sys.stderr)
    sys.exit(1)
print(f"{a.label}: done")
'''

# Two report scripts with an output each. One writes into a fixed folder, so
# its output can only be copied; the other reads its folder from the
# environment, so the page can offer to redirect it (a setting).
EXPORT_COPY = '''"""Demo step: writes one CSV into the output folder next to it."""
from pathlib import Path

out = Path(__file__).resolve().parent / "output"
out.mkdir(exist_ok=True)
(out / "video_report.csv").write_text("month,views\\n2026-11,1200\\n")
print("report written")
'''
EXPORT_SETTING = '''"""Demo step: writes one CSV into REPORT_DIR (default: the output folder)."""
import os
from pathlib import Path

out = Path(os.environ.get("REPORT_DIR") or Path(__file__).resolve().parent / "output")
out.mkdir(parents=True, exist_ok=True)
(out / "headcount.csv").write_text("team,people\\nAnalytics,12\\n")
print("snapshot written to", out)
'''

# The configured jobs in the former hand-written layout. The default demo
# reads them into the page-owned jobs.toml (comments are dropped there);
# --old-layout writes them as they are, comments included.
JOBS_TOML = """# Demo configuration written by scripts/demo.py - safe to delete.
[settings]
projects   = '{projects}'
conda_root = '{projects}'
conda_env  = 'Analytics'
remind_at  = '08:30'
port       = {port}
holidays   = [{holidays}]

[[job]]
id       = 'cplan'
name     = 'CPLAN daily'
group    = 'cplan'
cwd      = '{{projects}}/cplan'
period   = 'day'
schedule = {{ days = 'business', times = ['07:30', '09:00', '11:00'] }}
# three attempts a day: a failed morning is repaired by the next one
steps = [
  {{ name = 'Check files', cmd = 'step.py --seconds 3 --label check' }},
  {{ name = 'Refresh',     cmd = 'step.py --seconds 9 --lines 12 --label refresh' }},
  {{ name = 'Agent pack',  cmd = 'step.py --seconds 4 --label pack' }},
]
follow_up = 'Re-paste into Agent Builder only if instructions.md changed.'

[[job]]
id       = 'search'
name     = 'Search analytics daily'
cwd      = '{{projects}}/search'
period   = 'day'
schedule = {{ days = 'daily', times = ['06:15'] }}
steps = [
  {{ name = 'Pull export',  cmd = 'step.py --seconds 4 --label pull' }},
  {{ name = 'Load history', cmd = 'step.py --seconds 5 --label load --fail' }},
  {{ name = 'Build dashboard', cmd = 'step.py --seconds 3 --label build' }},
]

[[job]]
id       = 'geduld'
name     = 'GEDULD monthly'
cwd      = '{{projects}}/geduld'
period   = 'month'
schedule = {{ days = 'business', times = ['18:00'] }}
remind_from_day = 5               # reminder from the 5th if still not done
steps = [
  {{ name = 'Profile export',  cmd = 'step.py --seconds 3 --label profile' }},
  {{ name = 'Process history', cmd = 'step.py --seconds 6 --label history' }},
  {{ name = 'Build dashboard', cmd = 'step.py --seconds 3 --label build' }},
]
pre = [
  {{ check = 'new_file', glob = 'inbox/*.xlsx', kind = 'input' }},
]

[[job]]
id       = 'brightcove'
name     = 'Brightcove monthly'
cwd      = '{{projects}}/brightcove'
period   = 'month'
schedule = {{ business_day = 3, times = ['06:00'] }}
steps = [
  {{ name = 'Fetch video metrics', cmd = 'step.py --seconds 8 --lines 10 --label fetch' }},
  {{ name = 'Build report',        cmd = 'export_copy.py' }},
]
# a copy rule: the script writes where it always has, the page copies it on
outputs = [
  {{ source = '{{projects}}/brightcove/output/video_report.csv', deliver_to = '{{projects}}/shared/brightcove', versions = 'history', subfolder = '{{YYYY}}_{{MM}}', shift = -1 }},
]

[[job]]
id       = 'intranet'
name     = 'Intranet pages refresh'
cwd      = '{{projects}}/intranet'
period   = 'day'
schedule = {{ weekdays = ['tue', 'thu'], times = ['07:00'] }}
steps = [
  {{ name = 'Crawl',   cmd = 'step.py --seconds 5 --label crawl' }},
  {{ name = 'Publish', cmd = 'step.py --seconds 2 --label publish' }},
]

[[job]]
id       = 'video'
name     = 'Video metrics load'
cwd      = '{{projects}}/video'
period   = 'day'
schedule = {{ days = 'daily', times = ['06:00', '12:00', '20:00'] }}
steps = [
  {{ name = 'Load', cmd = 'step.py --seconds 4 --label load' }},
]
pre = [
  {{ check = 'exists', path = 'token.json' }},
]

[[job]]
id       = 'headcount'
name     = 'HR headcount snapshot'
cwd      = '{{projects}}/headcount'
period   = 'day'
schedule = {{ days = 'business', times = ['16:30'] }}
steps = [
  {{ name = 'Snapshot', cmd = 'export_setting.py' }},
  {{ name = 'Publish',  cmd = 'step.py --seconds 2 --label publish' }},
]
# a setting rule: the script writes straight into the delivery folder
outputs = [
  {{ source = '{{projects}}/headcount/output/headcount.csv', deliver_to = '{{projects}}/shared/headcount', how = 'env:REPORT_DIR', setting_folder = '{{projects}}/headcount/output' }},
]
"""

JOB_DIRS = ("cplan", "search", "geduld", "brightcove", "intranet", "video",
            "headcount", "newsletter")

# Four scripts for a sequence, each with argparse options of every kind the
# job form turns into controls. {body} is what the script "does".
SEQ_HEAD = '''"""Demo script of a sequence: takes options, prints, waits, exits."""
import argparse
import time

MODES = ["daily", "monthly", "yearly"]

p = argparse.ArgumentParser()
{options}
a = p.parse_args()
print("{label}: started with", vars(a), flush=True)
for i in range(4):
    print(f"{label}: part {{i + 1}} of 4", flush=True)
    time.sleep(1)
print("{label}: done")
'''
SEQ_SCRIPTS = {
    "01_export_raw.py": (
        'p.add_argument("--source", choices=["warehouse", "archive"], '
        'default="warehouse", help="where to read from (default: %(default)s)")\n'
        'p.add_argument("--month", metavar="YYYY-MM", '
        'help="month to export; the last finished month when left out")\n'
        'p.add_argument("--dry-run", action="store_true", help="read only, write nothing")'),
    "02_clean_data.py": (
        'p.add_argument("--strict", action="store_true", help="stop at the first bad row")\n'
        'p.add_argument("--dedupe", action=argparse.BooleanOptionalAction, '
        'help="remove duplicate rows")\n'
        'p.add_argument("--limit", type=int, default=0, help="rows to keep, 0 for all")'),
    "03_build_tables.py": (
        'p.add_argument("--mode", choices=MODES, default="monthly", help="which tables to build")\n'
        'p.add_argument("--full", action="store_true", help="rebuild everything, not only what changed")\n'
        'p.add_argument("--year", type=int, default=2026)\n'
        'p.add_argument("--only", nargs="+", metavar="TABLE", help="build only these tables")'),
    "04_publish.py": (
        'p.add_argument("target", choices=["test", "prod"], help="where to publish")\n'
        'p.add_argument("--notify", action="store_true", help="send the summary mail")'),
}

# The two jobs that were added on the page: one script run by hand, and a
# sequence of four scripts, each only after the one before succeeded. They
# become ordinary jobs; --old-layout keeps them in the page's old
# jobs.ui.toml.
UI_JOBS_TOML = """\
# jobs.ui.toml - written by the Control Center page; hand-added comments are not kept.

[[job]]
id       = 'newsletter_stats'
name     = 'Newsletter stats'
cwd      = '{projects}/newsletter'
period   = 'day'
schedule = 'manual'
steps = [
  { name = 'Run newsletter_stats.py', cmd = 'python "{projects}/newsletter/newsletter_stats.py" --seconds 6 --label stats' },
]

[[job]]
id       = '01_export_raw'
name     = 'Month-end tables'
cwd      = '{projects}/monthend'
period   = 'month'
schedule = { business_day = 2, times = ['06:30'] }
pause_seconds = 5
steps = [
  { name = 'Run 01_export_raw.py', cmd = 'python "{projects}/monthend/01_export_raw.py" --source archive', cwd = '{projects}/monthend' },
  { name = 'Run 02_clean_data.py', cmd = 'python "{projects}/monthend/02_clean_data.py" --strict', cwd = '{projects}/monthend' },
  { name = 'Run 03_build_tables.py', cmd = 'python "{projects}/monthend/03_build_tables.py" --mode monthly --full', cwd = '{projects}/monthend' },
  { name = 'Run 04_publish.py', cmd = 'python "{projects}/monthend/04_publish.py" test', cwd = '{projects}/monthend' },
]
"""


def write_app(target: Path, port: int, today, old_layout: bool = False) -> None:
    """The package copy, the step script per job folder and jobs.toml (and
    with `old_layout` the former jobs.ui.toml)."""
    shutil.copytree(ROOT / "control_center", target / "control_center",
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    projects = target / "projects"
    for name in JOB_DIRS:
        (projects / name).mkdir(parents=True, exist_ok=True)
        (projects / name / "step.py").write_text(STEP_SCRIPT, encoding="utf-8")
    (projects / "geduld" / "inbox").mkdir(exist_ok=True)
    (projects / "brightcove" / "export_copy.py").write_text(
        EXPORT_COPY, encoding="utf-8")
    (projects / "headcount" / "export_setting.py").write_text(
        EXPORT_SETTING, encoding="utf-8")
    # delivery folders must exist: the Control Center never creates them
    for name in ("brightcove", "headcount"):
        (projects / "shared" / name).mkdir(parents=True, exist_ok=True)
    (projects / "newsletter" / "newsletter_stats.py").write_text(
        STEP_SCRIPT, encoding="utf-8")
    (projects / "monthend").mkdir(exist_ok=True)
    for name, options in SEQ_SCRIPTS.items():
        (projects / "monthend" / name).write_text(
            SEQ_HEAD.format(options=options, label=name[3:-3]),
            encoding="utf-8")
    # one holiday inside the board's reach, so its shading shows
    holiday = today + timedelta(days=11)
    while holiday.weekday() >= 5:
        holiday += timedelta(days=1)
    jobs_text = JOBS_TOML.format(projects=projects.as_posix(), port=port,
                                 holidays=f"'{holiday.isoformat()}'")
    for stale in ("jobs.ui.toml", "state"):
        path = target / stale
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
    if old_layout:
        (target / "jobs.toml").write_text(jobs_text, encoding="utf-8",
                                          newline="\n")
        (target / "jobs.ui.toml").write_text(UI_JOBS_TOML, encoding="utf-8",
                                             newline="\n")
        return
    # page-owned: both parts become ordinary jobs of one jobs.toml
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "a.toml").write_text(jobs_text, encoding="utf-8",
                                          newline="\n")
        (Path(tmp) / "b.toml").write_text(UI_JOBS_TOML, encoding="utf-8",
                                          newline="\n")
        doc, _ = read_doc(Path(tmp) / "a.toml")
        doc["jobs"] += read_doc(Path(tmp) / "b.toml")[0]["jobs"]
    (target / "jobs.toml").write_text(render(doc), encoding="utf-8",
                                      newline="\n")


class Seeder:
    def __init__(self, store: StateStore, cfg, now: datetime):
        self.store = store
        self.cfg = cfg
        self.now = now
        self.rng = random.Random(7)

    def run(self, job_id: str, started: datetime, outcome: str = "succeeded",
            trigger: str = "scheduled", seconds: float = 120,
            fail_step: int | None = None, reason: str = "",
            checks: list[dict] | None = None,
            outputs: tuple[list[dict], list[dict]] | None = None) -> None:
        """One finished run with a plausible log; skipped when it would lie
        in the future. `outputs` is (files the run wrote, deliveries)."""
        if started >= self.now:
            return
        job = self.cfg.job(job_id)
        names = [s.name for s in job.steps]
        rec = self.store.new_run(job_id, trigger, names, 1, started)
        log = []
        if outcome in ("no_new_data", "skipped"):
            ended = started + timedelta(seconds=2)
        else:
            share = seconds / len(names)
            at = started
            for i, step in enumerate(rec.steps):
                step.started = at.isoformat(timespec="seconds")
                at += timedelta(seconds=share * self.rng.uniform(0.6, 1.4))
                step.ended = at.isoformat(timespec="seconds")
                log.append(f"=== {step.name} ===")
                log += [f"{step.name.lower()}: part {n} of 4" for n in (1, 2, 3, 4)]
                if fail_step == i:
                    step.status, step.exit_code = "failed", 1
                    log += ["Traceback (most recent call last):",
                            '  File "step.py", line 12, in <module>',
                            "ConnectionError: source system did not answer"]
                    reason = (f"step {i + 1}/{len(names)} '{step.name}' "
                              "exited with 1")
                    break
                if outcome == "cancelled" and i == len(names) - 1:
                    step.status, step.exit_code = "failed", -9
                    break
                step.status, step.exit_code = "ok", 0
                log.append(f"{step.name.lower()}: done")
            for step in rec.steps:
                if step.status == "pending":
                    step.status = "not_run"
            ended = at
        rec.outcome = outcome
        rec.ended = rec.heartbeat = ended
        rec.reason = reason
        rec.checks = checks or []
        if outputs:
            from control_center.delivery import Written
            written, rec.deliveries = outputs
            self.store.write_written(job_id, rec.run_id, Written(written))
        self.store.save(rec)
        path = self.store.log_path(job_id, rec.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(log) + ("\n" if log else ""),
                        encoding="utf-8")

    def outputs(self, cfg, job_id: str, started: datetime, relative: str,
                ok: bool = True) -> tuple[list[dict], list[dict]]:
        """The file a run wrote under the job's folder and its one delivery;
        not ok: the delivery folder was missing."""
        job = cfg.job(job_id)
        stamp = (started + timedelta(seconds=40)).isoformat(timespec="seconds")
        path = (job.cwd / relative).as_posix()
        target = job.outputs[0].deliver_to
        item = ({"rule": 0, "status": "delivered", "target": str(target),
                 "files": 1, "reason": ""} if ok else
                {"rule": 0, "status": "failed", "target": str(target),
                 "files": 0,
                 "reason": f"delivery folder missing: {target}"})
        item["key"] = rule_key(job.outputs[0])
        return [{"path": path, "size": 2048, "mtime": stamp}], [item]

    def at(self, day, hm: str, jitter: int = 40) -> datetime:
        h, m = hm.split(":")
        return (datetime.combine(day, time(int(h), int(m)))
                + timedelta(seconds=self.rng.randint(1, jitter)))


def seed(target: Path, now: datetime) -> None:
    cfg = load_config(target / "jobs.toml")
    hol = cfg.settings.holidays
    platform = current_platform(target / "state")
    store = StateStore(target / "state", machine_id(platform.computer_name()),
                       platform.pid_alive)
    s = Seeder(store, cfg, now)
    today = now.date()
    days = [today - timedelta(days=n) for n in range(27, -1, -1)]

    for d in days:
        business = is_business_day(d, hol)
        age = (today - d).days
        # CPLAN: every business morning; one bad morning that the 09:00
        # attempt repaired.
        if business:
            if age == 9:
                s.run("cplan", s.at(d, "07:30"), "failed", seconds=95,
                      fail_step=1)
                s.run("cplan", s.at(d, "09:00"), seconds=260)
            else:
                s.run("cplan", s.at(d, "07:30"),
                      seconds=s.rng.uniform(200, 300))
        # Search: daily; failed this morning (and once two weeks ago).
        if age in (0, 14):
            s.run("search", s.at(d, "06:15"), "failed", seconds=70,
                  fail_step=1)
            if age == 14:
                s.run("search", s.at(d, "08:40"), trigger="manual",
                      seconds=150)
        else:
            s.run("search", s.at(d, "06:15"), seconds=s.rng.uniform(110, 190))
        # GEDULD: looks for a new export every business evening; one came
        # on the 3rd business day of this month.
        if business and d.month == today.month:
            arrived = nth_business_day(d.year, d.month, 3, hol)
            if d == arrived:
                s.run("geduld", s.at(d, "18:00"), seconds=540)
            else:
                s.run("geduld", s.at(d, "18:00"), "no_new_data",
                      reason="no new file matches inbox/*.xlsx",
                      checks=[{"check": "new_file", "target": "inbox/*.xlsx",
                               "kind": "input", "ok": False,
                               "detail": "no new file matches inbox/*.xlsx"}])
        # Brightcove: the 3rd business day of each month.
        if d == nth_business_day(d.year, d.month, 3, hol):
            at = s.at(d, "06:00")
            s.run("brightcove", at, seconds=760, outputs=s.outputs(
                cfg, "brightcove", at, "output/video_report.csv"))
        # Intranet: Tuesdays and Thursdays.
        if d.weekday() in (1, 3):
            s.run("intranet", s.at(d, "07:00"),
                  seconds=s.rng.uniform(150, 420))
        # Video: its token file is missing since yesterday, so attempts skip.
        if age >= 2:
            s.run("video", s.at(d, "06:00"), seconds=s.rng.uniform(50, 80))
        else:
            for hm in ("06:00", "12:00", "20:00"):
                s.run("video", s.at(d, hm), "skipped",
                      reason="token.json does not exist",
                      checks=[{"check": "exists", "target": "token.json",
                               "kind": "blocking", "ok": False,
                               "detail": "token.json does not exist"}])
        # Headcount: business afternoons.
        if business:
            at = s.at(d, "16:30")
            s.run("headcount", at, seconds=s.rng.uniform(300, 380),
                  outputs=s.outputs(cfg, "headcount", at,
                                    "output/headcount.csv"))

    # a manual run whose report could not be delivered: the delivery folder
    # was not reachable ("Deliver again" repeats the copy)
    at = s.at(today - timedelta(days=2), "13:40")
    s.run("brightcove", at, trigger="manual", seconds=300,
          outputs=s.outputs(cfg, "brightcove", at, "output/video_report.csv",
                            ok=False))

    jid, seq = "newsletter_stats", "01_export_raw"
    s.run(jid, s.at(today - timedelta(days=12), "10:05"), trigger="manual",
          seconds=45)
    s.run(jid, s.at(today - timedelta(days=5), "14:20"), "cancelled",
          trigger="manual", seconds=20, reason="cancelled by user")
    s.run(jid, s.at(today - timedelta(days=5), "14:22"), trigger="manual",
          seconds=50)
    for back in (61, 31):
        s.run(seq, s.at(today - timedelta(days=back), "06:30"), seconds=900)
    s.run(seq, s.at(today - timedelta(days=3), "06:30"), "failed",
          seconds=420, fail_step=2)
    s.run(seq, s.at(today - timedelta(days=3), "09:10"), trigger="manual",
          seconds=880)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("folder", nargs="?", help="demo app folder (default: a "
                                             "new temp folder)")
    p.add_argument("--port", type=int, default=8791)
    p.add_argument("--no-serve", action="store_true")
    p.add_argument("--old-layout", action="store_true",
                   help="write the former hand-written jobs.toml and the "
                        "page's jobs.ui.toml; serve converts them at start")
    args = p.parse_args(argv)
    target = (Path(args.folder).resolve() if args.folder
              else Path(tempfile.mkdtemp(prefix="control-center-demo-")))
    target.mkdir(parents=True, exist_ok=True)
    # "Add Python job" has no file dialog here: it answers with the demo
    # sequence scripts unless CONTROL_CENTER_PICK names others.
    os.environ.setdefault("CONTROL_CENTER_PICK", os.pathsep.join(
        str(target / "projects" / "monthend" / name)
        for name in sorted(SEQ_SCRIPTS, reverse=True)))
    now = datetime.now()
    write_app(target, args.port, now.date(), args.old_layout)
    seed(target, now)
    print(f"demo app folder: {target}")
    if args.no_serve:
        return 0
    return cc_main(["serve", "--no-browser"], app_dir=target)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
