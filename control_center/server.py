"""Local HTTP server: one page plus a small JSON API. Standard library only."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from control_center import script_args, ui_jobs
from control_center.config import (
    UI_JOBS_FILE, Config, ConfigError, Schedule, load_config, parse_schedule,
    save_schedule,
)
from control_center.periods import next_attempt
from control_center.platform import Platform
from control_center.scheduler import sync_job
from control_center.state import StateStore, machine_id
from control_center.status import (
    UPCOMING_DAYS, duration_stats, job_statuses, schedule_text,
)

HOST = "127.0.0.1"
DEFAULT_PORT = 8790
SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
CSRF_HEADER = "X-Control-Center"
STATIC_DIR = Path(__file__).resolve().parent / "static"
CSS_MARKER = "/*__DS_CSS__*/"
MAX_RUNS = 50
DEFAULT_TAIL = 500
MAX_TAIL = 5000
MAX_BODY = 64 * 1024
MAX_DRAIN = 1024 * 1024
TAIL_WINDOW = 256 * 1024
PREVIEW_RUNS = 5  # next attempts a schedule preview lists


class _Reply(Exception):
    """Raised inside a route to answer with a fixed status and payload."""

    def __init__(self, status: int, payload=None, text: str | None = None,
                 ctype: str = "text/plain; charset=utf-8"):
        super().__init__(status)
        self.status = status
        self.payload = payload
        self.text = text
        self.ctype = ctype


def _error(status: int, message: str) -> _Reply:
    return _Reply(status, {"error": message})


def _segments(path: str) -> list[str] | None:
    """URL-decoded path segments, or None if any segment is unsafe."""
    parts = path.split("/")[1:]
    if parts and parts[-1] == "":
        parts = parts[:-1]
    out = []
    for raw in parts:
        seg = unquote(raw)
        if seg in (".", "..") or not SEGMENT_RE.match(seg):
            return None
        out.append(seg)
    return out


def _tail(data: bytes, lines: int) -> str:
    text = data.decode("utf-8", errors="replace")
    return "".join(text.splitlines(keepends=True)[-lines:])


def _read_tail_bytes(path: Path) -> bytes:
    """At most the last TAIL_WINDOW bytes of a file, starting on a line."""
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        if size <= TAIL_WINDOW:
            f.seek(0)
            return f.read()
        f.seek(size - TAIL_WINDOW)
        data = f.read()
    cut = data.find(b"\n")
    return data[cut + 1:] if cut >= 0 else data


class _Handler(BaseHTTPRequestHandler):
    server: "ControlCenterServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # silence per-request logging
        pass

    # ------------------------------------------------------------ plumbing

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _drain_body(self) -> None:
        """Read the request body up front so an early error reply cannot
        leave it on a keep-alive socket."""
        self._body = b""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_DRAIN:
            self._body_len = length
            self.close_connection = True
            return
        self._body_len = length
        if length:
            self._body = self.rfile.read(length)

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _dispatch(self, method: str) -> None:
        try:
            self._drain_body()
            if not self._host_ok():
                raise _error(403, "bad Host header")
            if method in ("POST", "PUT", "DELETE") \
                    and self.headers.get(CSRF_HEADER) != "1":
                raise _error(403, f"missing {CSRF_HEADER} header")
            split = urlsplit(self.path)
            segs = _segments(split.path)
            if segs is None:
                raise _error(404, "not found")
            query = parse_qs(split.query)
            if method == "GET" and not segs:
                raise self._page()
            payload = self._route(method, segs, query)
            raise _Reply(200, payload)
        except _Reply as r:
            if r.text is not None:
                self._send(r.status, r.text.encode("utf-8"), r.ctype)
            else:
                self._send_json(r.status, r.payload)
        except Exception as e:  # never let a request kill the server
            try:
                self._send_json(500, {"error": f"internal error: {e}"})
            except OSError:
                pass

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _body_json(self) -> dict:
        if not 0 <= self._body_len <= MAX_BODY:
            raise _error(400, "invalid request body size")
        try:
            data = json.loads(self._body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise _error(400, "body must be JSON")
        if not isinstance(data, dict):
            raise _error(400, "body must be a JSON object")
        return data

    # --------------------------------------------------------------- pages

    def _page(self) -> _Reply:
        try:
            html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
            css = (STATIC_DIR / "design-system.css").read_text(
                encoding="utf-8")
        except OSError:
            return _Reply(500, text="page files missing - rebuild the "
                                    "installer")
        html = html.replace(CSS_MARKER, css)
        return _Reply(200, text=html, ctype="text/html; charset=utf-8")

    # ---------------------------------------------------------------- API

    def _config(self) -> Config:
        return load_config(self.server.app_dir / "jobs.toml")

    def _require_job(self, job_id: str) -> Config:
        try:
            cfg = self._config()
        except ConfigError as e:
            raise _error(409, f"configuration error: {e}")
        try:
            cfg.job(job_id)
        except ConfigError as e:
            if cfg.ui_error:  # the job may live in the broken jobs.ui.toml
                raise _error(409, str(e))
            raise _error(404, f"unknown job '{job_id}'")
        return cfg

    def _route(self, method: str, segs: list[str], query: dict):
        if method == "GET":
            if segs == ["api", "jobs"]:
                return self._jobs()
            if len(segs) == 4 and segs[:2] == ["api", "jobs"] \
                    and segs[3] == "runs":
                return self._job_runs(segs[2])
            if len(segs) == 4 and segs[:2] == ["api", "runs"]:
                return self._run_detail(segs[2], segs[3], query)
            if len(segs) == 5 and segs[:2] == ["api", "runs"] \
                    and segs[4] == "log":
                raise self._run_log(segs[2], segs[3])
        elif method == "POST":
            if len(segs) == 4 and segs[:2] == ["api", "jobs"] \
                    and segs[3] == "run":
                return self._start(segs[2])
            if len(segs) == 5 and segs[:2] == ["api", "runs"] \
                    and segs[4] == "cancel":
                return self._cancel(segs[2], segs[3])
            if segs == ["api", "pick-file"]:
                return self._pick_file(query.get("multiple") == ["1"])
            if segs == ["api", "script-options"]:
                return self._script_options()
            if segs == ["api", "ui-jobs"]:
                return self._ui_job_write(None)
            if segs == ["api", "schedule", "preview"]:
                return self._schedule_preview()
        elif method == "PUT":
            if len(segs) == 3 and segs[:2] == ["api", "ui-jobs"]:
                return self._ui_job_write(segs[2])
            if len(segs) == 4 and segs[:2] == ["api", "jobs"] \
                    and segs[3] == "schedule":
                return self._put_schedule(segs[2])
        elif method == "DELETE":
            if len(segs) == 3 and segs[:2] == ["api", "ui-jobs"]:
                return self._ui_job_delete(segs[2])
        raise _error(404, "not found")

    def _jobs(self) -> dict:
        srv = self.server
        now = srv.now()
        # last day the listing plans attempts for (JobStatus.upcoming)
        horizon = (now.date() + timedelta(days=UPCOMING_DAYS)).isoformat()
        try:
            cfg = self._config()
        except ConfigError as e:
            return {"jobs": [], "now": now.isoformat(timespec="seconds"),
                    "config_error": str(e), "ui_error": None, "holidays": [],
                    "horizon": horizon}
        jobs = job_statuses(cfg, srv.store, srv.platform, now)
        return {"jobs": [j.to_dict() for j in jobs],
                "now": now.isoformat(timespec="seconds"),
                "config_error": None, "ui_error": cfg.ui_error,
                "holidays": sorted(d.isoformat()
                                   for d in cfg.settings.holidays),
                "horizon": horizon}

    def _schedule_preview(self) -> dict:
        """What a schedule would do, without saving it: its text and the
        next attempts from now."""
        sched = _schedule_from_body(self._body_json())
        try:
            holidays = self._config().settings.holidays
        except ConfigError:
            holidays = frozenset()
        upcoming = []
        after = self.server.now()
        for _ in range(PREVIEW_RUNS):
            after = next_attempt(sched, after, holidays)
            if after is None:
                break
            upcoming.append(after.isoformat(timespec="seconds"))
        return {"schedule": schedule_text(sched), "next": upcoming}

    def _job_runs(self, job_id: str) -> dict:
        self._require_job(job_id)
        store = self.server.store
        runs = store.runs(job_id, self.server.now())[:MAX_RUNS]
        return {"runs": [r.to_dict() for r in runs],
                "durations": duration_stats(store.history(job_id))}

    def _run_detail(self, job_id: str, run_id: str, query: dict) -> dict:
        store = self.server.store
        try:
            lines = int(query.get("lines", [DEFAULT_TAIL])[0])
        except ValueError:
            raise _error(400, "lines must be an integer")
        lines = max(1, min(lines, MAX_TAIL))
        try:
            rec = store.get(job_id, run_id, self.server.now())
        except FileNotFoundError:
            raise _error(404, "unknown run")
        try:
            data = _read_tail_bytes(store.log_path(job_id, run_id))
        except OSError:
            data = b""
        return {"run": rec.to_dict(), "log_tail": _tail(data, lines)}

    def _run_log(self, job_id: str, run_id: str) -> _Reply:
        store = self.server.store
        try:
            store.get(job_id, run_id, self.server.now())
        except FileNotFoundError:
            return _error(404, "unknown run")
        try:
            data = store.log_path(job_id, run_id).read_bytes()
        except OSError:
            data = b""
        return _Reply(200, text=data.decode("utf-8", errors="replace"))

    def _start(self, job_id: str) -> dict:
        srv = self.server
        job = self._require_job(job_id).job(job_id)
        # Probe the locks the runner will take, so a busy job or group gets
        # a visible 409 instead of a runner that quietly does nothing.
        probes = [(job_id, f"job '{job_id}' is already running")]
        if job.group:
            probes.append((f"group-{job.group}",
                           f"another {job.group} job is running"))
        for name, message in probes:
            lock = srv.store.acquire(name, os.getpid(), srv.now())
            if lock is None:
                raise _error(409, message)
            lock.release()  # the runner takes the real lock
        srv.platform.spawn_detached(
            [sys.executable, "-m", "control_center", "run", job_id,
             "--trigger", "manual"], srv.app_dir)
        raise _Reply(202, {"started": True})

    def _cancel(self, job_id: str, run_id: str) -> dict:
        srv = self.server
        try:
            srv.store.get(job_id, run_id, srv.now())
        except FileNotFoundError:
            raise _error(404, "unknown run")
        srv.store.request_cancel(job_id, run_id)
        raise _Reply(202, {"cancel_requested": True})

    def _put_schedule(self, job_id: str) -> dict:
        cfg = self._require_job(job_id)
        sched = _schedule_from_body(self._body_json())
        page = cfg.job(job_id).source == UI_JOBS_FILE
        if page:
            def write(cfg: Config) -> None:
                ui_jobs.update_schedule(cfg, job_id, sched, self._backup_dir())
        else:
            def write(cfg: Config) -> None:
                save_schedule(cfg.path, job_id, sched)
        out = self._write_and_sync(write, "jobs.ui.toml" if page
                                   else "jobs.toml", job_id)
        out["schedule"] = schedule_text(sched)
        return out

    def _backup_dir(self) -> Path:
        return self.server.app_dir / "state" / "backup"

    def _write_and_sync(self, write, what: str,
                        job_id: str | None = None) -> dict:
        """Run write(cfg) under the schedule lock, then bring the task of
        the job it changed in line: job_id, or the id write() returns for
        a new job. Only that task is touched, so the answer does not wait
        for the others; serve, remind and sync-schedules sync them all.
        Returns {"sync_error"?}; maps failures to HTTP errors."""
        srv = self.server
        with srv.schedule_lock:  # one rewrite of the job files at a time
            try:
                cfg = self._config()
            except ConfigError as e:
                raise _error(409, f"configuration error: {e}")
            try:
                result = write(cfg)
            except ui_jobs.UiFileConflict as e:
                raise _error(409, str(e))
            except ConfigError as e:
                raise _error(400, str(e))
            except KeyError:
                raise _error(404, "unknown job")
            except OSError as e:
                raise _error(500, f"could not write {what}: {e}")
            try:
                cfg = self._config()
            except ConfigError as e:
                raise _error(409, f"saved, but {what} is now invalid: {e}")
            out = {} if result is None else {"id": result}
            try:
                sync_job(cfg, srv.platform, Path(sys.executable),
                         srv.app_dir, result if job_id is None else job_id)
            except RuntimeError as e:
                out["sync_error"] = str(e)  # saved, but Task Scheduler failed
            return out

    def _pick_file(self, multiple: bool = False) -> dict:
        """Show the file dialog. With `multiple` several scripts may be
        chosen; they come back sorted by name ("paths"), as numbered
        scripts are usually meant to run in that order."""
        srv = self.server
        if not srv.pick_lock.acquire(blocking=False):
            raise _error(409, "a file dialog is already open")
        try:
            try:
                start = self._config().settings.projects
            except ConfigError:
                start = ""
            if multiple:
                paths = sorted(
                    srv.platform.pick_files(start),
                    key=lambda p: (re.split(r"[\\/]", p)[-1].lower(), p))
            else:
                path = srv.platform.pick_file(start)
                paths = [path] if path else []
        finally:
            srv.pick_lock.release()
        if not paths:
            return {"cancelled": True}
        return {"path": paths[0], "paths": paths}

    def _script_options(self) -> dict:
        """The argparse options of a script, read from its text (it is not
        run). An unreadable script has none; the page then offers free
        text only."""
        path = self._body_json().get("path")
        if not isinstance(path, str) or not path:
            raise _error(400, "path must be text")
        if not Path(path).is_absolute() or not path.lower().endswith(".py"):
            raise _error(400, "path must be an absolute .py path")
        try:
            return script_args.script_options(Path(path))
        except OSError as e:
            return {"options": [], "subcommands": False,
                    "error": f"could not read the script: {e}"}

    def _ui_target(self, job_id: str) -> None:
        """409 unless job_id can be changed through jobs.ui.toml; 404 when
        no such job exists."""
        try:
            cfg = self._config()
        except ConfigError as e:
            raise _error(409, f"configuration error: {e}")
        if cfg.ui_error:
            raise _error(409, f"fix jobs.ui.toml first: {cfg.ui_error}")
        try:
            job = cfg.job(job_id)
        except ConfigError:
            raise _error(404, f"unknown job '{job_id}'")
        if job.source != UI_JOBS_FILE:
            raise _error(409, f"job '{job_id}' is defined in jobs.toml")

    def _ui_job_write(self, job_id: str | None) -> dict:
        """POST (job_id None) adds a page job, PUT replaces one."""
        body = self._body_json()
        if job_id is not None:
            self._ui_target(job_id)
        name = body.get("name")
        if not isinstance(name, str):
            raise _error(400, "name must be text")
        # One script as {path, args}, or several as {scripts: [{path, args}]}.
        raw = body.get("scripts")
        if raw is None:
            raw = [{"path": body.get("path"), "args": body.get("args", "")}]
        if not isinstance(raw, list) or not raw:
            raise _error(400, "scripts must be a non-empty list")
        scripts = []
        for item in raw:
            if not isinstance(item, dict) \
                    or not isinstance(item.get("path"), str):
                raise _error(400, "path must be text")
            if not isinstance(item.get("args", ""), str):
                raise _error(400, "args must be text")
            scripts.append(ui_jobs.Script(item["path"], item.get("args", "")))
        pause = body.get("pause_seconds", 0)
        if isinstance(pause, bool) or not isinstance(pause, int):
            raise _error(400, "pause_seconds must be a whole number")
        first, more = scripts[0], tuple(scripts[1:])
        sched_body = body.get("schedule")
        if not isinstance(sched_body, dict):
            raise _error(400, "schedule must be an object")
        sched = _schedule_from_body(sched_body)

        def write(cfg: Config):
            if cfg.ui_error:
                raise ui_jobs.UiFileConflict(
                    f"fix jobs.ui.toml first: {cfg.ui_error}")
            if job_id is None:
                return ui_jobs.add_job(cfg, first.path, name, first.args,
                                       sched, self._backup_dir(), more=more,
                                       pause_seconds=pause)
            ui_jobs.update_job(cfg, job_id, first.path, name, first.args,
                               sched, self._backup_dir(), more=more,
                               pause_seconds=pause)
            return job_id

        return self._write_and_sync(write, "jobs.ui.toml")

    def _ui_job_delete(self, job_id: str) -> dict:
        self._ui_target(job_id)

        def write(cfg: Config):
            ui_jobs.delete_job(cfg, job_id, self._backup_dir())

        out = self._write_and_sync(write, "jobs.ui.toml", job_id)
        out["deleted"] = job_id
        return out


def _schedule_from_body(body: dict) -> Schedule:
    """The Schedule a schedule request body describes; 400 when invalid."""
    kind = body.get("kind")
    if kind == "manual":
        return Schedule("manual")
    if kind == "days":
        table = {"days": body.get("days")}
    elif kind == "weekdays":
        table = {"weekdays": body.get("weekdays")}
    elif kind in ("business_day", "day"):
        table = {kind: body.get("n")}
    else:
        raise _error(400, "kind must be manual, days, weekdays, "
                          "business_day or day")
    table["times"] = body.get("times")
    try:
        return parse_schedule(table, "schedule")
    except ConfigError as e:
        raise _error(400, str(e))


class ControlCenterServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # a second serve on the port must fail

    def __init__(self, address, handler, app_dir: Path, platform: Platform,
                 store: StateStore, now, test_install: bool = False,
                 conversion=None):
        super().__init__(address, handler)
        self.test_install = test_install
        self.conversion = conversion
        self.app_dir = app_dir
        self.platform = platform
        self.store = store
        self.now = now
        self.schedule_lock = threading.Lock()
        self.pick_lock = threading.Lock()  # one file dialog at a time


def make_server(app_dir: Path, platform: Platform, port: int | None = None,
                now=datetime.now, *, test_install: bool = False,
                conversion=None) -> ThreadingHTTPServer:
    app_dir = Path(app_dir)
    store = StateStore(root=app_dir / "state",
                       machine=machine_id(platform.computer_name()),
                       pid_alive=platform.pid_alive)
    return ControlCenterServer(
        (HOST, DEFAULT_PORT if port is None else port), _Handler,
        app_dir, platform, store, now, test_install, conversion)
