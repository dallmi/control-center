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
from typing import Callable
from urllib.parse import parse_qs, unquote, urlsplit

from control_center import config_doc, script_args
from control_center.config import (
    BRACE_RE, HOW_RE, Config, ConfigError, Schedule, _decode, _schedule_table,
    expand,
    is_page_owned, load_config, load_output_rule, parse_schedule,
    placeholder_context,
)
from control_center.config_doc import Doc, VersionConflict
from control_center.checks import _resolve
from control_center.delivery import (
    _below, _contains, _parts, failed_rules, item_rules, later_step_reads,
    propose_setting_folder, setting_value, watched_folders,
)
from control_center.outputs import date_width, generalize, match, target_folder
from control_center.periods import next_attempt
from control_center.platform import PICK_FILTERS, Platform
from control_center.scheduler import sync_job, sync_remind
from control_center.script_scan import ScanResult, scan_job
from control_center.state import StateStore, machine_id
from control_center.status import (
    UPCOMING_DAYS, duration_stats, job_statuses, schedule_text,
)

HOST = "127.0.0.1"
DEFAULT_PORT = 8790
SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
GUIDE_IMG_RE = re.compile(r"shot-[0-9]{2}-[a-z0-9-]+\.png")
CSRF_HEADER = "X-Control-Center"
STATIC_DIR = Path(__file__).resolve().parent / "static"
CSS_MARKER = "/*__DS_CSS__*/"
MAX_RUNS = 50
DEFAULT_TAIL = 500
MAX_TAIL = 5000
MAX_BODY = 64 * 1024
MAX_DRAIN = 1024 * 1024
TAIL_WINDOW = 256 * 1024
FULL_WINDOW = 8 * 1024 * 1024  # "all lines": at most this much, from the end
PREVIEW_RUNS = 5  # next attempts a schedule preview lists
NOT_CONVERTED = ("jobs.toml has not been converted yet - restart serve to "
                 "convert it")
STALE_VERSION = ("jobs.toml changed on disk since the page read it - reload "
                 "and apply your change again.")
BRACES = "This path contains { or } and cannot be used for an output."


class _Reply(Exception):
    """Raised inside a route to answer with a fixed status and payload."""

    def __init__(self, status: int, payload=None, text: str | None = None,
                 ctype: str = "text/plain; charset=utf-8",
                 data: bytes | None = None):
        super().__init__(status)
        self.status = status
        self.payload = payload
        self.text = text
        self.ctype = ctype
        self.data = data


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


def _read_tail_bytes(path: Path, window: int | None = None) -> bytes:
    """At most the last `window` bytes of a file (TAIL_WINDOW by default),
    starting on a line."""
    window = TAIL_WINDOW if window is None else window
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        if size <= window:
            f.seek(0)
            return f.read()
        f.seek(size - window)
        data = f.read()
    cut = data.find(b"\n")
    return data[cut + 1:] if cut >= 0 else data


def _count_lines(path: Path) -> tuple[int, int]:
    """(lines, bytes) of a file; a last line without a newline counts."""
    lines = size = 0
    last = b"\n"
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            lines += chunk.count(b"\n")
            size += len(chunk)
            last = chunk[-1:]
    return lines + (last != b"\n"), size


class _Handler(BaseHTTPRequestHandler):
    server: "ControlCenterServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # silence per-request logging
        pass

    # ------------------------------------------------------------ plumbing

    def _send(self, status: int, body: bytes, ctype: str,
              cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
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
            if r.data is not None:
                self._send(r.status, r.data, r.ctype, cache="no-cache")
            elif r.text is not None:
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

    def _page(self, name: str = "index.html") -> _Reply:
        try:
            html = (STATIC_DIR / name).read_text(encoding="utf-8")
            css = (STATIC_DIR / "design-system.css").read_text(
                encoding="utf-8")
        except OSError:
            return _Reply(500, text="page files missing - rebuild the "
                                    "installer")
        html = html.replace(CSS_MARKER, css)
        return _Reply(200, text=html, ctype="text/html; charset=utf-8")

    def _guide_image(self, name: str) -> _Reply:
        if not GUIDE_IMG_RE.fullmatch(name):
            raise _error(404, "not found")
        try:
            data = (STATIC_DIR / "guide" / "img" / name).read_bytes()
        except OSError:
            raise _error(404, "not found")
        return _Reply(200, data=data, ctype="image/png")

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
            if segs == ["guide"]:
                raise self._page("guide.html")
            if len(segs) == 3 and segs[:2] == ["guide", "img"]:
                raise self._guide_image(segs[2])
            if segs == ["api", "jobs"]:
                return self._jobs()
            if segs == ["api", "config"]:
                return self._get_config()
            if len(segs) == 4 and segs[:2] == ["api", "jobs"] \
                    and segs[3] == "runs":
                return self._job_runs(segs[2])
            if len(segs) == 4 and segs[:2] == ["api", "jobs"] \
                    and segs[3] == "outputs":
                return self._outputs(segs[2])
            if len(segs) == 4 and segs[:2] == ["api", "runs"]:
                return self._run_detail(segs[2], segs[3], query)
            if len(segs) == 5 and segs[:2] == ["api", "runs"] \
                    and segs[4] == "log":
                raise self._run_log(segs[2], segs[3])
        elif method == "POST":
            if len(segs) == 4 and segs[:2] == ["api", "jobs"] \
                    and segs[3] == "run":
                return self._start(segs[2])
            if len(segs) == 5 and segs[:2] == ["api", "jobs"] \
                    and segs[3:] == ["outputs", "preview"]:
                return self._outputs_preview(segs[2])
            if len(segs) == 5 and segs[:2] == ["api", "runs"] \
                    and segs[4] == "cancel":
                return self._cancel(segs[2], segs[3])
            if len(segs) == 5 and segs[:2] == ["api", "runs"] \
                    and segs[4] == "deliver":
                return self._deliver_again(segs[2], segs[3])
            if segs == ["api", "pick-file"]:
                return self._pick_file(query.get("multiple") == ["1"],
                                       query.get("kind", ["py"])[0])
            if segs == ["api", "pick-folder"]:
                return self._pick_folder()
            if segs == ["api", "script-options"]:
                return self._script_options()
            if segs == ["api", "schedule", "preview"]:
                return self._schedule_preview()
            if segs == ["api", "config", "jobs"]:
                return self._add_job()
        elif method == "PUT":
            if len(segs) == 4 and segs[:3] == ["api", "config", "jobs"]:
                return self._replace_job(segs[3])
            if segs == ["api", "config", "settings"]:
                return self._put_settings()
            if len(segs) == 4 and segs[:2] == ["api", "jobs"] \
                    and segs[3] == "schedule":
                return self._put_schedule(segs[2])
        elif method == "DELETE":
            if len(segs) == 4 and segs[:3] == ["api", "config", "jobs"]:
                return self._delete_job(segs[3])
        raise _error(404, "not found")

    def _jobs(self) -> dict:
        srv = self.server
        now = srv.now()
        # last day the listing plans attempts for (JobStatus.upcoming)
        horizon = (now.date() + timedelta(days=UPCOMING_DAYS)).isoformat()
        conv = srv.conversion
        mode = {"test_install": bool(srv.test_install),
                "conversion": None if conv is None else {
                    "state": conv.state, "message": conv.message,
                    "backups": list(conv.backups)}}
        if conv is not None and getattr(conv, "logged", ""):
            mode["conversion"]["logged"] = conv.logged  # read from the log
        try:
            cfg = self._config()
        except ConfigError as e:
            return {"jobs": [], "now": now.isoformat(timespec="seconds"),
                    "config_error": str(e), "ui_error": None, "holidays": [],
                    "horizon": horizon, **mode}
        jobs = job_statuses(cfg, srv.store, srv.platform, now)
        return {"jobs": [j.to_dict() for j in jobs],
                "now": now.isoformat(timespec="seconds"),
                "config_error": None, "ui_error": cfg.ui_error,
                "holidays": sorted(d.isoformat()
                                   for d in cfg.settings.holidays),
                "horizon": horizon, **mode}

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

    def _scan(self, job) -> ScanResult:
        """What the job's scripts offer; an unreadable scan offers nothing."""
        try:
            return scan_job(job)
        except Exception:
            return ScanResult((), ())

    def _latest_written(self, job_id: str):
        """(run, written) of the newest run that kept a written list."""
        store = self.server.store
        for rec in store.runs(job_id, self.server.now()):
            written = store.read_written(job_id, rec.run_id)
            if written is not None:
                return rec, written
        return None, None

    def _outputs(self, job_id: str) -> dict:
        """What the job's scripts offer and what its latest run wrote, for
        the delivery dialog."""
        job = self._require_job(job_id).job(job_id)
        scan = self._scan(job)
        rec, written = self._latest_written(job_id)
        items: dict[int, dict] = {}
        for r, d in item_rules(job, rec.deliveries if rec else []):
            items.setdefault(r, d)
        rules = []
        for i, rule in enumerate(job.outputs):
            d = items.get(i)
            rules.append({"index": i,
                          "status": d.get("status") if d else None,
                          "target": d.get("target") if d else None,
                          "reason": d.get("reason") if d else None,
                          # expanded, for the page to match written paths
                          "source": rule.source,
                          "setting_folder": (str(rule.setting_folder)
                                             if rule.setting_folder else None)})
        settings = sorted(scan.settings, key=lambda s: not s.folder_like)
        return {
            "run_id": rec.run_id if rec else None,
            "written": written.entries if written else [],
            "incomplete": written.incomplete if written else None,
            "watched": [{"folder": str(f), "origin": o}
                        for f, o in watched_folders(job, scan)],
            "settings": [{"how": s.how, "name": s.name, "default": s.default,
                          "file": s.file, "line": s.line,
                          "folder_like": s.folder_like} for s in settings],
            "paths": [{"folder": p.folder, "file": p.file, "line": p.line}
                      for p in scan.paths],
            "rules": rules,
        }

    def _outputs_preview(self, job_id: str) -> dict:
        """What a rule, as the page would save it, would do: its target,
        what a setting would move, and what it would disturb."""
        cfg = self._require_job(job_id)
        job = cfg.job(job_id)
        body = self._body_json()
        raw, index = body.get("rule"), body.get("index")
        if not isinstance(raw, dict):
            raise _error(400, "rule must be an object")
        if index is not None and (isinstance(index, bool)
                                  or not isinstance(index, int)):
            raise _error(400, "index must be a number or null")
        ctx = placeholder_context(cfg.settings)
        if isinstance(raw.get("source"), str):  # as the page would save it
            known = BRACE_RE.sub(
                lambda m: "" if m.group(1) in ctx else m.group(0),
                raw["source"])
            if "{" in known or "}" in known:
                raise _error(400, BRACES)
            raw = dict(raw, source=generalize(raw["source"]))
        to = raw.get("deliver_to")
        no_target = to is None or (isinstance(to, str) and not to.strip())
        if no_target:  # not chosen yet: the rest can still be shown
            raw = dict(raw, deliver_to=self.server.app_dir.resolve().anchor)
        try:
            rule = load_output_rule(raw, frozenset(s.name for s in job.steps),
                                    ctx, os.environ)
        except ConfigError as e:
            raise _error(400, str(e))
        scan = self._scan(job)
        _, written = self._latest_written(job_id)
        entries = written.entries if written else []
        setting = next((s for s in scan.settings if s.how == rule.how), None)

        folder = step = None
        if rule.how != "copy":
            folder = rule.setting_folder
            if folder is None and setting is not None:
                value = setting_value(job, setting)
                folder = Path(value) if value else None
            if folder is None and entries:
                inside = [f for f, _ in watched_folders(job, scan)
                          if _contains(f, rule.source)]
                if inside:
                    found_in = max(inside, key=lambda f: len(_parts(f)))
                    if any(_below(e["path"], found_in) for e in entries):
                        folder = propose_setting_folder(
                            written, rule.source, rule.kind, found_in)
            m = HOW_RE.fullmatch(rule.how)
            if rule.how.startswith("option:"):
                step = next((i for i, s in enumerate(job.steps)
                             if s.name == m.group(1)), None)
            elif setting is not None:
                step = setting.step
        reads = (folder is not None and step is not None
                 and later_step_reads(job, scan, step, folder))
        moves = ([e["path"] for e in entries if _contains(folder, e["path"])
                  and _parts(e["path"]) != _parts(folder)]
                 if folder is not None else [])
        replaces = ([i for i, c in enumerate(job.post)
                     if _contains(folder, _resolve(c.target, job.cwd))]
                    if folder is not None else [])
        conflict = None
        if rule.how != "copy":
            other = next((i for i, o in enumerate(job.outputs)
                          if i != index and o.how == rule.how), None)
            if other is not None:
                conflict = f"{rule.how} is already used by output {other + 1}"
        target = None
        if rule.versions == "history" and rule.date == "source":
            whens = [mt.when for e in entries
                     if (mt := match(rule, e["path"])) and mt.when]
            if whens:
                target = target_folder(rule, self.server.now(), max(whens))
        else:
            target = target_folder(rule, self.server.now(), None)
        if no_target:
            target = None
        # the setting a later step's reading kept from being suggested
        suggested, skipped = "copy", rule.how if reads else None
        if not reads:
            for s in scan.settings:
                value = setting_value(job, s)
                if not (value and _contains(value, rule.source)):
                    continue
                if later_step_reads(job, scan, s.step, Path(value)):
                    skipped = s.how
                else:
                    suggested = s.how
                break

        def stored(path) -> str:  # as jobs.toml holds it: {projects}\...
            return config_doc.written_path(str(path), None, cfg.settings,
                                           os.environ)

        source = generalize(rule.source)
        return {"target": str(target) if target is not None else None,
                "generalized": stored(source), "source_path": source,
                "date_note": (f"matches each {w}'s folder"
                              if (w := date_width(body["rule"]["source"]))
                              else None),
                "setting_folder": (stored(folder) if folder is not None
                                   else None),
                "setting_folder_path": (str(folder) if folder is not None
                                        else None),
                "moves": moves, "later_step_reads": reads,
                "replaces_post": replaces, "conflict": conflict,
                "suggested_how": suggested, "skipped_setting": skipped}

    def _run_detail(self, job_id: str, run_id: str, query: dict) -> dict:
        store = self.server.store
        raw = query.get("lines", [str(DEFAULT_TAIL)])[0]
        whole = raw == "all"
        if not whole:
            try:
                lines = max(1, min(int(raw), MAX_TAIL))
            except ValueError:
                raise _error(400, "lines must be an integer or 'all'")
        try:
            rec = store.get(job_id, run_id, self.server.now())
        except FileNotFoundError:
            raise _error(404, "unknown run")
        path = store.log_path(job_id, run_id)
        try:
            total, size = _count_lines(path)
            data = _read_tail_bytes(path, FULL_WINDOW if whole else None)
        except OSError:
            total, size, data = 0, 0, b""
        text = (data.decode("utf-8", errors="replace") if whole
                else _tail(data, lines))
        return {"run": rec.to_dict(), "log_tail": text, "log_lines": total,
                "log_cut": whole and len(data) < size}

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
        self._probe_locks(job)
        srv.platform.spawn_detached(
            [sys.executable, "-m", "control_center", "run", job_id,
             "--trigger", "manual"], srv.app_dir)
        raise _Reply(202, {"started": True})

    def _probe_locks(self, job) -> None:
        """Probe the locks the runner will take, so a busy job or group gets
        a visible 409 instead of a runner that quietly does nothing."""
        srv = self.server
        probes = [(job.id, f"job '{job.id}' is already running")]
        if job.group:
            probes.append((f"group-{job.group}",
                           f"another {job.group} job is running"))
        for name, message in probes:
            lock = srv.store.acquire(name, os.getpid(), srv.now())
            if lock is None:
                raise _error(409, message)
            lock.release()  # the runner takes the real lock

    def _deliver_again(self, job_id: str, run_id: str) -> dict:
        srv = self.server
        job = self._require_job(job_id).job(job_id)
        try:
            rec = srv.store.get(job_id, run_id, srv.now())
        except FileNotFoundError:
            raise _error(404, "unknown run")
        if not failed_rules(job, rec.deliveries) \
                or srv.store.read_written(job_id, run_id) is None:
            raise _error(400, "nothing to deliver again")
        self._probe_locks(job)
        srv.platform.spawn_detached(
            [sys.executable, "-m", "control_center", "deliver", job_id,
             run_id], srv.app_dir)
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
        """The board's schedule dialog: a new schedule and period for one
        job, written through the doc like every other page write."""
        body = self._body_json()
        version = _version_of(body)
        period = body.get("period")
        if not isinstance(period, str):
            raise _error(400, "period must be text (day or month)")
        sched = _schedule_from_body(body)
        value = "manual" if sched.kind == "manual" else _schedule_table(sched)
        out = self._doc_write(
            lambda doc: config_doc.set_schedule(doc, job_id, value, period),
            version, job_id)
        out["schedule"] = schedule_text(sched)
        return out

    def _backup_dir(self) -> Path:
        return self.server.app_dir / "state" / "backup"

    # ---------------------------------------------------------- config API

    def _jobs_path(self) -> Path:
        return self.server.app_dir / "jobs.toml"

    def _not_writable(self) -> str:
        """Why the page may not write jobs.toml; "" when it may (the file
        carries the page header, i.e. it was converted). A file that cannot
        be read or decoded is named as such, not as unconverted."""
        path = self._jobs_path()
        try:
            text = _decode(path, path.read_bytes())
        except OSError as e:
            return f"configuration error: {path.name}: cannot read: {e}"
        except ConfigError as e:
            return f"configuration error: {e}"
        if is_page_owned(text):
            return ""
        conv = self.server.conversion
        if conv is not None and conv.message:
            return conv.message
        return NOT_CONVERTED

    def _get_config(self) -> dict:
        """The whole file as written ({projects} unexpanded) plus the
        version a write must name."""
        try:
            doc, version = config_doc.read_doc(self._jobs_path())
        except ConfigError as e:
            raise _error(409, f"configuration error: {e}")
        reason = self._not_writable()
        return {"doc": doc, "version": version, "writable": not reason,
                "reason": reason}

    def _add_job(self) -> dict:
        body = self._body_json()
        version, job = _version_of(body), _table_of(body, "job")
        return self._doc_write(lambda doc: config_doc.add_job(doc, job),
                               version, None)

    def _replace_job(self, job_id: str) -> dict:
        body = self._body_json()
        version, job = _version_of(body), _table_of(body, "job")
        return self._doc_write(
            lambda doc: config_doc.replace_job(doc, job_id, job),
            version, job_id)

    def _delete_job(self, job_id: str) -> dict:
        version = _version_of(self._body_json())
        return self._doc_write(
            lambda doc: config_doc.delete_job(doc, job_id), version, job_id)

    def _put_settings(self) -> dict:
        body = self._body_json()
        version, settings = _version_of(body), _table_of(body, "settings")
        return self._doc_write(
            lambda doc: config_doc.replace_settings(doc, settings),
            version, None)

    def _doc_write(self, edit: Callable[[Doc], Doc], version: str,
                   job_id: str | None) -> dict:
        """Apply `edit` to jobs.toml when the page read `version` of it.

        Everything from the read to the sync runs under the schedule lock,
        so two page writes cannot interleave between the version check and
        the replace. Afterwards the task of the changed job (job_id, or the
        job the edit added) is synced, and CC-remind when remind_at changed;
        in a test install no Task Scheduler call is made at all.
        Returns {"version", "id"?, "sync_error"?}; maps failures to HTTP
        errors."""
        srv = self.server
        path = self._jobs_path()
        with srv.schedule_lock:
            reason = self._not_writable()
            if reason:
                raise _error(409, reason)
            try:
                doc, current = config_doc.read_doc(path)
            except ConfigError as e:
                raise _error(409, f"configuration error: {e}")
            if current != version:
                raise _error(409, STALE_VERSION)
            try:
                new = edit(doc)
            except KeyError:
                raise _error(404, f"unknown job '{job_id}'")
            except ConfigError as e:
                raise _error(400, str(e))
            try:
                new_version = config_doc.save(path, new, version,
                                              self._backup_dir())
            except VersionConflict:
                raise _error(409, STALE_VERSION)
            except ConfigError as e:
                raise _error(400, str(e))
            except OSError as e:
                raise _error(500, f"could not write jobs.toml: {e}")
            out: dict = {"version": new_version}
            if job_id is None:
                old_ids = {j.get("id") for j in doc["jobs"]}
                added = [j.get("id") for j in new["jobs"]
                         if j.get("id") not in old_ids]
                if added:
                    job_id = out["id"] = added[0]
            try:
                cfg = self._config()
            except ConfigError as e:
                raise _error(409, f"saved, but jobs.toml is now invalid: {e}")
            if srv.test_install:  # the live install owns the CC- tasks
                return out
            # The file is written: any scheduler failure is reported, never
            # turned into an error answer.
            python, errors = Path(sys.executable), []
            if job_id:
                try:
                    sync_job(cfg, srv.platform, python, srv.app_dir, job_id)
                except Exception as e:
                    errors.append(str(e))
            if doc["settings"].get("remind_at") \
                    != new["settings"].get("remind_at"):
                try:
                    sync_remind(cfg, srv.platform, python, srv.app_dir)
                except Exception as e:
                    errors.append(str(e))
            if errors:
                out["sync_error"] = "; ".join(errors)
            return out

    def _optional_body(self) -> dict:
        """The JSON body, or {} when the request has none."""
        return self._body_json() if self._body_len else {}

    def _written_for(self, paths: list[str], raw_cwd, settings) -> list[str]:
        try:
            return [config_doc.written_path(p, raw_cwd, settings,
                                            os.environ) for p in paths]
        except ConfigError as e:
            raise _error(400, str(e))

    def _picker_context(self):
        """(Settings or None, the dialog's start folder)."""
        try:
            settings = self._config().settings
        except ConfigError:
            return None, ""
        return settings, settings.projects

    def _pick_file(self, multiple: bool = False, kind: str = "py") -> dict:
        """Show the file dialog (kind: py, ps1 or any). With `multiple`
        several files may be chosen; they come back sorted by name
        ("paths"), as numbered scripts are usually meant to run in that
        order. "written" holds each path as the config should hold it
        (relative to the body's `cwd` when inside it)."""
        if kind not in PICK_FILTERS:
            raise _error(400, "kind must be py, ps1 or any")
        body = self._optional_body()
        raw_cwd = body.get("cwd")
        if raw_cwd is not None and not isinstance(raw_cwd, str):
            raise _error(400, "cwd must be text")
        settings, start = self._picker_context()
        if settings:  # a bad cwd answers 400 before any dialog opens
            self._written_for(["x"], raw_cwd, settings)
        srv = self.server
        if not srv.pick_lock.acquire(blocking=False):
            raise _error(409, "a file dialog is already open")
        try:
            if multiple:
                paths = sorted(
                    srv.platform.pick_files(start, kind),
                    key=lambda p: (re.split(r"[\\/]", p)[-1].lower(), p))
            else:
                path = srv.platform.pick_file(start, kind)
                paths = [path] if path else []
        finally:
            srv.pick_lock.release()
        if not paths:
            return {"cancelled": True}
        written = (self._written_for(paths, raw_cwd, settings)
                   if settings else list(paths))
        return {"path": paths[0], "paths": paths, "written": written}

    def _pick_folder(self) -> dict:
        """Show the folder dialog. "written" applies the {projects} and
        absolute rules."""
        srv = self.server
        if not srv.pick_lock.acquire(blocking=False):
            raise _error(409, "a file dialog is already open")
        try:
            settings, start = self._picker_context()
            path = srv.platform.pick_folder(start)
        finally:
            srv.pick_lock.release()
        if not path:
            return {"cancelled": True}
        written = (self._written_for([path], None, settings)[0]
                   if settings else path)
        return {"path": path, "written": written}

    def _script_options(self) -> dict:
        """The argparse options of a script, read from its text (it is not
        run). Placeholders in the path are expanded ({projects}\\...); a
        relative path is resolved against the expanded `cwd`. An unreadable
        script has none; the page then offers free text only."""
        body = self._body_json()
        path, raw_cwd = body.get("path"), body.get("cwd")
        if not isinstance(path, str) or not path:
            raise _error(400, "path must be text")
        if not path.lower().endswith(".py"):
            raise _error(400, "path must be a .py path")
        if "{" in path or "%" in path:
            try:
                ctx = placeholder_context(self._config().settings)
                path = expand(path, ctx, os.environ, "path")
            except ConfigError as e:
                raise _error(400, str(e))
        if not Path(path).is_absolute():
            if not isinstance(raw_cwd, str) or not raw_cwd:
                raise _error(400, "a relative path needs cwd")
            try:
                ctx = placeholder_context(self._config().settings)
                cwd = expand(raw_cwd, ctx, os.environ, "cwd")
            except ConfigError as e:
                raise _error(400, str(e))
            if not Path(cwd).is_absolute():
                raise _error(400, "cwd must be an absolute path")
            path = str(Path(cwd) / path)
        try:
            return script_args.script_options(Path(path))
        except OSError as e:
            return {"options": [], "subcommands": False,
                    "error": f"could not read the script: {e}"}


def _version_of(body: dict) -> str:
    """The version of jobs.toml a write body names; 400 when missing."""
    version = body.get("version")
    if not isinstance(version, str) or not version:
        raise _error(400, "version must be text - reload the page")
    return version


def _table_of(body: dict, key: str) -> dict:
    value = body.get(key)
    if not isinstance(value, dict):
        raise _error(400, f"{key} must be an object")
    return value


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
