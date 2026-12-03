import hashlib
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import pytest

from control_center.config import PAGE_HEADER
from control_center.convert import ConversionResult
from control_center.platform import TaskSpec, TaskTrigger
from control_center import server as server_mod
from control_center.server import make_server
from control_center.state import StateStore, machine_id
from tests.fakes import FakePlatform, write_config

NOW = datetime(2026, 11, 30, 10, 0, 0)

JOB = (
    "[[job]]\n"
    "id = 'alpha'\n"
    "name = 'Alpha'\n"
    "cwd = '{projects}'\n"
    "period = 'day'\n"
    "schedule = 'manual'\n"
    "steps = [{ name = 'Go', cmd = 'echo hi' }]\n"
)


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, body=None, header=True, host=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if host:
            req.add_header("Host", host)
        if header:
            req.add_header("X-Control-Center", "1")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def json(self, method, path, body=None, header=True):
        status, _, raw = self.call(method, path, body, header)
        return status, json.loads(raw)


def _serve(tmp_path, plat, page_owned=False, job=JOB, **kw):
    """Start a server on tmp_path; yields (client, plat, store, tmp_path)."""
    path = write_config(tmp_path, job)
    if page_owned:
        path.write_text(PAGE_HEADER + path.read_text(encoding="utf-8"),
                        encoding="utf-8", newline="\n")
    server = make_server(tmp_path, plat, port=0, now=lambda: NOW, **kw)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    store = StateStore(tmp_path / "state", machine_id(plat.computer_name()),
                       plat.pid_alive)
    client = Client(server.server_address[1])
    client.server = server
    yield client, plat, store, tmp_path
    server.shutdown()
    server.server_close()


@pytest.fixture
def env(tmp_path):
    """A hand-written jobs.toml (not converted yet)."""
    yield from _serve(tmp_path, FakePlatform())


@pytest.fixture
def conv_env(tmp_path):
    """A converted, page-owned jobs.toml."""
    yield from _serve(tmp_path, FakePlatform(), page_owned=True)


class NoTaskCalls(FakePlatform):
    """Fails the test on any Task Scheduler call."""

    def register_task(self, spec):
        raise AssertionError(f"register_task({spec.name}) in test mode")

    def delete_task(self, name):
        raise AssertionError(f"delete_task({name}) in test mode")

    def list_tasks(self, prefix):
        raise AssertionError("list_tasks in test mode")


@pytest.fixture
def conv_env_test(tmp_path):
    """conv_env in a test install."""
    yield from _serve(tmp_path, NoTaskCalls(), page_owned=True,
                      test_install=True)


def test_binds_loopback_only(env):
    # fixture server is bound; check the address of a fresh one
    plat = FakePlatform()
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        s = make_server(Path(d), plat, port=0)
        try:
            assert s.server_address[0] == "127.0.0.1"
        finally:
            s.server_close()


def test_jobs_listing(env):
    client, _, _, _ = env
    status, data = client.json("GET", "/api/jobs")
    assert status == 200
    assert data["config_error"] is None
    assert [j["job_id"] for j in data["jobs"]] == ["alpha"]
    assert data["now"].startswith("2026-11-30T10:00")
    (job,) = data["jobs"]
    assert job["period"] == "day"
    assert job["schedule_raw"] == {"kind": "manual", "days": None, "n": None,
                                   "times": [], "weekdays": []}


def test_jobs_listing_reports_ui_error(env):
    client, _, _, tmp_path = env
    (tmp_path / "jobs.ui.toml").write_text("[[job]]\nid = ", encoding="utf-8")
    status, data = client.json("GET", "/api/jobs")
    assert status == 200
    assert [j["job_id"] for j in data["jobs"]] == ["alpha"]
    assert data["jobs"][0]["source"] == "jobs.toml"
    assert data["ui_error"].startswith("jobs.ui.toml: ")


def test_run_of_unknown_id_names_ui_error_when_ui_file_broken(env):
    client, _, _, tmp_path = env
    assert client.json("POST", "/api/jobs/page/run")[0] == 404
    (tmp_path / "jobs.ui.toml").write_text("[[job]]\nid = ", encoding="utf-8")
    status, data = client.json("POST", "/api/jobs/page/run")
    assert status == 409
    assert "jobs.ui.toml: " in data["error"]


def test_run_starts_detached_process(env):
    client, plat, _, tmp_path = env
    status, data = client.json("POST", "/api/jobs/alpha/run")
    assert (status, data) == (202, {"started": True})
    assert plat.spawned == [([sys.executable, "-m", "control_center", "run",
                              "alpha", "--trigger", "manual"], tmp_path)]


def test_run_unknown_job_404(env):
    client, plat, _, _ = env
    assert client.json("POST", "/api/jobs/nope/run")[0] == 404
    assert plat.spawned == []


def test_run_conflict_409(env):
    client, plat, store, _ = env
    lock = store.acquire("alpha", 1, NOW)
    assert lock is not None
    status, data = client.json("POST", "/api/jobs/alpha/run")
    assert status == 409
    assert "error" in data
    assert plat.spawned == []


def test_log_tail_last_lines(env):
    client, _, store, _ = env
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    store.save(rec)
    log = store.log_path("alpha", rec.run_id)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("".join(f"line {i}\n" for i in range(1, 11)))
    status, data = client.json(
        "GET", f"/api/runs/alpha/{rec.run_id}?lines=3")
    assert status == 200
    assert data["log_tail"] == "line 8\nline 9\nline 10\n"
    assert data["run"]["run_id"] == rec.run_id
    status, headers, raw = client.call(
        "GET", f"/api/runs/alpha/{rec.run_id}/log")
    assert status == 200
    assert headers["Content-Type"] == "text/plain; charset=utf-8"
    assert raw.decode().count("line") == 10


def test_log_tail_non_utf8(env):
    client, _, store, _ = env
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    store.save(rec)
    log = store.log_path("alpha", rec.run_id)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(b"caf\xfc\n")
    status, data = client.json("GET", f"/api/runs/alpha/{rec.run_id}")
    assert status == 200
    assert "�" in data["log_tail"]


def test_runs_listing_and_unknown_run(env):
    client, _, store, _ = env
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    store.save(rec)
    status, data = client.json("GET", "/api/jobs/alpha/runs")
    assert status == 200 and len(data["runs"]) == 1
    assert data["durations"]["runs"] == 0  # a running run is not in the history
    rec.outcome, rec.ended = "succeeded", NOW + timedelta(seconds=30)
    store.save(rec)
    store.append_history(rec)
    data = client.json("GET", "/api/jobs/alpha/runs")[1]
    assert data["durations"]["runs"] == 1 and data["durations"]["avg"] == 30
    assert client.json("GET", "/api/runs/alpha/20200101-000000")[0] == 404
    assert client.json("GET", "/api/jobs/nope/runs")[0] == 404


def test_cancel_sets_flag(env):
    client, _, store, _ = env
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    store.save(rec)
    status, _ = client.json("POST", f"/api/runs/alpha/{rec.run_id}/cancel")
    assert status == 202
    assert store.cancel_requested("alpha", rec.run_id)
    assert client.json("POST", "/api/runs/alpha/20200101-000000/cancel")[0] \
        == 404


def test_post_without_header_forbidden(env):
    client, plat, _, tmp_path = env
    before = (tmp_path / "jobs.toml").read_text()
    assert client.call("POST", "/api/jobs/alpha/run", header=False)[0] == 403
    assert client.call("PUT", "/api/jobs/alpha/schedule",
                       {"kind": "manual"}, header=False)[0] == 403
    assert client.call("POST", "/api/runs/alpha/x/cancel",
                       header=False)[0] == 403
    assert plat.spawned == []
    assert (tmp_path / "jobs.toml").read_text() == before


def test_path_traversal_404(env):
    client, _, _, _ = env
    assert client.json("GET", "/api/runs/..%2f/x")[0] == 404
    assert client.json("GET", "/api/runs/../x")[0] == 404
    assert client.json("GET", "/api/runs/alpha/..")[0] == 404


def test_config_error_reported(env):
    client, _, _, tmp_path = env
    (tmp_path / "jobs.toml").write_text("[settings\nbroken", encoding="utf-8")
    status, data = client.json("GET", "/api/jobs")
    assert status == 200
    assert data["jobs"] == []
    assert "jobs.toml" in data["config_error"]
    assert client.json("GET", "/api/jobs")[0] == 200  # still up


def test_index_page_missing_files_500(env, tmp_path, monkeypatch):
    client, _, _, _ = env
    from control_center import server as srv
    monkeypatch.setattr(srv, "STATIC_DIR", tmp_path / "nowhere")
    status, headers, raw = client.call("GET", "/")
    assert status == 500
    assert headers["Content-Type"].startswith("text/plain")
    assert raw.decode() == "page files missing - rebuild the installer"


def test_index_page_substitutes_css(env, tmp_path, monkeypatch):
    client, _, _, _ = env
    from control_center import server as srv
    (tmp_path / "index.html").write_text(
        "<style>/*__DS_CSS__*/</style>ok", encoding="utf-8")
    (tmp_path / "design-system.css").write_text("a{b:c}", encoding="utf-8")
    monkeypatch.setattr(srv, "STATIC_DIR", tmp_path)
    status, headers, raw = client.call("GET", "/")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert raw.decode() == "<style>a{b:c}</style>ok"


def test_bad_host_rejected(env):
    client, plat, _, _ = env
    port = client.base.rsplit(":", 1)[1]
    assert client.call("GET", "/api/jobs", host=f"evil.example:{port}")[0] \
        == 403
    assert client.call("GET", "/api/jobs", host="127.0.0.1")[0] == 403
    assert client.call("GET", "/api/jobs", host=f"LOCALHOST:{port}")[0] == 200
    assert client.call("POST", "/api/jobs/alpha/run",
                       host=f"evil.example:{port}")[0] == 403
    assert plat.spawned == []


def test_keepalive_after_early_error(env):
    import http.client
    client, _, _, _ = env
    port = int(client.base.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port)
    body = json.dumps({"kind": "manual"})
    conn.request("PUT", "/api/jobs/alpha/schedule", body=body)
    r = conn.getresponse()
    r.read()
    assert r.status == 403
    conn.request("GET", "/api/jobs")
    r = conn.getresponse()
    assert r.status == 200
    json.loads(r.read())
    conn.close()


def test_second_server_on_same_port_fails(env, tmp_path):
    client, plat, _, _ = env
    port = int(client.base.rsplit(":", 1)[1])
    with pytest.raises(OSError):
        make_server(tmp_path, plat, port=port)


def test_log_tail_of_large_log(env):
    client, _, store, _ = env
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    store.save(rec)
    log = store.log_path("alpha", rec.run_id)
    log.parent.mkdir(parents=True, exist_ok=True)
    n = 40000
    log.write_text("".join(f"line {i:06d}\n" for i in range(n)))
    assert log.stat().st_size > 256 * 1024
    status, data = client.json(
        "GET", f"/api/runs/alpha/{rec.run_id}?lines=3")
    assert data["log_tail"] == f"line {n-3:06d}\nline {n-2:06d}\nline {n-1:06d}\n"
    status, data = client.json(
        "GET", f"/api/runs/alpha/{rec.run_id}?lines=5000")
    lines = data["log_tail"].splitlines()
    assert len(lines) == 5000 and lines[-1] == f"line {n-1:06d}"
    assert data["log_lines"] == n and data["log_cut"] is False


def test_log_all_lines(env):
    client, _, store, _ = env
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    store.save(rec)
    log = store.log_path("alpha", rec.run_id)
    log.parent.mkdir(parents=True, exist_ok=True)
    n = 40000
    log.write_text("".join(f"line {i:06d}\n" for i in range(n)))
    status, data = client.json("GET", f"/api/runs/alpha/{rec.run_id}?lines=all")
    assert status == 200
    lines = data["log_tail"].splitlines()
    assert len(lines) == n and lines[0] == "line 000000"
    assert data["log_lines"] == n and data["log_cut"] is False


def test_log_all_lines_cut_at_the_limit(env, monkeypatch):
    client, _, store, _ = env
    monkeypatch.setattr(server_mod, "FULL_WINDOW", 1000)
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    store.save(rec)
    log = store.log_path("alpha", rec.run_id)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("".join(f"line {i:06d}\n" for i in range(1000)))
    status, data = client.json("GET", f"/api/runs/alpha/{rec.run_id}?lines=all")
    lines = data["log_tail"].splitlines()
    assert data["log_cut"] is True and data["log_lines"] == 1000
    assert 0 < len(lines) < 1000 and lines[-1] == "line 000999"
    assert all(len(s) == 11 for s in lines)  # starts on a whole line


def test_log_line_count_without_final_newline_and_empty(env):
    client, _, store, _ = env
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    store.save(rec)
    status, data = client.json("GET", f"/api/runs/alpha/{rec.run_id}")
    assert data["log_tail"] == "" and data["log_lines"] == 0
    log = store.log_path("alpha", rec.run_id)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("a\nb")
    status, data = client.json("GET", f"/api/runs/alpha/{rec.run_id}")
    assert data["log_lines"] == 2
    status, data = client.json("GET", f"/api/runs/alpha/{rec.run_id}?lines=x")
    assert status == 400


def test_run_conflict_when_group_member_runs(env):
    client, plat, store, tmp_path = env
    write_config(tmp_path, JOB.replace("schedule =", "group = 'cplan'\nschedule ="))
    lock = store.acquire("group-cplan", 1, NOW)
    assert lock is not None
    status, data = client.json("POST", "/api/jobs/alpha/run")
    assert status == 409
    assert data["error"] == "another cplan job is running"
    assert plat.spawned == []
    assert store.acquire("alpha", 2, NOW) is not None  # probe released it
    lock.release()


def _put_run(store, outcome, started):
    r = store.new_run("alpha", "scheduled", ["s"], 1, started)
    r.outcome = outcome
    store.save(r)


def test_jobs_listing_last_hides_later_no_new_data(env):
    client, _, store, _ = env
    _put_run(store, "succeeded", NOW.replace(hour=7, minute=30))
    _put_run(store, "no_new_data", NOW.replace(hour=9, minute=0))
    status, data = client.json("GET", "/api/jobs")
    (job,) = data["jobs"]
    assert job["last"]["outcome"] == "succeeded"
    assert job["last_check"] == "2026-11-30T09:00:00"


def test_jobs_listing_only_no_new_data(env):
    client, _, store, _ = env
    _put_run(store, "no_new_data", NOW.replace(hour=9, minute=0))
    status, data = client.json("GET", "/api/jobs")
    (job,) = data["jobs"]
    assert job["last"]["outcome"] == "no_new_data"
    assert job["last_check"] == "2026-11-30T09:00:00"


# ------------------------------------------------------------ file dialog

def test_pick_file_endpoint(env):
    client, plat, _, _ = env
    plat.picked = "D:\\Tools\\x.py"
    assert client.json("POST", "/api/pick-file") == (
        200, {"path": "D:\\Tools\\x.py", "paths": ["D:\\Tools\\x.py"],
              "written": ["D:\\Tools\\x.py"]})
    assert len(plat.pick_dirs) == 1
    plat.picked = None
    assert client.json("POST", "/api/pick-file") == (200, {"cancelled": True})


def test_pick_file_second_call_409(env):
    client, plat, _, _ = env
    srv = client.server
    assert srv.pick_lock.acquire(blocking=False)
    try:
        status, data = client.json("POST", "/api/pick-file")
    finally:
        srv.pick_lock.release()
    assert status == 409 and "error" in data
    assert plat.pick_dirs == []


# ------------------------------------------------ board data, schedule preview

def test_jobs_listing_carries_board_data(env):
    client, _, store, _ = env
    r = store.new_run("alpha", "manual", ["Go"], 1, datetime(2026, 11, 30, 9, 0))
    r.outcome = "succeeded"
    r.ended = datetime(2026, 11, 30, 9, 2)
    store.save(r)
    _, data = client.json("GET", "/api/jobs")
    assert data["holidays"] == []
    assert data["horizon"] == "2027-01-31"  # 62 days after NOW
    (job,) = data["jobs"]
    assert job["upcoming"] == []  # manual schedule
    assert [(x["run_id"], x["outcome"]) for x in job["recent"]] == [
        (r.run_id, "succeeded")]


def test_jobs_listing_lists_holidays(env):
    client, _, _, tmp_path = env
    write_config(tmp_path, JOB, "holidays = ['2026-12-25', '2026-12-24']")
    _, data = client.json("GET", "/api/jobs")
    assert data["holidays"] == ["2026-12-24", "2026-12-25"]


def test_schedule_preview_lists_the_next_runs(env):
    client, _, _, _ = env  # NOW is Monday 30 Nov 2026, 10:00
    status, data = client.json("POST", "/api/schedule/preview", {
        "kind": "weekdays", "weekdays": ["tue", "thu"], "times": ["07:30"]})
    assert status == 200
    assert data["schedule"] == "Tue, Thu 07:30"
    assert data["next"] == ["2026-12-01T07:30:00", "2026-12-03T07:30:00",
                            "2026-12-08T07:30:00", "2026-12-10T07:30:00",
                            "2026-12-15T07:30:00"]


def test_schedule_preview_manual_and_invalid(env):
    client, _, _, _ = env
    assert client.json("POST", "/api/schedule/preview", {"kind": "manual"}) == (
        200, {"schedule": "manual", "next": []})
    status, data = client.json("POST", "/api/schedule/preview", {
        "kind": "days", "days": "business", "times": ["7.30"]})
    assert status == 400 and "error" in data


def test_schedule_preview_changes_nothing_and_needs_the_header(env):
    client, plat, _, tmp_path = env
    before = (tmp_path / "jobs.toml").read_bytes()
    body = {"kind": "days", "days": "daily", "times": ["06:00"]}
    assert client.json("POST", "/api/schedule/preview", body)[0] == 200
    assert (tmp_path / "jobs.toml").read_bytes() == before
    assert plat.tasks == {}
    assert client.call("POST", "/api/schedule/preview", body, header=False)[0] == 403


# ------------------------------------------------ several files, script options

def test_pick_several_files_sorted_by_name(env):
    client, plat, _, _ = env
    plat.picked_many = ["D:\\b\\02_clean.py", "D:\\a\\10_publish.py",
                        "D:\\c\\01_export.py"]
    status, data = client.json("POST", "/api/pick-file?multiple=1")
    assert status == 200
    assert data["paths"] == ["D:\\c\\01_export.py", "D:\\b\\02_clean.py",
                             "D:\\a\\10_publish.py"]
    assert data["path"] == data["paths"][0]
    plat.picked_many = []
    assert client.json("POST", "/api/pick-file?multiple=1") == (
        200, {"cancelled": True})


def test_script_options_endpoint(env):
    client, _, _, tmp_path = env
    script = tmp_path / "opts.py"
    script.write_text(
        "import argparse\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--full', action='store_true', help='all of it')\n"
        "p.add_argument('--mode', choices=['a', 'b'])\n", encoding="utf-8")
    status, data = client.json("POST", "/api/script-options",
                               {"path": str(script)})
    assert status == 200 and data["subcommands"] is False
    assert [(o["name"], o["kind"]) for o in data["options"]] == [
        ("--full", "flag"), ("--mode", "choice")]
    assert data["options"][1]["choices"] == ["a", "b"]


def test_script_options_rejects_bad_paths_and_survives_missing_files(env):
    client, _, _, tmp_path = env
    for path in (5, "", "relative.py", str(tmp_path / "notes.txt")):
        status, data = client.json("POST", "/api/script-options",
                                   {"path": path})
        assert status == 400 and "error" in data, path
    status, data = client.json("POST", "/api/script-options",
                               {"path": str(tmp_path / "gone.py")})
    assert status == 200 and data["options"] == []
    assert data["error"].startswith("could not read the script")
    assert client.call("POST", "/api/script-options",
                       {"path": str(tmp_path / "gone.py")},
                       header=False)[0] == 403


def test_pick_file_answers_written_paths(conv_env):
    client, plat, _, tmp_path = conv_env
    cwd = tmp_path / "job"
    plat.picked_many = [str(cwd / "b.py"), str(tmp_path / "far" / "a.py")]
    status, data = client.json("POST", "/api/pick-file?multiple=1&kind=ps1",
                               {"cwd": str(cwd)})
    assert status == 200
    assert plat.pick_kinds == ["ps1"]
    assert data["paths"] == [str(tmp_path / "far" / "a.py"), str(cwd / "b.py")]
    sep = os.sep  # projects is tmp_path in this fixture
    assert data["written"] == [f"{{projects}}{sep}far{sep}a.py", "b.py"]
    assert data["path"] == data["paths"][0]
    status, data = client.json("POST", "/api/pick-file?multiple=1")
    assert status == 200 and data["written"] == [
        f"{{projects}}{sep}far{sep}a.py", f"{{projects}}{sep}job{sep}b.py"]


def test_pick_file_rejects_bad_input_before_any_dialog(conv_env):
    client, plat, _, _ = conv_env
    plat.picked = plat.picked_dir = "D:\\Tools\\x.py"
    assert client.json("POST", "/api/pick-file?kind=bogus")[0] == 400
    assert client.json("POST", "/api/pick-file", {"cwd": 5})[0] == 400
    for q in ("", "?multiple=1"):
        status, data = client.json("POST", "/api/pick-file" + q,
                                   {"cwd": "{nope}\\a"})
        assert status == 400 and "unknown placeholder" in data["error"]
    assert plat.pick_dirs == []  # no dialog was opened


def test_pick_folder_endpoint(conv_env):
    client, plat, _, tmp_path = conv_env
    assert client.json("POST", "/api/pick-folder") == (
        200, {"cancelled": True})
    plat.picked_dir = str(tmp_path / "x")
    assert client.json("POST", "/api/pick-folder") == (
        200, {"path": str(tmp_path / "x"),
              "written": "{projects}" + os.sep + "x"})
    plat.picked_dir = os.sep + "elsewhere"
    assert client.json("POST", "/api/pick-folder")[1]["written"] \
        == os.sep + "elsewhere"
    srv = client.server
    assert srv.pick_lock.acquire(blocking=False)
    try:
        assert client.json("POST", "/api/pick-folder")[0] == 409
    finally:
        srv.pick_lock.release()


def test_script_options_resolves_relative_path(conv_env):
    client, _, _, tmp_path = conv_env
    job = tmp_path / "jobdir"
    job.mkdir()
    (job / "run.py").write_text(
        "import argparse\np = argparse.ArgumentParser()\n"
        "p.add_argument('--full', action='store_true')\n", encoding="utf-8")
    status, data = client.json("POST", "/api/script-options",
                               {"path": "run.py", "cwd": str(job)})
    assert status == 200 and data["options"][0]["name"] == "--full"
    assert client.json("POST", "/api/script-options",
                       {"path": "run.py"})[0] == 400
    status, data = client.json("POST", "/api/script-options",
                               {"path": "run.py", "cwd": "{nope}"})
    assert status == 400 and "unknown placeholder" in data["error"]


def test_script_options_expands_placeholders_in_the_path(conv_env):
    # Steps hold paths as the page writes them: {projects}\... when the
    # script lies in the projects folder (projects is tmp_path here).
    client, _, _, tmp_path = conv_env
    job = tmp_path / "jobdir"
    job.mkdir()
    (job / "run.py").write_text(
        "import argparse\np = argparse.ArgumentParser()\n"
        "p.add_argument('--full', action='store_true')\n", encoding="utf-8")
    path = "{projects}" + os.sep + "jobdir" + os.sep + "run.py"
    status, data = client.json("POST", "/api/script-options", {"path": path})
    assert status == 200 and data["options"][0]["name"] == "--full"
    status, data = client.json("POST", "/api/script-options",
                               {"path": "{nope}" + os.sep + "run.py"})
    assert status == 400 and "unknown placeholder" in data["error"]


# ------------------------------------------------------------ config API

NOT_CONVERTED = ("jobs.toml has not been converted yet - restart serve to "
                 "convert it")
STALE = ("jobs.toml changed on disk since the page read it - reload and "
         "apply your change again.")
WEEKLY_BODY = {"kind": "weekdays", "weekdays": ["tue", "thu"],
               "times": ["09:00"]}
BETA = {"name": "Beta", "cwd": "{projects}", "period": "day",
        "schedule": {"days": "business", "times": ["07:30"]},
        "steps": [{"name": "Go", "cmd": "echo beta"}]}


def _version(client):
    status, data = client.json("GET", "/api/config")
    assert status == 200, data
    return data["version"]


def _ids(client):
    _, data = client.json("GET", "/api/config")
    return [j["id"] for j in data["doc"]["jobs"]]


def test_get_config_returns_raw_doc_and_version(conv_env):
    client, _, _, tmp_path = conv_env
    status, data = client.json("GET", "/api/config")
    assert status == 200
    assert data["writable"] is True and data["reason"] == ""
    assert data["version"] == hashlib.sha256(
        (tmp_path / "jobs.toml").read_bytes()).hexdigest()
    (alpha,) = data["doc"]["jobs"]
    assert alpha["id"] == "alpha"
    assert alpha["cwd"] == "{projects}"  # as written, not expanded
    assert alpha["steps"] == [{"name": "Go", "cmd": "echo hi"}]
    assert data["doc"]["settings"]["conda_env"] == "Analytics"


def test_writes_refused_until_converted(env):
    client, plat, _, tmp_path = env
    status, data = client.json("GET", "/api/config")
    assert status == 200
    assert data["writable"] is False and data["reason"] == NOT_CONVERTED
    assert data["doc"]["jobs"][0]["id"] == "alpha"
    version = data["version"]
    before = (tmp_path / "jobs.toml").read_bytes()
    calls = [
        ("POST", "/api/config/jobs", {"version": version, "job": BETA}),
        ("PUT", "/api/config/jobs/alpha", {"version": version, "job": BETA}),
        ("DELETE", "/api/config/jobs/alpha", {"version": version}),
        ("PUT", "/api/config/settings",
         {"version": version, "settings": data["doc"]["settings"]}),
        ("PUT", "/api/jobs/alpha/schedule",
         dict(WEEKLY_BODY, version=version, period="day")),
    ]
    for method, path, body in calls:
        assert client.json(method, path, body) == (
            409, {"error": NOT_CONVERTED}), (method, path)
    # a failed conversion names its own reason
    client.server.conversion = ConversionResult(
        "failed", "not converted - jobs.ui.toml is broken")
    assert client.json(*calls[0]) == (
        409, {"error": "not converted - jobs.ui.toml is broken"})
    assert client.json("GET", "/api/config")[1]["reason"] == \
        "not converted - jobs.ui.toml is broken"
    assert (tmp_path / "jobs.toml").read_bytes() == before
    assert plat.tasks == {} and plat.deleted == []
    assert not (tmp_path / "state" / "backup").exists()


def test_add_edit_delete_job_round_trip(conv_env):
    client, plat, _, tmp_path = conv_env
    v0 = _version(client)
    status, data = client.json("POST", "/api/config/jobs",
                               {"version": v0, "job": BETA})
    assert status == 200, data
    assert data["id"] == "beta" and data["version"] != v0
    assert set(data) == {"id", "version"}
    assert _version(client) == data["version"]
    assert _ids(client) == ["alpha", "beta"]
    text = (tmp_path / "jobs.toml").read_text(encoding="utf-8")
    assert text.startswith(PAGE_HEADER) and "cwd      = '{projects}'" in text
    assert plat.tasks["CC-beta"].triggers == (
        TaskTrigger("weekdays", "07:30"),)
    _, listing = client.json("GET", "/api/jobs")
    assert [j["job_id"] for j in listing["jobs"]] == ["alpha", "beta"]

    edited = dict(BETA, name="Beta renamed", schedule="manual")
    status, data2 = client.json("PUT", "/api/config/jobs/beta",
                                {"version": data["version"], "job": edited})
    assert status == 200, data2
    assert set(data2) == {"version"}
    _, cfg = client.json("GET", "/api/config")
    beta = cfg["doc"]["jobs"][1]
    assert beta["name"] == "Beta renamed" and beta["schedule"] == "manual"
    assert "CC-beta" not in plat.tasks  # manual now: its task is gone

    status, data3 = client.json("DELETE", "/api/config/jobs/beta",
                                {"version": data2["version"]})
    assert status == 200, data3
    assert _ids(client) == ["alpha"]
    assert len(list((tmp_path / "state" / "backup").glob("jobs-*.toml"))) == 3

    v = data3["version"]
    assert client.json("PUT", "/api/config/jobs/nope",
                       {"version": v, "job": BETA})[0] == 404
    assert client.json("DELETE", "/api/config/jobs/nope",
                       {"version": v})[0] == 404
    assert client.json("PUT", "/api/jobs/nope/schedule",
                       {"kind": "manual", "period": "day",
                        "version": v})[0] == 404


def test_stale_version_is_409_and_file_unchanged(conv_env):
    client, plat, _, tmp_path = conv_env
    old = _version(client)
    path = tmp_path / "jobs.toml"
    path.write_text(path.read_text(encoding="utf-8") + "# hand edit\n",
                    encoding="utf-8", newline="\n")
    before = path.read_bytes()
    for method, url, body in [
            ("POST", "/api/config/jobs", {"version": old, "job": BETA}),
            ("PUT", "/api/config/jobs/alpha", {"version": old, "job": BETA}),
            ("DELETE", "/api/config/jobs/alpha", {"version": old}),
            ("PUT", "/api/config/settings",
             {"version": old, "settings": {"projects": "x"}}),
            ("PUT", "/api/jobs/alpha/schedule",
             {"kind": "manual", "period": "day", "version": old})]:
        assert client.json(method, url, body) == (409, {"error": STALE}), url
    assert path.read_bytes() == before
    assert plat.tasks == {}
    assert not (tmp_path / "state" / "backup").exists()


def test_invalid_job_is_400_and_file_unchanged(conv_env):
    client, plat, _, tmp_path = conv_env
    v = _version(client)
    path = tmp_path / "jobs.toml"
    before = path.read_bytes()
    status, data = client.json("POST", "/api/config/jobs", {
        "version": v, "job": dict(BETA, period="week")})
    assert status == 400 and "period" in data["error"]
    # ids ignore case (Task Scheduler, NTFS)
    status, data = client.json("POST", "/api/config/jobs", {
        "version": v, "job": dict(BETA, id="ALPHA")})
    assert status == 400 and "ignore case" in data["error"]
    status, data = client.json("PUT", "/api/config/jobs/alpha", {
        "version": v, "job": dict(BETA, id="other")})
    assert status == 400 and "id" in data["error"]
    for body in ({"job": BETA}, {"version": 5, "job": BETA},
                 {"version": v}, {"version": v, "job": "x"}):
        status, data = client.json("POST", "/api/config/jobs", body)
        assert status == 400 and "error" in data, body
    status, data = client.json("PUT", "/api/config/settings",
                               {"version": v, "settings": []})
    assert status == 400
    settings = client.json("GET", "/api/config")[1]["doc"]["settings"]
    status, data = client.json("PUT", "/api/config/settings", {
        "version": v, "settings": dict(settings, port="eighty")})
    assert status == 400 and "port" in data["error"]
    assert path.read_bytes() == before
    assert plat.tasks == {}
    assert not (tmp_path / "state" / "backup").exists()


def test_delete_removes_the_task(conv_env):
    client, plat, _, tmp_path = conv_env
    v = _version(client)
    status, data = client.json("PUT", "/api/jobs/alpha/schedule",
                               dict(WEEKLY_BODY, version=v, period="day"))
    assert status == 200, data
    plat.tasks["CC-other"] = TaskSpec("CC-other", "e", "a", "w", ())
    assert "CC-alpha" in plat.tasks
    status, data = client.json("DELETE", "/api/config/jobs/alpha",
                               {"version": data["version"]})
    assert status == 200, data
    assert "CC-alpha" not in plat.tasks
    assert plat.deleted == ["CC-alpha"]
    assert set(plat.tasks) == {"CC-other"}  # only that job's task
    assert _ids(client) == []


def test_schedule_put_takes_period_and_version(conv_env):
    client, plat, _, tmp_path = conv_env
    v = _version(client)
    status, data = client.json("PUT", "/api/jobs/alpha/schedule", {
        "kind": "business_day", "n": 3, "times": ["08:00"],
        "period": "month", "version": v})
    assert status == 200, data
    assert data["schedule"] == "3rd business day 08:00"
    assert data["version"] != v and set(data) == {"schedule", "version"}
    text = (tmp_path / "jobs.toml").read_text(encoding="utf-8")
    assert "period   = 'month'" in text
    assert "schedule = { business_day = 3, times = ['08:00'] }" in text
    assert "CC-alpha" in plat.tasks
    status, data = client.json("PUT", "/api/jobs/alpha/schedule", {
        "kind": "manual", "period": "day", "version": data["version"]})
    assert status == 200, data
    text = (tmp_path / "jobs.toml").read_text(encoding="utf-8")
    assert "schedule = 'manual'" in text and "period   = 'day'" in text
    assert "CC-alpha" not in plat.tasks
    v = data["version"]
    status, data = client.json("PUT", "/api/jobs/alpha/schedule",
                               {"kind": "manual", "period": "day"})
    assert status == 400 and "version" in data["error"]
    status, data = client.json("PUT", "/api/jobs/alpha/schedule",
                               {"kind": "manual", "version": v})
    assert status == 400 and "period" in data["error"]
    status, data = client.json("PUT", "/api/jobs/alpha/schedule", {
        "kind": "days", "days": "business", "times": ["7:30"],
        "period": "day", "version": v})
    assert status == 400 and "times" in data["error"]
    assert _version(client) == v


def test_settings_save_resyncs_remind_task(conv_env):
    client, plat, _, tmp_path = conv_env
    _, cfg = client.json("GET", "/api/config")
    settings = dict(cfg["doc"]["settings"], remind_at="07:45")
    status, data = client.json("PUT", "/api/config/settings",
                               {"version": cfg["version"],
                                "settings": settings})
    assert status == 200, data
    assert set(data) == {"version"}
    assert plat.tasks["CC-remind"].triggers == (
        TaskTrigger("daily", "07:45"),)
    assert set(plat.tasks) == {"CC-remind"}  # no job task touched
    assert "remind_at  = '07:45'" in (tmp_path / "jobs.toml").read_text(
        encoding="utf-8")
    # remind_at unchanged: no Task Scheduler call
    plat.tasks.clear()
    status, data = client.json("PUT", "/api/config/settings", {
        "version": data["version"],
        "settings": dict(settings, conda_env="Other")})
    assert status == 200, data
    assert plat.tasks == {} and plat.deleted == []


def test_test_install_writes_without_any_task_call(conv_env_test):
    client, plat, _, tmp_path = conv_env_test
    _, cfg = client.json("GET", "/api/config")
    assert cfg["writable"] is True
    v = cfg["version"]
    status, data = client.json("POST", "/api/config/jobs",
                               {"version": v, "job": BETA})
    assert (status, set(data)) == (200, {"id", "version"}), data
    status, data = client.json("PUT", "/api/config/jobs/beta", {
        "version": data["version"], "job": dict(BETA, name="B2")})
    assert (status, set(data)) == (200, {"version"}), data
    status, data = client.json("PUT", "/api/jobs/alpha/schedule",
                               dict(WEEKLY_BODY, version=data["version"],
                                    period="day"))
    assert (status, set(data)) == (200, {"schedule", "version"}), data
    status, data = client.json("PUT", "/api/config/settings", {
        "version": data["version"],
        "settings": dict(cfg["doc"]["settings"], remind_at="07:45")})
    assert (status, set(data)) == (200, {"version"}), data
    status, data = client.json("DELETE", "/api/config/jobs/beta",
                               {"version": data["version"]})
    assert (status, set(data)) == (200, {"version"}), data
    text = (tmp_path / "jobs.toml").read_text(encoding="utf-8")
    assert "weekdays" in text and "07:45" in text and "Beta" not in text
    assert plat.tasks == {} and plat.deleted == []


def test_listing_carries_test_install_and_conversion(conv_env):
    client, _, _, tmp_path = conv_env
    _, data = client.json("GET", "/api/jobs")
    assert data["test_install"] is False and data["conversion"] is None
    client.server.test_install = True
    client.server.conversion = ConversionResult(
        "converted", "jobs.toml now belongs to the page",
        ["jobs-before-page-20261202-080000.toml"])
    _, data = client.json("GET", "/api/jobs")
    assert data["test_install"] is True
    assert data["conversion"] == {
        "state": "converted", "message": "jobs.toml now belongs to the page",
        "backups": ["jobs-before-page-20261202-080000.toml"]}
    (tmp_path / "jobs.toml").write_text("not toml [", encoding="utf-8")
    _, data = client.json("GET", "/api/jobs")
    assert data["config_error"]
    assert data["test_install"] is True
    assert data["conversion"]["state"] == "converted"
    # one read back from state/conversion.log says when it was written
    client.server.conversion = ConversionResult(
        "converted", "", ["jobs-before-page-20261202-080000.toml"],
        logged="2026-12-02T08:00:00")
    _, data = client.json("GET", "/api/jobs")
    assert data["conversion"]["logged"] == "2026-12-02T08:00:00"


def test_get_config_of_a_broken_file_is_409(conv_env):
    client, _, _, tmp_path = conv_env
    (tmp_path / "jobs.toml").write_text(PAGE_HEADER + "not toml [",
                                        encoding="utf-8")
    status, data = client.json("GET", "/api/config")
    assert status == 409 and "invalid TOML" in data["error"]


def test_page_writes_are_serialised(conv_env, monkeypatch):
    """Two writes with the same version: the lock spans read, check and
    replace, so exactly one wins and the other gets 409."""
    client, _, _, _ = conv_env
    from control_center import config_doc
    active = {"now": 0, "max": 0}
    real = config_doc.save

    def slow(*a, **k):
        import time
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        time.sleep(0.1)
        try:
            return real(*a, **k)
        finally:
            active["now"] -= 1
    monkeypatch.setattr(config_doc, "save", slow)
    v = _version(client)
    results = []
    threads = [threading.Thread(target=lambda: results.append(client.json(
        "PUT", "/api/jobs/alpha/schedule",
        {"kind": "manual", "period": "day", "version": v})[0]))
        for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200, 409, 409]
    assert active["max"] == 1


def test_reload_failure_after_save_is_409(conv_env, monkeypatch):
    client, _, _, _ = conv_env
    from control_center import server as srv

    def boom(path, *a, **k):
        raise srv.ConfigError("boom")
    v = _version(client)
    monkeypatch.setattr(srv, "load_config", boom)
    status, data = client.json("PUT", "/api/jobs/alpha/schedule",
                               {"kind": "manual", "period": "day",
                                "version": v})
    assert status == 409 and "boom" in data["error"]


def test_write_oserror_is_readable_500(conv_env, monkeypatch):
    client, _, _, _ = conv_env
    from control_center import config_doc

    def boom(*a, **k):
        raise PermissionError("backup folder is read-only")
    monkeypatch.setattr(config_doc, "_backup", boom)
    status, data = client.json("DELETE", "/api/config/jobs/alpha",
                               {"version": _version(client)})
    assert status == 500
    assert data["error"].startswith("could not write jobs.toml: ")
    assert "read-only" in data["error"]


def test_sync_error_is_reported_with_the_new_version(conv_env):
    client, plat, _, tmp_path = conv_env

    def refuse(spec):
        raise RuntimeError("Task Scheduler said no")
    plat.register_task = refuse
    v = _version(client)
    status, data = client.json("POST", "/api/config/jobs",
                               {"version": v, "job": BETA})
    assert status == 200
    assert data["sync_error"] == "Task Scheduler said no"
    assert data["version"] == _version(client) and data["id"] == "beta"


def test_config_writes_need_the_header_and_host(conv_env):
    client, plat, _, tmp_path = conv_env
    before = (tmp_path / "jobs.toml").read_bytes()
    body = {"version": _version(client)}
    assert client.call("DELETE", "/api/config/jobs/alpha", body,
                       header=False)[0] == 403
    status, _, _ = client.call("DELETE", "/api/config/jobs/alpha", body,
                               host="evil.example:80")
    assert status == 403
    assert (tmp_path / "jobs.toml").read_bytes() == before


def test_page_job_api_is_gone(conv_env):
    client, _, _, _ = conv_env
    assert client.json("POST", "/api/ui-jobs", {"name": "x"})[0] == 404
    assert client.json("PUT", "/api/ui-jobs/alpha", {"name": "x"})[0] == 404
    assert client.json("DELETE", "/api/ui-jobs/alpha")[0] == 404


def test_unreadable_file_names_the_real_reason(conv_env):
    client, _, _, tmp_path = conv_env
    v = _version(client)
    path = tmp_path / "jobs.toml"
    client.server.conversion = ConversionResult("done")
    path.write_bytes(path.read_bytes().replace(b"Analytics", b"Gr\xfc\xdfe"))
    for method, url, body in [
            ("DELETE", "/api/config/jobs/alpha", {"version": v}),
            ("PUT", "/api/jobs/alpha/schedule",
             {"kind": "manual", "period": "day", "version": v})]:
        status, data = client.json(method, url, body)
        assert status == 409, data
        assert "not UTF-8" in data["error"], data
        assert "not been converted" not in data["error"]
    path.unlink()
    status, data = client.json("DELETE", "/api/config/jobs/alpha",
                               {"version": v})
    assert status == 409 and "cannot read" in data["error"], data


@pytest.mark.parametrize("fail", ["register_task", "list_tasks"])
def test_any_sync_failure_still_answers_with_the_new_version(conv_env, fail):
    client, plat, _, tmp_path = conv_env

    def boom(*a):
        raise ValueError("unexpected answer from Task Scheduler")
    setattr(plat, fail, boom)
    v = _version(client)
    # register_task fails on the add, list_tasks on the delete
    status, data = client.json("POST", "/api/config/jobs",
                               {"version": v, "job": BETA})
    assert status == 200, data
    if fail == "register_task":
        assert "unexpected answer" in data["sync_error"]
    status, data = client.json("DELETE", "/api/config/jobs/beta",
                               {"version": data["version"]})
    assert status == 200, data
    if fail == "list_tasks":
        assert "unexpected answer" in data["sync_error"]
    assert data["version"] == _version(client)
    settings = client.json("GET", "/api/config")[1]["doc"]["settings"]
    status, data = client.json("PUT", "/api/config/settings", {
        "version": data["version"],
        "settings": dict(settings, remind_at="07:45")})
    assert status == 200, data
    if fail == "register_task":
        assert "unexpected answer" in data["sync_error"]


# ----------------------------------------------------------------- guide

def _guide_static(tmp_path, monkeypatch, png=None):
    """A temp copy of the real static files; optionally one screenshot."""
    import shutil
    from control_center import server as srv
    static = tmp_path / "static_copy"
    static.mkdir()
    for name in ("index.html", "design-system.css", "guide.html"):
        shutil.copy(srv.STATIC_DIR / name, static / name)
    if png is not None:
        img = static / "guide" / "img"
        img.mkdir(parents=True)
        (img / "shot-01-jobs.png").write_bytes(png)
    monkeypatch.setattr(srv, "STATIC_DIR", static)
    return static


def test_guide_is_served_with_css(env):
    client, _, _, _ = env
    status, headers, raw = client.call("GET", "/guide")
    assert status == 200
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    text = raw.decode()
    assert "--grey-1" in text
    assert "__DS_CSS__" not in text
    assert 'id="checks"' in text


def test_guide_image_is_served(env, tmp_path, monkeypatch):
    client, _, _, _ = env
    png = b"\x89PNG\r\n\x1a\n\x00\xff\r\n\r\nrest"
    _guide_static(tmp_path, monkeypatch, png)
    status, headers, raw = client.call("GET", "/guide/img/shot-01-jobs.png")
    assert status == 200
    assert headers["Content-Type"] == "image/png"
    assert headers["Cache-Control"] == "no-cache"
    assert raw == png


def test_guide_image_refuses_other_names(env, tmp_path, monkeypatch):
    client, _, _, _ = env
    static = _guide_static(tmp_path, monkeypatch, b"png")
    (static / "guide" / "img" / "x.js").write_text("x")
    # a file that really carries the trailing newline: only the name check
    # (not a missing file) can refuse it
    (static / "guide" / "img" / "shot-01-jobs.png\n").write_bytes(b"png")
    (static / "guide" / "img" / "shot-1-a.png").write_bytes(b"png")
    for name in ("x.js", "%2e%2e", "..%2findex.html", "shot-1-a.png",
                 "shot-01-Jobs.png", "shot-02-missing.png",
                 "shot-01-jobs.png%0A"):
        status, _, _ = client.call("GET", f"/guide/img/{name}")
        assert status == 404, name
    assert client.call("GET", "/guide/img/../index.html")[0] == 404
    assert client.call("GET", "/guide/img")[0] == 404



def test_guide_needs_good_host(env):
    client, _, _, _ = env
    port = client.base.rsplit(":", 1)[1]
    assert client.call("GET", "/guide", host=f"evil.example:{port}")[0] \
        == 403
    assert client.call("GET", "/guide/img/shot-01-a.png",
                       host=f"evil.example:{port}")[0] == 403


DELIVER_JOB = JOB + ("outputs = [{ source = '{projects}/out/a.csv', "
                     "deliver_to = '{projects}/T' }]\n")


@pytest.fixture
def dl_env(tmp_path):
    """A job with one copy output."""
    yield from _serve(tmp_path, FakePlatform(), job=DELIVER_JOB)


def _key(tmp_path, name="a.csv"):
    """rule_key of DELIVER_JOB's output (of `name`)."""
    return f"file|{tmp_path}/out/{name}|copy|{tmp_path}/T"


def _failed_run(store, written=True, key=None):
    from control_center.delivery import Written
    rec = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    rec.outcome = "succeeded"
    rec.deliveries = [{"rule": 0, "status": "failed", "target": "T",
                       "files": 0, "reason": "r",
                       "key": key or _key(store.root.parent)}]
    store.save(rec)
    if written:
        store.write_written("alpha", rec.run_id, Written([]))
    return rec


def test_deliver_again_endpoint_spawns(dl_env):
    client, plat, store, tmp_path = dl_env
    rec = _failed_run(store)
    status, data = client.json("POST",
                               f"/api/runs/alpha/{rec.run_id}/deliver")
    assert (status, data) == (202, {"started": True})
    assert plat.spawned == [([sys.executable, "-m", "control_center",
                              "deliver", "alpha", rec.run_id], tmp_path)]


def test_deliver_again_refuses_without_failed_items(dl_env):
    client, plat, store, tmp_path = dl_env
    ok = store.new_run("alpha", "manual", ["Go"], 1, NOW)
    ok.outcome = "succeeded"
    ok.deliveries = [{"rule": 0, "status": "delivered", "target": "T",
                      "files": 1, "reason": "", "key": _key(tmp_path)}]
    store.save(ok)
    gone = _failed_run(store, written=False)
    # the failed rule was removed (or changed) since the run
    removed = _failed_run(store, key=_key(tmp_path, "old.csv"))
    legacy = _failed_run(store)
    legacy.deliveries[0].pop("key")  # written before items had a key
    store.save(legacy)
    for rec in (ok, gone, removed, legacy):
        status, data = client.json("POST",
                                   f"/api/runs/alpha/{rec.run_id}/deliver")
        assert (status, data) == (400, {"error": "nothing to deliver again"})
    assert client.json("POST", "/api/runs/alpha/20200101-000000/deliver")[0] \
        == 404
    assert client.json("POST", "/api/runs/nope/x/deliver")[0] == 404
    assert plat.spawned == []


def test_deliver_again_busy_is_409(dl_env):
    client, plat, store, _ = dl_env
    rec = _failed_run(store)
    assert store.acquire("alpha", 1, NOW) is not None
    assert client.json("POST", f"/api/runs/alpha/{rec.run_id}/deliver")[0] \
        == 409
    assert plat.spawned == []


def test_deliver_again_needs_good_host(dl_env):
    client, plat, store, _ = dl_env
    rec = _failed_run(store)
    port = client.base.rsplit(":", 1)[1]
    path = f"/api/runs/alpha/{rec.run_id}/deliver"
    assert client.call("POST", path, host=f"evil.example:{port}")[0] == 403
    assert client.call("POST", path, header=False)[0] == 403
    assert plat.spawned == []


# ------------------------------------------------------- outputs API

OUT_JOB = (
    "[[job]]\n"
    "id = 'alpha'\n"
    "name = 'Alpha'\n"
    "cwd = '{projects}'\n"
    "period = 'day'\n"
    "schedule = 'manual'\n"
    "steps = [{ name = 'Make', cmd = 'a.py' }, { name = 'Pub', cmd = 'b.py' }]\n"
    "post = [{ check = 'modified', glob = '{projects}/set/*.csv' }]\n"
    "[job.vars]\n"
    "KEPT = 'x'\n"
    "[[job.outputs]]\n"
    "source = '{projects}/out/Report_2027_02.csv'\n"
    "deliver_to = '{projects}/deliver'\n"
    "[[job.outputs]]\n"
    "source = '{projects}/out/b.csv'\n"
    "deliver_to = '{projects}/deliver'\n"
    "how = 'env:REPORT_DIR'\n"
    "setting_folder = '{projects}/set'\n"
)

A_PY = ("import os\n"
        "n = os.environ.get('NAME_X')\n"
        "d = os.environ.get('REPORT_DIR', r'D:\\Tools\\Reports')\n"
        "o = os.environ['OUT_DIR']\n")
B_PY = "x = r'D:\\Tools\\Reports\\final.csv'\n"


def B_KEY(tmp_path):
    """rule_key of OUT_JOB's second output."""
    return f"file|{tmp_path}/out/b.csv|env:REPORT_DIR|{tmp_path}/deliver"


@pytest.fixture
def out_env(tmp_path):
    (tmp_path / "a.py").write_text(A_PY, encoding="utf-8")
    (tmp_path / "b.py").write_text(B_PY, encoding="utf-8")
    yield from _serve(tmp_path, FakePlatform(), job=OUT_JOB)


def _written_run(store, tmp_path, paths, when=NOW, deliveries=()):
    from control_center.delivery import Written
    rec = store.new_run("alpha", "manual", ["Make", "Pub"], 1, when)
    rec.outcome = "succeeded"
    rec.deliveries = list(deliveries)
    store.save(rec)
    store.write_written("alpha", rec.run_id, Written(
        [{"path": str(p), "size": 1, "mtime": "2026-11-30T09:00:00"}
         for p in paths], "cap"))
    return rec


def test_outputs_lists_latest_written_and_watched(out_env):
    client, plat, store, tmp_path = out_env
    old = _written_run(store, tmp_path, [tmp_path / "old.csv"],
                       when=NOW - timedelta(days=2))
    new = _written_run(store, tmp_path, [tmp_path / "out" / "b.csv"],
                       deliveries=[{"rule": 1, "status": "delivered",
                                    "target": "T", "files": 1,
                                    "reason": "", "key": B_KEY(tmp_path)}])
    bare = store.new_run("alpha", "manual", ["Make", "Pub"], 1,
                         NOW + timedelta(hours=1))  # newest, no written list
    status, data = client.json("GET", "/api/jobs/alpha/outputs")
    assert status == 200
    assert data["run_id"] == new.run_id != old.run_id != bare.run_id
    assert [e["path"] for e in data["written"]] == [
        str(tmp_path / "out" / "b.csv")]
    assert data["incomplete"] == "cap"
    assert {"folder": str(tmp_path), "origin": "job folder"} in data["watched"]
    assert [s["how"] for s in data["settings"]] == [
        "env:REPORT_DIR", "env:OUT_DIR", "env:NAME_X"]
    assert data["settings"][0] == {
        "how": "env:REPORT_DIR", "name": "REPORT_DIR",
        "default": "D:\\Tools\\Reports", "file": "a.py", "line": 3,
        "folder_like": True}
    assert {"folder": "D:\\Tools\\Reports", "file": "b.py", "line": 1} \
        in data["paths"]
    assert data["rules"] == [
        {"index": 0, "status": None, "target": None, "reason": None,
         "source": f"{tmp_path}/out/Report_2027_02.csv",
         "setting_folder": None},
        {"index": 1, "status": "delivered", "target": "T", "reason": "",
         "source": f"{tmp_path}/out/b.csv",
         "setting_folder": str(tmp_path / "set")}]


def test_outputs_match_statuses_to_rules_by_key(tmp_path):
    """Rule 0 was removed after the run: the old rule 1 is output 1 now
    and shows its own status, never the removed rule's."""
    job = OUT_JOB.replace(
        "[[job.outputs]]\n"
        "source = '{projects}/out/Report_2027_02.csv'\n"
        "deliver_to = '{projects}/deliver'\n", "")
    for client, plat, store, _ in _serve(tmp_path, FakePlatform(), job=job):
        old_a = {"rule": 0, "status": "failed", "target": "T", "files": 0,
                 "reason": "gone", "key": "file|x|copy|y"}
        _written_run(store, tmp_path, [], deliveries=[old_a])
        rules = client.json("GET", "/api/jobs/alpha/outputs")[1]["rules"]
        assert [(r["index"], r["status"], r["target"], r["reason"])
                for r in rules] == [(0, None, None, None)]
        legacy = dict(old_a, key=None)
        del legacy["key"]
        _written_run(store, tmp_path, [], deliveries=[legacy],
                     when=NOW + timedelta(minutes=1))
        rules = client.json("GET", "/api/jobs/alpha/outputs")[1]["rules"]
        assert rules[0]["status"] is None  # an item without key: no rule
        own = {"rule": 1, "status": "delivered", "target": "T", "files": 1,
               "reason": "", "key": B_KEY(tmp_path)}
        _written_run(store, tmp_path, [], deliveries=[old_a, own],
                     when=NOW + timedelta(minutes=2))
        rules = client.json("GET", "/api/jobs/alpha/outputs")[1]["rules"]
        assert [(r["index"], r["status"], r["target"], r["reason"])
                for r in rules] == [(0, "delivered", "T", "")]


def test_outputs_before_any_run(out_env):
    client, *_ = out_env
    status, data = client.json("GET", "/api/jobs/alpha/outputs")
    assert status == 200
    assert data["run_id"] is None and data["written"] == []
    assert data["incomplete"] is None
    assert [r["status"] for r in data["rules"]] == [None, None]
    assert client.json("GET", "/api/jobs/nope/outputs")[0] == 404


def _ph(rel):
    """A path below the projects folder as jobs.toml holds it."""
    return "{projects}" + os.sep + rel


def _preview(client, rule, index=None):
    return client.json("POST", "/api/jobs/alpha/outputs/preview",
                       {"rule": rule, "index": index})


def test_preview_target_and_date_note(out_env):
    client, plat, store, tmp_path = out_env
    rule = {"source": "{projects}/out/Report_2027_02.csv",
            "deliver_to": "{projects}/deliver", "versions": "history",
            "subfolder": "{YYYY}_{MM}"}
    status, data = _preview(client, rule)
    assert status == 200
    assert data["target"] == str(tmp_path / "deliver" / "2026_11")  # NOW
    assert data["generalized"] == _ph("out/Report_<date>.csv")
    assert data["source_path"] == f"{tmp_path}/out/Report_<date>.csv"
    assert data["date_note"] == "matches each month's folder"
    assert (data["setting_folder"], data["moves"], data["later_step_reads"],
            data["replaces_post"], data["conflict"]) == (None, [], False, [],
                                                         None)
    assert data["suggested_how"] == "copy"
    # the run date follows the file's own date when asked, null without one
    src = dict(rule, date="source")
    assert _preview(client, src)[1]["target"] is None
    _written_run(store, tmp_path, [tmp_path / "out" / "Other.csv"])
    assert _preview(client, src)[1]["target"] is None  # no file matches
    _written_run(store, tmp_path, [tmp_path / "out" / "Report_2027_03.csv"],
                 when=NOW + timedelta(seconds=30))
    assert _preview(client, src)[1]["target"] == str(
        tmp_path / "deliver" / "2027_03")
    _written_run(store, tmp_path, [tmp_path / "out" / "Report_2027_02.csv"],
                 when=NOW + timedelta(minutes=1))
    assert _preview(client, src)[1]["target"] == str(
        tmp_path / "deliver" / "2027_02")
    plain = _preview(client, {"source": "{projects}/out/a.csv",
                              "deliver_to": "{projects}/deliver"})[1]
    assert plain["date_note"] is None
    assert plain["target"] == str(tmp_path / "deliver")


def test_preview_date_note_by_widest_part(out_env):
    client, _, _, tmp_path = out_env
    base = {"deliver_to": "{projects}/deliver"}
    for source, note in [
            ("{projects}/2027/a_2027_02_03.csv", "matches each day's folder"),
            ("{projects}/2027/a.csv", "matches each year's folder")]:
        assert _preview(client, dict(base, source=source))[1]["date_note"] \
            == note


def test_preview_rejects_an_invalid_rule(out_env):
    client, *_ = out_env
    status, data = _preview(client, {"source": "x", "deliver_to": "y",
                                     "how": "nonsense"})
    assert status == 400 and "how 'nonsense'" in data["error"]
    assert client.json("POST", "/api/jobs/alpha/outputs/preview",
                       {"rule": "x"})[0] == 400
    assert client.json("POST", "/api/jobs/alpha/outputs/preview",
                       {"rule": {}, "index": "a"})[0] == 400


def test_preview_proposes_common_folder(out_env):
    client, plat, store, tmp_path = out_env
    a = tmp_path / "_Reports" / "A" / "2027_02" / "a.csv"
    b = tmp_path / "_Reports" / "B" / "2027_02" / "b.csv"
    rule = {"source": str(a), "deliver_to": "{projects}/deliver",
            "how": "env:OUT_DIR"}  # no default, no setting_folder
    # without a run there is nothing to propose from
    assert _preview(client, rule)[1]["setting_folder"] is None
    c = tmp_path / "csv" / "c.csv"  # unrelated, also in the job folder
    _written_run(store, tmp_path, [a, b, c])
    status, data = _preview(client, rule)
    assert status == 200
    assert data["setting_folder"] == _ph("_Reports")
    assert data["setting_folder_path"] == str(tmp_path / "_Reports")
    assert data["moves"] == [str(a), str(b)]
    assert data["replaces_post"] == []
    # the level chosen in the dialog decides what moves
    deeper = _preview(client, dict(
        rule, setting_folder=str(tmp_path / "_Reports" / "A")))[1]
    assert deeper["moves"] == [str(a)]
    up = _preview(client, dict(rule, setting_folder=str(tmp_path)))[1]
    assert up["moves"] == [str(a), str(b), str(c)]


def test_preview_proposes_a_single_files_own_folder(out_env):
    client, plat, store, tmp_path = out_env
    x = tmp_path / "out" / "x.csv"
    _written_run(store, tmp_path, [x])
    data = _preview(client, {"source": str(x), "deliver_to": "{projects}/d",
                             "how": "env:OUT_DIR"})[1]
    assert data["setting_folder"] == _ph("out")
    assert data["moves"] == [str(x)]


def test_preview_setting_folder_prefers_given_then_default(out_env):
    client, plat, store, tmp_path = out_env
    rule = {"source": "{projects}/out/x.csv", "deliver_to": "{projects}/d",
            "how": "env:REPORT_DIR"}
    data = _preview(client, rule)[1]
    assert data["setting_folder"] == data["setting_folder_path"] \
        == "D:\\Tools\\Reports"  # outside the projects folder: as it is
    rule["setting_folder"] = "{projects}/mine"
    assert _preview(client, rule)[1]["setting_folder"] == _ph("mine")
    assert _preview(client, rule)[1]["setting_folder_path"] == str(
        tmp_path / "mine")


def test_preview_later_step_reads(out_env):
    client, *_ = out_env
    rule = {"source": "{projects}/out/x.csv", "deliver_to": "{projects}/d",
            "how": "env:REPORT_DIR", "setting_folder": "D:\\Tools\\Reports"}
    data = _preview(client, rule)[1]
    assert data["later_step_reads"] is True  # step Pub names that folder
    assert data["suggested_how"] == "copy"
    assert data["skipped_setting"] == "env:REPORT_DIR"
    rule["setting_folder"] = "D:\\Tools\\Elsewhere"
    data = _preview(client, rule)[1]
    assert data["later_step_reads"] is False
    assert data["skipped_setting"] is None


def test_preview_suggests_a_setting_that_holds_the_source(out_env):
    client, *_ = out_env
    rule = {"source": "D:\\Tools\\Reports\\x.csv",
            "deliver_to": "{projects}/d"}
    data = _preview(client, rule)[1]
    # the default folder is read by a later step, so copy stays the answer,
    # and the page can say which setting was passed over
    assert data["suggested_how"] == "copy"
    assert data["skipped_setting"] == "env:REPORT_DIR"
    rule["source"] = "{projects}/elsewhere/x.csv"
    data = _preview(client, rule)[1]
    assert data["suggested_how"] == "copy"
    assert data["skipped_setting"] is None  # no setting holds it


def test_preview_suggests_setting_when_nobody_reads_the_folder(tmp_path):
    (tmp_path / "a.py").write_text(
        "import os\nd = os.environ.get('REPORT_DIR', r'D:\\Tools\\R')\n",
        encoding="utf-8")
    job = OUT_JOB.replace("cmd = 'b.py'", "cmd = 'echo hi'")
    for client, *_ in _serve(tmp_path, FakePlatform(), job=job):
        rule = {"source": "D:\\Tools\\R\\x.csv",
                "deliver_to": "{projects}/d"}
        data = _preview(client, rule)[1]
        assert data["suggested_how"] == "env:REPORT_DIR"
        assert data["skipped_setting"] is None


def test_preview_replaces_post_check(out_env):
    client, *_ = out_env
    rule = {"source": "{projects}/out/x.csv", "deliver_to": "{projects}/d",
            "how": "env:REPORT_DIR", "setting_folder": "{projects}/set"}
    assert _preview(client, rule)[1]["replaces_post"] == [0]
    rule["setting_folder"] = "D:\\Tools\\Elsewhere"
    assert _preview(client, rule)[1]["replaces_post"] == []
    rule.update(how="copy")
    del rule["setting_folder"]
    assert _preview(client, rule)[1]["replaces_post"] == []


def test_preview_conflict(out_env):
    client, *_ = out_env
    rule = {"source": "{projects}/out/x.csv", "deliver_to": "{projects}/d",
            "how": "env:REPORT_DIR", "setting_folder": "{projects}/s"}
    assert _preview(client, rule)[1]["conflict"] == \
        "env:REPORT_DIR is already used by output 2"
    assert _preview(client, rule, index=1)[1]["conflict"] is None
    assert _preview(client, dict(rule, how="env:OTHER"))[1]["conflict"] is None


def test_outputs_needs_good_host(out_env):
    client, *_ = out_env
    port = client.base.rsplit(":", 1)[1]
    host = f"evil.example:{port}"
    assert client.call("GET", "/api/jobs/alpha/outputs", host=host)[0] == 403
    assert client.call("POST", "/api/jobs/alpha/outputs/preview",
                       {"rule": {}}, host=host)[0] == 403
    assert client.call("POST", "/api/jobs/alpha/outputs/preview",
                       {"rule": {}}, header=False)[0] == 403


def _own_job(tmp_path, steps, extra=""):
    return (OUT_JOB.split("steps = ")[0] + f"steps = {steps}\n" + extra
            ).replace("cwd = '{projects}'\n", "cwd = '{projects}'\n", 1)


def test_preview_proposes_the_watched_folder_itself(tmp_path):
    job = _own_job(tmp_path, "[{ name = 'Make', cmd = 'echo hi' }]",
                   "watch = ['{projects}/_Reports']\n")
    for client, plat, store, _ in _serve(tmp_path, FakePlatform(), job=job):
        a = tmp_path / "_Reports" / "A" / "2027_02" / "a.csv"
        b = tmp_path / "_Reports" / "B" / "2027_02" / "b.csv"
        _written_run(store, tmp_path, [a, b])
        rule = {"source": str(a), "deliver_to": "{projects}/deliver",
                "how": "env:OUT_DIR"}
        data = _preview(client, rule)[1]
        assert data["setting_folder"] == _ph("_Reports")
        assert data["moves"] == [str(a), str(b)]


def test_preview_job_var_overrides_the_literal_default(tmp_path):
    (tmp_path / "a.py").write_text(A_PY, encoding="utf-8")
    job = _own_job(tmp_path, "[{ name = 'Make', cmd = 'a.py' }]",
                   "[job.vars]\nREPORT_DIR = '{projects}/_Reports'\n")
    for client, *_ in _serve(tmp_path, FakePlatform(), job=job):
        rule = {"source": "{projects}/_Reports/x.csv",
                "deliver_to": "{projects}/d", "how": "env:REPORT_DIR"}
        data = _preview(client, rule)[1]
        assert data["setting_folder"] == _ph("_Reports")
        # the var, not D:\Tools\Reports, holds the source
        copy = {"source": "{projects}/_Reports/x.csv",
                "deliver_to": "{projects}/d"}
        assert _preview(client, copy)[1]["suggested_how"] == "env:REPORT_DIR"


def test_preview_option_rule_reads_from_its_own_step(tmp_path):
    (tmp_path / "c.py").write_text("x = r'D:\\Tools\\Mid\\x.csv'\n",
                                   encoding="utf-8")
    job = _own_job(tmp_path, "[{ name = 'Make', cmd = 'echo a' }, "
                   "{ name = 'Pub', cmd = 'c.py' }, "
                   "{ name = 'Final', cmd = 'echo b' }]")
    for client, *_ in _serve(tmp_path, FakePlatform(), job=job):
        rule = {"source": "{projects}/out/x.csv", "deliver_to": "{projects}/d",
                "setting_folder": "D:\\Tools\\Mid"}
        # step Pub (after Make) reads the folder; Final comes after Pub
        assert _preview(client, dict(
            rule, how="option:Make:--out-dir"))[1]["later_step_reads"] is True
        assert _preview(client, dict(
            rule, how="option:Final:--out-dir"))[1]["later_step_reads"] is False


@pytest.mark.parametrize("step_cwd", [None, "sub"])
def test_preview_reads_a_relative_setting_value_in_its_step_folder(
        tmp_path, step_cwd):
    """argparse/env default 'output' is the folder below the step's cwd
    (else the job's cwd), not below the Control Center's own folder."""
    base = tmp_path / step_cwd if step_cwd else tmp_path
    base.mkdir(exist_ok=True)
    (base / "c.py").write_text(
        "import os\nd = os.environ.get('OUT_DIR', 'output')\n",
        encoding="utf-8")
    cwd = f", cwd = '{{projects}}/{step_cwd}'" if step_cwd else ""
    job = _own_job(tmp_path, f"[{{ name = 'Make', cmd = 'c.py'{cwd} }}]")
    for client, plat, store, _ in _serve(tmp_path, FakePlatform(), job=job):
        x = base / "output" / "x.csv"
        _written_run(store, tmp_path, [x])
        rule = {"source": str(x), "deliver_to": "{projects}/d",
                "how": "env:OUT_DIR"}
        data = _preview(client, rule)[1]
        assert data["setting_folder_path"] == str(base / "output")
        assert data["moves"] == [str(x)]
        copy = {"source": str(x), "deliver_to": "{projects}/d"}
        assert _preview(client, copy)[1]["suggested_how"] == "env:OUT_DIR"


def test_preview_without_a_deliver_to_shows_no_target(out_env):
    client, *_ = out_env
    status, data = _preview(client, {"source": "{projects}/out/a.csv"})
    assert status == 200 and data["target"] is None
    status, data = _preview(client, {"source": "{projects}/out/a.csv",
                                     "deliver_to": "out"})
    assert status == 400 and "deliver_to must be an absolute folder" \
        in data["error"]


def test_preview_writes_paths_with_the_projects_placeholder(out_env):
    """A rule saved from the preview keeps {projects}, so it still matches
    when the projects folder moves (another user, another OneDrive)."""
    client, plat, store, tmp_path = out_env
    x = tmp_path / "out" / "2027_02" / "x.csv"
    _written_run(store, tmp_path, [x])
    data = _preview(client, {"source": str(x), "deliver_to": "{projects}/d",
                             "how": "env:OUT_DIR"})[1]
    assert data["generalized"] == _ph(os.path.join("out", "<date>", "x.csv"))
    assert data["source_path"] == str(tmp_path / "out" / "<date>" / "x.csv")
    assert data["setting_folder"] == _ph("out")
    assert data["setting_folder_path"] == str(tmp_path / "out")
    outside = _preview(client, {"source": "D:\\Data\\y.csv",
                                "deliver_to": "{projects}/d"})[1]
    assert outside["generalized"] == outside["source_path"] == "D:\\Data\\y.csv"


@pytest.mark.parametrize("name", ["{weird}.csv", "a}b.csv", "a{b.csv"])
def test_preview_refuses_braces_in_a_written_path(out_env, name):
    client, plat, store, tmp_path = out_env
    status, data = _preview(client, {"source": str(tmp_path / "out" / name),
                                     "deliver_to": "{projects}/d"})
    assert (status, data) == (400, {"error": "This path contains { or } and "
                                             "cannot be used for an output."})
