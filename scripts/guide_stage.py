"""Stage a believable Control Center folder for the guide's screenshots.

Writes a page-owned jobs.toml with invented jobs and Windows-style paths
(D:\\Projects\\...) and about four weeks of invented run records with logs,
one run still "running" and one failed with a Python traceback. Nothing here
runs a job, registers a task or writes a path of the machine it runs on.

    python3 scripts/guide_stage.py <folder>                # stage only
    python3 scripts/guide_stage.py <folder> --serve 8795   # stage and serve

--serve prints "READY http://127.0.0.1:PORT/" once it listens and serves until
killed; the serving process's own pid is the pid of the running record, so the
page shows that run as running. The package is served from this checkout.
"""
from __future__ import annotations

import argparse
import os
import random
import shutil
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from control_center.config_doc import render  # noqa: E402
from control_center.config import load_config  # noqa: E402
from control_center.periods import is_business_day, nth_business_day  # noqa: E402
from control_center.platform import current_platform  # noqa: E402
from control_center.state import StateStore, machine_id  # noqa: E402

PROJECTS = "D:\\Projects"
TEAM = "D:\\Team"
ENV = {"LOCALAPPDATA": "C:\\Users\\Public\\AppData\\Local"}


def _doc(holiday: str) -> dict:
    web = "{projects}\\web-analytics"
    return {
        "settings": {
            "projects": PROJECTS,
            "conda_root": "%LOCALAPPDATA%\\Anaconda",
            "conda_env": "Analytics",
            "remind_at": "08:30",
            "port": 8790,
            "holidays": [holiday],
        },
        "jobs": [
            {"id": "web_analytics_monthly", "name": "Web analytics monthly",
             "group": "Web", "cwd": web, "period": "month",
             "schedule": {"business_day": 3, "times": ["06:00"]},
             "notes": "Needs the month's CSV export in the input folder.\n"
                      "Publishes to the team site afterwards.",
             "pre": [{"check": "new_file", "glob": "input\\*.csv",
                      "kind": "input",
                      "name_period": "web_(?P<y>\\d{4})_(?P<m>\\d{2})\\.csv"}],
             "steps": [
                 {"name": "Extract", "cmd": "python scripts\\1_extract.py"},
                 {"name": "Transform", "cmd": "python scripts\\2_transform.py"},
                 {"name": "Build dashboard",
                  "cmd": "python scripts\\3_build_dashboard.py"}],
             "post": [{"check": "modified",
                       "path": "output\\web-dashboard.html"}],
             "outputs": [{"source": "{projects}\\web-analytics\\output\\"
                                    "web-dashboard.html",
                          "deliver_to": TEAM + "\\Web\\Dashboards",
                          "versions": "history", "subfolder": "{YYYY}_{MM}",
                          "shift": -1, "shift_unit": "month"}]},
            {"id": "search_trends_daily", "name": "Search trends daily",
             "group": "Web", "cwd": "{projects}\\search-trends",
             "period": "day",
             "schedule": {"days": "business", "times": ["07:00", "09:00"]},
             "steps": [
                 {"name": "Extract", "cmd": "python scripts\\1_extract.py"},
                 {"name": "Transform", "cmd": "python scripts\\2_transform.py"},
                 {"name": "Build dashboard",
                  "cmd": "python scripts\\3_build_dashboard.py"}]},
            {"id": "campaign_performance", "name": "Campaign performance",
             "group": "Marketing", "cwd": "{projects}\\campaigns",
             "period": "day",
             "schedule": {"days": "business", "times": ["10:00"]},
             "steps": [
                 {"name": "Pull results", "cmd": "python scripts\\pull.py"},
                 {"name": "Calculate", "cmd": "python scripts\\calc.py"},
                 {"name": "Publish", "cmd": "python scripts\\publish.py"}]},
            {"id": "newsletter_statistics", "name": "Newsletter statistics",
             "group": "Marketing", "cwd": "{projects}\\newsletter",
             "period": "day", "schedule": "manual",
             "steps": [
                 {"name": "Export statistics",
                  "cmd": "powershell -ExecutionPolicy Bypass -File "
                         "scripts\\export_stats.ps1",
                  "expect_output": "Export complete"}],
             "outputs": [{"source": "{projects}\\newsletter\\output\\"
                                    "stats_<date>.csv",
                          "deliver_to": TEAM + "\\Newsletter"}]},
            {"id": "survey_results_monthly", "name": "Survey results monthly",
             "cwd": "{projects}\\survey", "period": "month",
             "schedule": {"day": 5, "times": ["18:00"]},
             "pre": [{"check": "new_file", "glob": "input\\survey_*.xlsx",
                      "kind": "input"}],
             "steps": [
                 {"name": "Load answers", "cmd": "python scripts\\load.py"},
                 {"name": "Build report", "cmd": "python scripts\\report.py"}]},
            {"id": "intranet_page_views", "name": "Intranet page views",
             "cwd": "{projects}\\intranet", "period": "day",
             "schedule": {"weekdays": ["tue", "thu"], "times": ["07:30"]},
             "steps": [
                 {"name": "Crawl", "cmd": "python scripts\\crawl.py"},
                 {"name": "Publish", "cmd": "python scripts\\publish.py"}]},
        ],
    }


FOLDERS = {
    "web_analytics_monthly": "web-analytics",
    "search_trends_daily": "search-trends",
    "campaign_performance": "campaigns",
    "newsletter_statistics": "newsletter",
    "survey_results_monthly": "survey",
    "intranet_page_views": "intranet",
}
SCRIPTS = {
    "Extract": "1_extract.py", "Transform": "2_transform.py",
    "Build dashboard": "3_build_dashboard.py", "Pull results": "pull.py",
    "Calculate": "calc.py", "Publish": "publish.py",
    "Export statistics": "export_stats.ps1", "Load answers": "load.py",
    "Build report": "report.py", "Crawl": "crawl.py",
}


def _step_lines(rng: random.Random, folder: str, step: str,
                day: str, seconds: int) -> list[str]:
    base = f"{PROJECTS}\\{folder}"
    script = f"{base}\\scripts\\{SCRIPTS[step]}"
    rows = rng.randint(18_000, 96_000)
    lines = [f"{script} started"]
    if step in ("Extract", "Pull results", "Load answers", "Crawl"):
        lines += [f"Reading {base}\\input\\export_{day}.csv",
                  f"Read {rows:,} rows"]
    elif step in ("Transform", "Calculate"):
        lines += [f"Cleaning {rows:,} rows",
                  f"Wrote {base}\\data\\clean_{day}.parquet"]
    elif step == "Export statistics":
        lines += [f"Writing {base}\\output\\stats_{day}.csv",
                  "Export complete"]
    else:
        lines += [f"Writing {base}\\output\\dashboard.html",
                  f"Rendered {rng.randint(6, 14)} charts"]
    lines.append(f"{SCRIPTS[step]} finished in {seconds} s")
    return lines


def _traceback(folder: str, day: str) -> list[str]:
    s = f"{PROJECTS}\\{folder}\\scripts\\2_transform.py"
    return [
        "Traceback (most recent call last):",
        f'  File "{s}", line 58, in <module>',
        "    main()",
        f'  File "{s}", line 41, in main',
        "    frame = load_export(latest)",
        f'  File "{s}", line 23, in load_export',
        '    return pd.read_csv(path, usecols=["date", "query", "clicks"])',
        "ValueError: Usecols do not match columns, columns expected but not "
        f"found: ['clicks'] in {PROJECTS}\\{folder}\\input\\export_{day}.csv",
    ]


def _written(started: datetime, *files: tuple[str, int]) -> list[dict]:
    stamp = (started + timedelta(seconds=30)).isoformat(timespec="seconds")
    return [{"path": f"{PROJECTS}\\{path}", "size": size, "mtime": stamp}
            for path, size in files]


def _web_outputs(started: datetime) -> tuple[list[dict], list[dict]]:
    """What a web analytics run wrote, delivered into the month before."""
    month = started.year * 12 + started.month - 2
    target = f"{TEAM}\\Web\\Dashboards\\{month // 12}_{month % 12 + 1:02d}"
    written = _written(started,
                       ("web-analytics\\output\\web-dashboard.html", 412_000),
                       (f"web-analytics\\data\\clean_{started.date()}.parquet",
                        18_400_000))
    return written, [{"rule": 0, "status": "delivered", "target": target,
                      "files": 1, "reason": ""}]


def _newsletter_outputs(started: datetime,
                        ok: bool) -> tuple[list[dict], list[dict]]:
    written = _written(started, (
        f"newsletter\\output\\stats_{started.date()}.csv", 38_700))
    target = f"{TEAM}\\Newsletter"
    if ok:
        item = {"rule": 0, "status": "delivered", "target": target,
                "files": 1, "reason": ""}
    else:
        item = {"rule": 0, "status": "failed", "target": target, "files": 0,
                "reason": f"delivery folder missing: {target}"}
    return written, [item]


class _Seeder:
    def __init__(self, store: StateStore, cfg, now: datetime):
        self.store, self.cfg, self.now = store, cfg, now
        self.rng = random.Random(11)

    def at(self, day, hm: str) -> datetime:
        h, m = hm.split(":")
        return (datetime.combine(day, time(int(h), int(m)))
                + timedelta(seconds=self.rng.randint(1, 45)))

    def run(self, job_id: str, started: datetime, outcome: str = "succeeded",
            trigger: str = "scheduled", seconds: float = 150,
            fail_step: int | None = None, reason: str = "",
            checks: list[dict] | None = None,
            outputs: tuple[list[dict], list[dict]] | None = None) -> None:
        if started >= self.now:
            return
        job = self.cfg.job(job_id)
        folder = FOLDERS[job_id]
        names = [s.name for s in job.steps]
        rec = self.store.new_run(job_id, trigger, names, 1, started)
        day = started.date().isoformat()
        log: list[str] = []
        if outcome == "no_new_data":
            ended = started + timedelta(seconds=2)
        else:
            share = seconds / len(names)
            at = started
            for i, step in enumerate(rec.steps):
                step.started = at.isoformat(timespec="seconds")
                dur = max(1, round(share * self.rng.uniform(0.7, 1.3)))
                at += timedelta(seconds=dur)
                step.ended = at.isoformat(timespec="seconds")
                log.append(f"=== {step.name} ===")
                if fail_step == i:
                    log += _step_lines(self.rng, folder, step.name, day, dur)[:2]
                    log += _traceback(folder, day)
                    step.status, step.exit_code = "failed", 1
                    reason = (f"step {i + 1}/{len(names)} '{step.name}' "
                              "exited with 1")
                    break
                log += _step_lines(self.rng, folder, step.name, day, dur)
                step.status, step.exit_code = "ok", 0
            for step in rec.steps:
                if step.status == "pending":
                    step.status = "not_run"
            ended = at
        rec.outcome = outcome
        rec.ended = rec.heartbeat = ended
        rec.reason = reason
        rec.checks = checks or []
        if outputs:  # (files the run wrote, one delivery per output rule)
            from control_center.delivery import Written
            written, rec.deliveries = outputs
            self.store.write_written(job_id, rec.run_id, Written(written))
        self.store.save(rec)
        self.store.append_history(rec)
        path = self.store.log_path(job_id, rec.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(log) + ("\n" if log else ""),
                        encoding="utf-8", newline="\n")

    def running(self, job_id: str, pid: int) -> None:
        """A run in progress: first step done, second running."""
        job = self.cfg.job(job_id)
        folder = FOLDERS[job_id]
        started = self.now - timedelta(minutes=3, seconds=20)
        rec = self.store.new_run(job_id, "manual", [s.name for s in job.steps],
                                 pid, started)
        first, second = rec.steps[0], rec.steps[1]
        first.status, first.exit_code = "ok", 0
        first.started = started.isoformat(timespec="seconds")
        first.ended = (started + timedelta(seconds=96)).isoformat(
            timespec="seconds")
        second.status = "running"
        second.started = first.ended
        rec.heartbeat = self.now
        self.store.save(rec)
        day = started.date().isoformat()
        log = [f"=== {first.name} ==="]
        log += _step_lines(self.rng, folder, first.name, day, 96)
        log.append(f"=== {second.name} ===")
        log += _step_lines(self.rng, folder, second.name, day, 0)[:2]
        path = self.store.log_path(job_id, rec.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(log) + "\n", encoding="utf-8", newline="\n")


def stage(folder: Path, now: datetime, running_pid: int) -> None:
    """Write jobs.toml and state/ into `folder` (never runs anything)."""
    folder = Path(folder).resolve()
    marker = folder / ".guide-stage"
    foreign = (folder.exists() and not marker.exists()
               and any(folder.iterdir()))
    if folder == ROOT or (folder / "control_center").exists() or foreign:
        raise SystemExit(
            f"refusing to stage into {folder}: it is the repository, holds "
            "control_center/ or is a folder that is not empty and not a "
            "previous stage. Use a new or empty folder.")
    folder.mkdir(parents=True, exist_ok=True)
    marker.write_text("staged by guide_stage.py\n", encoding="ascii")
    # a restage starts clean: only a previous stage's own files go
    shutil.rmtree(folder / "state", ignore_errors=True)
    (folder / "jobs.toml").unlink(missing_ok=True)
    today = now.date()
    holiday = today + timedelta(days=23)
    while holiday.weekday() >= 5:
        holiday += timedelta(days=1)
    (folder / "jobs.toml").write_text(
        render(_doc(holiday.isoformat())), encoding="utf-8", newline="\n")
    cfg = load_config(folder / "jobs.toml", env=ENV)
    platform = current_platform(folder / "state")
    store = StateStore(folder / "state", machine_id(platform.computer_name()),
                       platform.pid_alive)
    s = _Seeder(store, cfg, now)
    hol = cfg.settings.holidays
    for n in range(35, -1, -1):
        d = today - timedelta(days=n)
        business = is_business_day(d, hol)
        if business:
            if n == 0:
                s.run("search_trends_daily", s.at(d, "07:00"), "failed",
                      seconds=70, fail_step=1)
            elif n == 9:
                s.run("search_trends_daily", s.at(d, "07:00"), "failed",
                      seconds=60, fail_step=1)
                s.run("search_trends_daily", s.at(d, "09:00"), seconds=230)
            else:
                s.run("search_trends_daily", s.at(d, "07:00"),
                      seconds=s.rng.uniform(170, 280))
            if n > 0:
                s.run("campaign_performance", s.at(d, "10:00"),
                      seconds=s.rng.uniform(120, 200))
        if d == nth_business_day(d.year, d.month, 3, hol):
            at = s.at(d, "06:00")
            s.run("web_analytics_monthly", at, seconds=640,
                  outputs=_web_outputs(at))
        if d.weekday() in (1, 3):
            s.run("intranet_page_views", s.at(d, "07:30"),
                  seconds=s.rng.uniform(60, 110))
        if business and d.day != 5:
            s.run("survey_results_monthly", s.at(d, "18:00"), "no_new_data",
                  reason="no new file matches input\\survey_*.xlsx",
                  checks=[{"check": "new_file",
                           "target": "input\\survey_*.xlsx", "kind": "input",
                           "ok": False,
                           "detail": "no new file matches input\\survey_*.xlsx"}])
    for back in (16, 6):
        at = s.at(today - timedelta(days=back), "11:15")
        s.run("newsletter_statistics", at, trigger="manual", seconds=40,
              outputs=_newsletter_outputs(at, ok=back != 6))
    s.running("campaign_performance", running_pid)


def staging_platform(state_root: Path):
    """The platform of the staging server: no tasks (NoTaskPlatform) and no
    process is ever started, so the page's Run button does nothing."""
    from control_center.testmode import NoTaskPlatform

    class StagingPlatform(NoTaskPlatform):
        def __init__(self, inner):
            super().__init__(inner)
            self.spawned = []

        def spawn_detached(self, argv, cwd) -> int:
            self.spawned.append((list(argv), cwd))
            return 0

    return StagingPlatform(current_platform(state_root))


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("folder")
    p.add_argument("--serve", type=int, metavar="PORT",
                   help="serve the staged folder on this port")
    p.add_argument("--now", metavar="ISO",
                   help="stage (and serve) as of this local time, e.g. "
                        "2026-12-02T10:30:00; the clock stays frozen then")
    args = p.parse_args(argv)
    folder = Path(args.folder).resolve()
    now = (datetime.fromisoformat(args.now) if args.now
           else datetime.now().replace(microsecond=0))
    pid = os.getpid()
    stage(folder, now, pid)
    if args.serve is None:
        print(f"staged: {folder}")
        return 0
    # the page cannot expand %LOCALAPPDATA% on this machine otherwise
    for k, v in ENV.items():
        os.environ.setdefault(k, v)
    from control_center.server import make_server
    platform = staging_platform(folder / "state")
    clock = (lambda: now) if args.now else datetime.now
    server = make_server(folder, platform, port=args.serve, now=clock)
    print(f"READY http://127.0.0.1:{server.server_address[1]}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
