import json
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import pytest

from control_center.platform import TaskSpec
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


@pytest.fixture
def env(tmp_path):
    write_config(tmp_path, JOB)
    plat = FakePlatform()
    server = make_server(tmp_path, plat, port=0, now=lambda: NOW)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    store = StateStore(tmp_path / "state", machine_id(plat.computer_name()),
                       plat.pid_alive)
    client = Client(server.server_address[1])
    client.server = server
    yield client, plat, store, tmp_path
    server.shutdown()
    server.server_close()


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


def test_schedule_put_saves_and_syncs(env):
    client, plat, _, tmp_path = env
    status, data = client.json("PUT", "/api/jobs/alpha/schedule", {
        "kind": "days", "days": "business", "times": ["07:30", "09:00"]})
    assert status == 200
    assert data == {"schedule": "workdays 07:30 (+1)"}
    assert "days = 'business'" in (tmp_path / "jobs.toml").read_text()
    assert "CC-alpha" in plat.tasks


def test_schedule_put_invalid_400(env):
    client, plat, _, tmp_path = env
    before = (tmp_path / "jobs.toml").read_text()
    status, data = client.json("PUT", "/api/jobs/alpha/schedule", {
        "kind": "days", "days": "business", "times": ["7:30"]})
    assert status == 400
    assert "times" in data["error"]
    assert (tmp_path / "jobs.toml").read_text() == before
    assert plat.tasks == {}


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


def test_schedule_reload_failure_409(env, monkeypatch):
    client, _, _, _ = env
    from control_center import server as srv
    calls = {"n": 0}
    real = srv.load_config

    def flaky(path, *a, **k):
        calls["n"] += 1
        if calls["n"] >= 2:  # first call is the pre-check
            raise srv.ConfigError("boom")
        return real(path, *a, **k)
    monkeypatch.setattr(srv, "load_config", flaky)
    status, data = client.json("PUT", "/api/jobs/alpha/schedule",
                               {"kind": "manual"})
    assert status == 409 and "boom" in data["error"]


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


def test_schedule_puts_are_serialised(env, monkeypatch):
    client, _, _, _ = env
    from control_center import server as srv
    active = {"now": 0, "max": 0}
    real = srv.save_schedule

    def slow(*a, **k):
        import time
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        time.sleep(0.1)
        try:
            return real(*a, **k)
        finally:
            active["now"] -= 1
    monkeypatch.setattr(srv, "save_schedule", slow)
    results = []
    threads = [threading.Thread(target=lambda: results.append(client.json(
        "PUT", "/api/jobs/alpha/schedule", {"kind": "manual"})[0]))
        for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [200, 200, 200]
    assert active["max"] == 1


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


# ------------------------------------------------------------ page jobs

WEEKLY_BODY = {"kind": "weekdays", "weekdays": ["tue", "thu"],
               "times": ["09:00"]}


def _script(tmp_path, name="export.py"):
    folder = tmp_path / "tools"
    folder.mkdir(exist_ok=True)
    p = folder / name
    p.write_text("print('hi')\n", encoding="utf-8")
    return str(p)


def _ui_body(tmp_path, **over):
    body = {"path": _script(tmp_path), "name": "Export", "args": "--quiet",
            "schedule": {"kind": "days", "days": "business",
                         "times": ["07:30"]}}
    body.update(over)
    return body


def _add(client, tmp_path, **over):
    status, data = client.json("POST", "/api/ui-jobs",
                               _ui_body(tmp_path, **over))
    assert status == 200, data
    return data["id"]


def test_pick_file_endpoint(env):
    client, plat, _, _ = env
    plat.picked = "D:\\Tools\\x.py"
    assert client.json("POST", "/api/pick-file") == (
        200, {"path": "D:\\Tools\\x.py", "paths": ["D:\\Tools\\x.py"]})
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


def test_ui_job_add_edit_delete(env):
    client, plat, _, tmp_path = env
    jid = _add(client, tmp_path, schedule={
        "kind": "days", "days": "business", "times": ["07:30"]})
    assert jid == "export"
    _, _, raw = client.call("GET", "/api/jobs")
    job = next(j for j in json.loads(raw)["jobs"] if j["job_id"] == jid)
    assert job["source"] == "jobs.ui.toml"
    assert job["script"] == _script(tmp_path)
    assert job["args"] == "--quiet"
    alpha = next(j for j in json.loads(raw)["jobs"]
                 if j["job_id"] == "alpha")
    assert alpha["script"] == "" and alpha["args"] == ""
    assert "CC-export" in plat.tasks
    assert (tmp_path / "jobs.ui.toml").exists()

    status, data = client.json("PUT", f"/api/ui-jobs/{jid}", _ui_body(
        tmp_path, name="Renamed", args="", schedule=WEEKLY_BODY))
    assert (status, data) == (200, {"id": jid})
    _, _, raw = client.call("GET", "/api/jobs")
    job = next(j for j in json.loads(raw)["jobs"] if j["job_id"] == jid)
    assert job["name"] == "Renamed" and job["args"] == ""
    assert job["schedule_raw"]["kind"] == "weekdays"
    assert plat.tasks["CC-export"].triggers[0].kind == "weekly"

    status, data = client.json("DELETE", f"/api/ui-jobs/{jid}")
    assert (status, data) == (200, {"deleted": jid})
    assert "CC-export" not in plat.tasks
    _, _, raw = client.call("GET", "/api/jobs")
    assert [j["job_id"] for j in json.loads(raw)["jobs"]] == ["alpha"]
    assert list((tmp_path / "state" / "backup").glob("jobs.ui-*.toml"))


def test_ui_job_add_invalid_400(env):
    client, plat, _, tmp_path = env
    status, data = client.json("POST", "/api/ui-jobs", _ui_body(
        tmp_path, path=str(tmp_path / "missing.py")))
    assert status == 400 and "not found" in data["error"]
    status, data = client.json("POST", "/api/ui-jobs", _ui_body(
        tmp_path, schedule={"kind": "days", "days": "business",
                            "times": ["7:30"]}))
    assert status == 400 and "times" in data["error"]
    status, data = client.json("POST", "/api/ui-jobs", {"name": "x"})
    assert status == 400
    status, data = client.json("POST", "/api/ui-jobs", _ui_body(
        tmp_path, name=5))
    assert status == 400
    assert not (tmp_path / "jobs.ui.toml").exists()


def test_ui_job_unknown_id_404(env):
    client, _, _, tmp_path = env
    assert client.json("PUT", "/api/ui-jobs/nope",
                       _ui_body(tmp_path))[0] == 404
    assert client.json("DELETE", "/api/ui-jobs/nope")[0] == 404


def test_ui_job_put_on_jobs_toml_job_409(env):
    client, _, _, tmp_path = env
    before = (tmp_path / "jobs.toml").read_text()
    status, data = client.json("PUT", "/api/ui-jobs/alpha",
                               _ui_body(tmp_path))
    assert status == 409 and "jobs.toml" in data["error"]
    status, data = client.json("DELETE", "/api/ui-jobs/alpha")
    assert status == 409 and "jobs.toml" in data["error"]
    assert (tmp_path / "jobs.toml").read_text() == before
    assert not (tmp_path / "jobs.ui.toml").exists()


def test_schedule_put_weekdays_on_page_job(env):
    client, plat, _, tmp_path = env
    jid = _add(client, tmp_path, schedule={
        "kind": "day", "n": 5, "times": ["18:00"]})
    ui = tmp_path / "jobs.ui.toml"
    assert "period   = 'month'" in ui.read_text()
    status, data = client.json("PUT", f"/api/jobs/{jid}/schedule",
                               WEEKLY_BODY)
    assert status == 200 and "schedule" in data
    assert "period   = 'day'" in ui.read_text()
    assert "weekdays" in ui.read_text()
    assert "schedule = { weekdays" not in (tmp_path / "jobs.toml").read_text()
    assert plat.tasks["CC-export"].triggers[0].kind == "weekly"
    status, _ = client.json("PUT", f"/api/jobs/{jid}/schedule", {
        "kind": "business_day", "n": 3, "times": ["08:00"]})
    assert status == 200
    assert "period   = 'month'" in ui.read_text()


def test_schedule_put_weekdays_on_jobs_toml_job(env):
    client, plat, _, tmp_path = env
    status, _ = client.json("PUT", "/api/jobs/alpha/schedule", WEEKLY_BODY)
    assert status == 200
    assert "weekdays" in (tmp_path / "jobs.toml").read_text()


def test_ui_job_writes_refused_while_ui_error(env):
    client, plat, _, tmp_path = env
    jid = _add(client, tmp_path)
    ui = tmp_path / "jobs.ui.toml"
    ui.write_text("[[job]]\nid = ", encoding="utf-8")
    broken = ui.read_text()
    calls = [
        ("POST", "/api/ui-jobs", _ui_body(tmp_path)),
        ("PUT", f"/api/ui-jobs/{jid}", _ui_body(tmp_path)),
        ("PUT", "/api/ui-jobs/alpha", _ui_body(tmp_path)),
        ("DELETE", f"/api/ui-jobs/{jid}", None),
        ("PUT", f"/api/jobs/{jid}/schedule", WEEKLY_BODY),
    ]
    for method, path, body in calls:
        status, data = client.json(method, path, body)
        assert status == 409, (method, path, data)
        assert "jobs.ui.toml" in data["error"]
    assert ui.read_text() == broken
    assert "CC-export" in plat.tasks  # the broken file hides, not deletes


def test_hand_edited_job_in_ui_file_409(env):
    client, _, _, tmp_path = env
    (tmp_path / "jobs.ui.toml").write_text(
        "[[job]]\nid = 'hand'\nname = 'Hand'\ncwd = '{projects}'\n"
        "period = 'day'\nschedule = 'manual'\n"
        "steps = [{ name = 'Go', cmd = 'echo hi' }]\n", encoding="utf-8")
    status, data = client.json("DELETE", "/api/ui-jobs/hand")
    assert status == 409 and "not a page job" in data["error"]
    _, _, raw = client.call("GET", "/api/jobs")
    hand = next(j for j in json.loads(raw)["jobs"] if j["job_id"] == "hand")
    assert hand["script"] == "" and hand["args"] == ""


def test_ui_job_write_oserror_is_readable_500(env, monkeypatch):
    client, _, _, tmp_path = env
    from control_center import ui_jobs

    def boom(*a, **k):
        raise PermissionError("backup folder is read-only")

    jid = _add(client, tmp_path)
    monkeypatch.setattr(ui_jobs, "_backup", boom)
    status, data = client.json("DELETE", f"/api/ui-jobs/{jid}")
    assert status == 500
    assert data["error"].startswith("could not write jobs.ui.toml: ")
    assert "read-only" in data["error"]


def test_delete_requires_csrf_header(env):
    client, plat, _, tmp_path = env
    jid = _add(client, tmp_path)
    status, _, _ = client.call("DELETE", f"/api/ui-jobs/{jid}", header=False)
    assert status == 403
    assert "CC-export" in plat.tasks


def test_delete_bad_host_rejected(env):
    client, _, _, tmp_path = env
    jid = _add(client, tmp_path)
    status, _, _ = client.call("DELETE", f"/api/ui-jobs/{jid}",
                               host="evil.example:80")
    assert status == 403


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


# ------------------------------------------------ script sequences, script options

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


def test_ui_job_with_several_scripts(env):
    client, plat, _, tmp_path = env
    a, b = _script(tmp_path, "a.py"), _script(tmp_path, "b.py")
    body = {"name": "Seq", "pause_seconds": 10,
            "scripts": [{"path": a, "args": "--full"}, {"path": b}],
            "schedule": {"kind": "manual"}}
    status, data = client.json("POST", "/api/ui-jobs", body)
    assert (status, data) == (200, {"id": "a"})
    _, listing = client.json("GET", "/api/jobs")
    job = next(j for j in listing["jobs"] if j["job_id"] == "a")
    assert job["scripts"] == [{"path": a, "args": "--full"},
                              {"path": b, "args": ""}]
    assert job["script"] == a and job["args"] == "--full"
    assert job["pause_seconds"] == 10
    alpha = next(j for j in listing["jobs"] if j["job_id"] == "alpha")
    assert alpha["scripts"] == [] and alpha["pause_seconds"] == 0

    body["scripts"].reverse()
    body["pause_seconds"] = 0
    assert client.json("PUT", "/api/ui-jobs/a", body)[0] == 200
    _, listing = client.json("GET", "/api/jobs")
    job = next(j for j in listing["jobs"] if j["job_id"] == "a")
    assert [s["path"] for s in job["scripts"]] == [b, a]
    assert job["pause_seconds"] == 0


def test_ui_job_scripts_invalid_400(env):
    client, _, _, tmp_path = env
    a = _script(tmp_path, "a.py")
    base = {"name": "Seq", "schedule": {"kind": "manual"}}
    for scripts in ([], "a.py", [a], [{"path": 5}], [{"path": a, "args": 1}]):
        status, data = client.json("POST", "/api/ui-jobs",
                                   dict(base, scripts=scripts))
        assert status == 400 and "error" in data, scripts
    for pause in ("10", 1.5, True, -1, 4000):
        status, data = client.json("POST", "/api/ui-jobs", dict(
            base, scripts=[{"path": a}, {"path": a}], pause_seconds=pause))
        assert status == 400 and "error" in data, pause
    assert not (tmp_path / "jobs.ui.toml").exists()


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


def test_saving_touches_only_the_task_of_the_saved_job(env):
    """A save answers after one call to Task Scheduler: the other tasks are
    left to the full sync of serve, remind and sync-schedules."""
    client, plat, _, tmp_path = env
    plat.tasks["CC-stale"] = TaskSpec("CC-stale", "e", "a", "w", ())
    jid = _add(client, tmp_path, schedule={
        "kind": "days", "days": "business", "times": ["07:30"]})
    assert set(plat.tasks) == {"CC-" + jid, "CC-stale"}
    assert plat.deleted == []

    status, _ = client.json("PUT", f"/api/jobs/{jid}/schedule",
                            {"kind": "manual"})
    assert status == 200
    assert plat.deleted == ["CC-" + jid]
    assert set(plat.tasks) == {"CC-stale"}

    status, _ = client.json("PUT", f"/api/jobs/{jid}/schedule", WEEKLY_BODY)
    assert status == 200 and set(plat.tasks) == {"CC-" + jid, "CC-stale"}
    status, _ = client.json("DELETE", f"/api/ui-jobs/{jid}")
    assert status == 200
    assert set(plat.tasks) == {"CC-stale"}
