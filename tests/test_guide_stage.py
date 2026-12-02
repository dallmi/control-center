import importlib.util
import json
import os
from datetime import datetime
from pathlib import Path

from control_center.config import is_page_owned, load_config
from control_center.state import StateStore, machine_id
from control_center.platform import current_platform

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "guide_stage.py"
spec = importlib.util.spec_from_file_location("guide_stage", SCRIPT)
guide_stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide_stage)

NOW = datetime(2026, 12, 2, 10, 30)
ENV = {"LOCALAPPDATA": "C:\\x"}
PID = os.getpid()


def _stage(tmp_path):
    guide_stage.stage(tmp_path, NOW, PID)
    return tmp_path


def _records(folder):
    out = []
    for p in (folder / "state" / "runs").glob("*/*.json"):
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


def test_stage_loads_and_is_page_owned(tmp_path):
    folder = _stage(tmp_path)
    text = (folder / "jobs.toml").read_text(encoding="utf-8")
    assert is_page_owned(text)
    cfg = load_config(folder / "jobs.toml", env=ENV)
    assert 5 <= len(cfg.jobs) <= 7
    assert not (folder / "TEST_INSTALL").exists()


def test_stage_has_no_machine_paths_or_secrets(tmp_path):
    folder = _stage(tmp_path)
    files = [p for p in folder.rglob("*") if p.is_file()]
    assert files
    for p in files:
        blob = (p.name + "\n" + p.read_text(encoding="utf-8")).lower()
        for bad in ("/users", "/private", "/tmp", "secret", "token",
                    "password", "credential"):
            assert bad not in blob, (p, bad)


def test_stage_has_running_and_failed_runs(tmp_path):
    folder = _stage(tmp_path)
    recs = _records(folder)
    running = [r for r in recs if r["outcome"] == "running"]
    assert len(running) == 1 and running[0]["pid"] == PID
    failed = [r for r in recs if r["outcome"] == "failed"]
    assert failed
    log = (folder / "state" / "logs" / failed[0]["job_id"]
           / f"{failed[0]['run_id']}.log").read_text(encoding="utf-8")
    assert "Traceback" in log and "D:\\Projects" in log
    # the page sees the running one as running (own pid is alive)
    platform = current_platform(folder / "state")
    store = StateStore(folder / "state", machine_id(platform.computer_name()),
                       platform.pid_alive)
    r = running[0]
    runs = store.runs(r["job_id"], NOW)
    assert [x.outcome for x in runs].count("running") == 1
    assert len(recs) >= 30


def test_stage_uses_windows_paths(tmp_path):
    folder = _stage(tmp_path)
    import re
    toml = (folder / "jobs.toml").read_text(encoding="utf-8")
    assert re.search(r"^projects\s*= 'D:\\Projects'$", toml, re.M)
    assert "conda_root" in toml and "'%LOCALAPPDATA%\\Anaconda'" in toml
    logs = list((folder / "state" / "logs").glob("*/*.log"))
    assert logs
    for p in logs:
        text = p.read_text(encoding="utf-8")
        if text.strip():
            assert "D:\\Projects" in text, p


def test_stage_is_deterministic(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    guide_stage.stage(a, NOW, PID)
    guide_stage.stage(b, NOW, PID)
    fa = sorted(p.relative_to(a).as_posix() for p in a.rglob("*") if p.is_file())
    fb = sorted(p.relative_to(b).as_posix() for p in b.rglob("*") if p.is_file())
    assert fa == fb
    for rel in fa:
        assert (a / rel).read_bytes() == (b / rel).read_bytes(), rel


def test_run_button_spawns_nothing(tmp_path, monkeypatch):
    import subprocess
    import threading
    import urllib.request

    for k, v in guide_stage.ENV.items():
        monkeypatch.setenv(k, v)
    folder = _stage(tmp_path)
    plat = guide_stage.staging_platform(folder / "state")
    from control_center.server import make_server
    server = make_server(folder, plat, port=0, now=lambda: NOW)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    before = len(_records(folder))

    def no_popen(*a, **k):
        raise AssertionError("a process was started")
    monkeypatch.setattr(subprocess, "Popen", no_popen)
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}"
            "/api/jobs/newsletter_statistics/run", data=b"{}", method="POST")
        req.add_header("X-Control-Center", "1")
        with urllib.request.urlopen(req) as r:
            assert r.status == 202
    finally:
        server.shutdown()
        server.server_close()
    assert len(plat.spawned) == 1
    assert len(_records(folder)) == before


def test_restage_leaves_one_running_record(tmp_path):
    guide_stage.stage(tmp_path, NOW, 111)
    guide_stage.stage(tmp_path, NOW, PID)
    running = [r for r in _records(tmp_path) if r["outcome"] == "running"]
    assert len(running) == 1 and running[0]["pid"] == PID


def test_every_job_has_a_last_run(tmp_path):
    folder = _stage(tmp_path)
    cfg = load_config(folder / "jobs.toml", env=ENV)
    seen = {r["job_id"] for r in _records(folder)}
    assert seen == {j.id for j in cfg.jobs}


def test_stage_refuses_a_folder_that_is_not_a_stage(tmp_path):
    import pytest
    (tmp_path / "jobs.toml").write_text("# my real config\n", encoding="utf-8")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit):
        guide_stage.stage(tmp_path, NOW, PID)
    assert (tmp_path / "jobs.toml").read_text(encoding="utf-8") == "# my real config\n"
    assert (tmp_path / "state" / "keep.txt").exists()


def test_stage_refuses_the_repository_and_package_folders(tmp_path):
    import pytest
    with pytest.raises(SystemExit):
        guide_stage.stage(guide_stage.ROOT, NOW, PID)
    (tmp_path / "control_center").mkdir()
    with pytest.raises(SystemExit):
        guide_stage.stage(tmp_path, NOW, PID)
    assert (tmp_path / "control_center").is_dir()


def test_stage_can_restage_its_own_folder(tmp_path):
    _stage(tmp_path)
    _stage(tmp_path)
    assert (tmp_path / ".guide-stage").exists()


def test_stage_refuses_state_only_folder_and_keeps_it(tmp_path):
    import pytest
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit):
        guide_stage.stage(tmp_path, NOW, PID)
    assert (tmp_path / "state" / "keep.txt").exists()
    assert not (tmp_path / ".guide-stage").exists()


def test_stage_refuses_non_empty_folder_with_unrelated_file(tmp_path):
    import pytest
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(SystemExit):
        guide_stage.stage(tmp_path, NOW, PID)
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert not (tmp_path / ".guide-stage").exists()


def test_log_timings_match_recorded_step_durations(tmp_path):
    import re
    folder = _stage(tmp_path)
    store = StateStore(folder / "state", machine_id(
        current_platform(folder / "state").computer_name()),
        current_platform(folder / "state").pid_alive)
    checked = 0
    for p in (folder / "state" / "runs").glob("*/*.json"):
        rec = json.loads(p.read_text(encoding="utf-8"))
        log = (p.parent / (p.stem + ".log"))
        if not log.exists():
            logs = list((folder / "state").rglob(p.stem + "*.log"))
            if not logs:
                continue
            log = logs[0]
        text = log.read_text(encoding="utf-8")
        secs = [int(x) for x in re.findall(r"finished in (\d+) s", text)]
        done = [s for s in rec["steps"] if s["status"] == "ok"
                and s.get("started") and s.get("ended")]
        for sec, st in zip(secs, done):
            d = (datetime.fromisoformat(st["ended"])
                 - datetime.fromisoformat(st["started"])).total_seconds()
            assert d == sec
            checked += 1
    assert checked > 20


def test_stage_has_a_delivery_that_failed_and_one_that_worked(tmp_path):
    folder = _stage(tmp_path)
    cfg = load_config(folder / "jobs.toml", env=ENV)
    job = cfg.job("web_analytics_monthly")
    assert job.outputs and job.outputs[0].versions == "history"
    recs = [r for r in _records(folder) if r["deliveries"]]
    statuses = {d["status"] for r in recs for d in r["deliveries"]}
    assert {"delivered", "failed"} <= statuses
    latest = max((r for r in recs if r["job_id"] == "web_analytics_monthly"),
                 key=lambda r: r["started"])
    assert latest["outcome"] == "succeeded"
    store_dir = folder / "state" / "written" / "web_analytics_monthly"
    assert (store_dir / f"{latest['run_id']}.json").exists()
    assert "D:\\Team" in (folder / "jobs.toml").read_text(encoding="utf-8")
