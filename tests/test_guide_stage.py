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
