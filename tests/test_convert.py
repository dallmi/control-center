import dataclasses
import os
import shutil
import tomllib
from datetime import datetime
from pathlib import Path

import control_center.convert as convert
from control_center.config import PAGE_HEADER, is_page_owned, load_config
from control_center.convert import comments_to_notes, convert_if_needed
import control_center.state as state
from control_center.state import StateStore

ENV = {}  # hermetic: no OneDrive, no %NAME% from the machine
NOW = datetime(2026, 11, 30, 10, 0, 0)
STAMP = "20261130-100000"
ROOT = Path(__file__).resolve().parent.parent

JOBS = """\
# Control Center job definitions.
#
# - Paths may use {projects}.

[settings]
# projects must be a drive-letter path
projects   = 'D:\\Projects'
conda_root = '%LOCALAPPDATA%\\Anaconda'
conda_env  = 'Analytics'          # {conda_python} lives in the env
remind_at  = '08:30'
port       = 8790                 # the other app uses 8780
holidays   = [2026-12-25]

# Daily refresh: runs three times a day
[[job]]
id       = 'cplan'
name     = 'CPLAN # daily'        # never run two at once
group    = 'cplan'
cwd      = '{projects}\\cplan'
period   = 'day'
schedule = { days = 'business', times = ['07:30', '09:00'] }
steps = [
  { name = 'Check files', cmd = "check.ps1 '#1'", expect_output = 'RESULT: #ok' },
  # { name = 'Agent pack', cmd = 'agentpack.ps1' },
]

# This stays with cplan: a blank line follows it.

[[job]]
id       = 'geduld'
name     = 'GEDULD monthly'
cwd      = '{projects}\\geduld'
period   = 'month'
schedule = { days = 'business', times = ['18:00'] }
remind_from_day = 5               # reminder from the 5th
steps = [
  { name = 'Profile', cmd = 'python profile.py' },
]
"""

UI_JOBS = """\
# jobs.ui.toml - written by the Control Center page; hand-added comments are not kept.

[[job]]
id       = 'report'
name     = 'Report'
cwd      = '{projects}\\report'
period   = 'day'
schedule = 'manual'
steps = [
  { name = 'Run report.py', cmd = 'python "{projects}\\report\\report.py"' },
]
"""


def _store(tmp_path):
    return StateStore(tmp_path / "state", "m", lambda pid: True)


def _pair(tmp_path, jobs=JOBS, ui=UI_JOBS):
    (tmp_path / "jobs.toml").write_text(jobs, encoding="utf-8", newline="\n")
    if ui is not None:
        (tmp_path / "jobs.ui.toml").write_text(ui, encoding="utf-8",
                                               newline="\n")


def _snapshot(tmp_path):
    return {p.relative_to(tmp_path).as_posix(): p.read_bytes()
            for p in sorted(tmp_path.rglob("*"))
            if p.is_file() and "locks" not in p.parts}


def _loaded(path, env=ENV):
    cfg = load_config(path, env=env)
    return cfg.settings, [dataclasses.replace(j, source="jobs.toml")
                          for j in cfg.jobs]


# ---------------------------------------------------------------- comments

def test_comments_inside_job_and_trailing_go_to_that_job():
    notes = comments_to_notes(JOBS)
    assert notes["geduld"] == ["reminder from the 5th"]
    assert notes["cplan"][:2] == ["Daily refresh: runs three times a day",
                                  "never run two at once"]


def test_comment_run_directly_above_header_goes_to_job_below():
    text = ("[settings]\nprojects = 'D:\\\\P'\n\n"
            "[[job]]\nid = 'a'\n"
            "# about b, line 1\n# about b, line 2\n"
            "[[job]]\nid = 'b'\n")
    notes = comments_to_notes(text)
    assert notes == {"b": ["about b, line 1", "about b, line 2"]}


def test_comment_above_header_after_blank_line_stays_with_job_above():
    notes = comments_to_notes(JOBS)
    assert notes["cplan"][-1] == "This stays with cplan: a blank line follows it."
    assert "This stays with cplan: a blank line follows it." \
        not in notes["geduld"]


def test_commented_out_step_becomes_a_note():
    notes = comments_to_notes(JOBS)
    assert "{ name = 'Agent pack', cmd = 'agentpack.ps1' }," in notes["cplan"]


def test_top_and_settings_comments_are_dropped():
    notes = comments_to_notes(JOBS)
    flat = [line for lines in notes.values() for line in lines]
    for dropped in ("Control Center job definitions.",
                    "- Paths may use {projects}.",
                    "projects must be a drive-letter path",
                    "{conda_python} lives in the env",
                    "the other app uses 8780"):
        assert dropped not in flat
    assert set(notes) == {"cplan", "geduld"}


def test_hash_inside_strings_is_not_a_comment():
    notes = comments_to_notes(JOBS)
    flat = [line for lines in notes.values() for line in lines]
    assert not any("daily'" in s or "#1" in s or "#ok" in s for s in flat)
    assert notes["cplan"] == [
        "Daily refresh: runs three times a day",
        "never run two at once",
        "{ name = 'Agent pack', cmd = 'agentpack.ps1' },",
        "This stays with cplan: a blank line follows it.",
    ]


def test_multiline_strings_hide_hash_and_headers():
    text = ("[settings]\nprojects = 'D:\\\\P'\n\n"
            "[[job]]\nid = 'a'\n"
            "follow_up = '''\n# not a comment\n[[job]]\n'''  # real one\n"
            'name = """x \\""" # still in the string\n"""\n'
            "[job.vars]\n# a's var\nK = 'v'\n"
            "[[job]]\nid = 'b'\n")
    assert len(tomllib.loads(text)["job"]) == 2
    assert comments_to_notes(text) == {"a": ["real one", "a's var"]}


def test_crlf_and_empty_comment_lines():
    text = "[[job]]\r\nid = 'a'\r\n#\r\n# kept\r\n"
    assert comments_to_notes(text) == {"a": ["kept"]}


# ---------------------------------------------------------------- convert

def test_converts_pair_into_one_file(tmp_path):
    _pair(tmp_path)
    before = _loaded(tmp_path / "jobs.toml")
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "converted", r.message
    text = (tmp_path / "jobs.toml").read_text(encoding="utf-8")
    assert is_page_owned(text)
    assert text.startswith(PAGE_HEADER)
    assert not (tmp_path / "jobs.ui.toml").exists()
    assert sorted(r.backups) == [f"jobs-before-page-{STAMP}.toml",
                                 f"jobs.ui-before-page-{STAMP}.toml"]
    backup = tmp_path / "state" / "backup"
    assert (backup / f"jobs-before-page-{STAMP}.toml").read_text(
        encoding="utf-8") == JOBS
    assert (backup / f"jobs.ui-before-page-{STAMP}.toml").read_text(
        encoding="utf-8") == UI_JOBS
    assert (backup / f"jobs.ui-moved-{STAMP}.toml").read_text(
        encoding="utf-8") == UI_JOBS
    # anti-goal: same settings and jobs as before, source aside
    assert _loaded(tmp_path / "jobs.toml") == before
    raw = tomllib.loads(text)
    assert [j["id"] for j in raw["job"]] == ["cplan", "geduld", "report"]
    assert raw["job"][0]["notes"] == (
        "Daily refresh: runs three times a day\n"
        "never run two at once\n"
        "{ name = 'Agent pack', cmd = 'agentpack.ps1' },\n"
        "This stays with cplan: a blank line follows it.")
    assert raw["job"][1]["notes"] == "reminder from the 5th"
    assert "notes" not in raw["job"][2]


def test_loaded_jobs_equal_before_and_after(tmp_path):
    shutil.copyfile(ROOT / "tests" / "fixtures" / "jobs.old-layout.toml",
                    tmp_path / "jobs.toml")
    (tmp_path / "jobs.ui.toml").write_text(UI_JOBS, encoding="utf-8",
                                           newline="\n")
    env = {"OneDrive": "D:\\OneDrive"}  # the example uses {onedrive}
    before = _loaded(tmp_path / "jobs.toml", env)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=env)
    assert r.state == "converted", r.message
    assert _loaded(tmp_path / "jobs.toml", env) == before
    raw = tomllib.loads((tmp_path / "jobs.toml").read_text(encoding="utf-8"))
    notes = {j["id"]: j.get("notes", "") for j in raw["job"]}
    assert "name_period: the month a file holds" in notes["geduld"]
    assert ("{ name = 'Build dashboard', cmd = 'python UnifiedPipeline"
            "\\scripts\\build_standalone.py' },") in notes["brightcove"]


def test_existing_notes_are_kept_before_comments(tmp_path):
    jobs = JOBS.replace("remind_from_day = 5",
                        "notes = 'written by hand'\nremind_from_day = 5")
    _pair(tmp_path, jobs=jobs, ui=None)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "converted", r.message
    raw = tomllib.loads((tmp_path / "jobs.toml").read_text(encoding="utf-8"))
    assert raw["job"][1]["notes"] == "written by hand\nreminder from the 5th"


def test_without_ui_file_only_jobs_toml_is_backed_up(tmp_path):
    _pair(tmp_path, ui=None)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "converted", r.message
    assert r.backups == [f"jobs-before-page-{STAMP}.toml"]
    assert sorted(p.name for p in (tmp_path / "state" / "backup").iterdir()) \
        == [f"jobs-before-page-{STAMP}.toml"]


def test_second_call_is_done_and_changes_nothing(tmp_path):
    _pair(tmp_path)
    assert convert_if_needed(tmp_path, _store(tmp_path), NOW,
                             env=ENV).state == "converted"
    before = _snapshot(tmp_path)
    r = convert_if_needed(tmp_path, _store(tmp_path),
                          datetime(2026, 12, 1, 9, 0, 0), env=ENV)
    assert r.state == "done"
    assert r.backups == []
    assert _snapshot(tmp_path) == before


def test_page_owned_file_with_leftover_ui_file_is_done(tmp_path):
    _pair(tmp_path)
    convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    (tmp_path / "jobs.ui.toml").write_text(UI_JOBS, encoding="utf-8",
                                           newline="\n")
    before = _snapshot(tmp_path)
    r = convert_if_needed(tmp_path, _store(tmp_path),
                          datetime(2026, 12, 1, 9, 0, 0), env=ENV)
    assert r.state == "done"
    assert _snapshot(tmp_path) == before


def test_failure_leaves_files_untouched(tmp_path, monkeypatch):
    _pair(tmp_path)
    before = _snapshot(tmp_path)
    real_render = convert.render

    def lossy(doc):  # drops the last job: the equality check must catch it
        return real_render({**doc, "jobs": doc["jobs"][:-1]})

    monkeypatch.setattr(convert, "render", lossy)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "failed"
    assert r.message
    assert r.backups == []
    assert _snapshot(tmp_path) == before
    assert sorted(p.name for p in tmp_path.iterdir()
                  if p.name != "state") == ["jobs.toml", "jobs.ui.toml"]


def test_failure_after_write_restores_jobs_toml(tmp_path, monkeypatch):
    jobs = JOBS.replace("\n", "\r\n")  # restored byte for byte
    (tmp_path / "jobs.toml").write_bytes(b"\xef\xbb\xbf" + jobs.encode())
    (tmp_path / "jobs.ui.toml").write_text(UI_JOBS, encoding="utf-8",
                                           newline="\n")
    original = (tmp_path / "jobs.toml").read_bytes()

    def broken_move(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(convert, "_move", broken_move)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "failed"
    assert "disk full" in r.message
    assert (tmp_path / "jobs.toml").read_bytes() == original
    assert (tmp_path / "jobs.ui.toml").read_text(encoding="utf-8") == UI_JOBS


def _flaky_replace(monkeypatch, fails_on, times):
    """os.replace that raises PermissionError `times` times (None: always)
    for sources `fails_on` accepts, as a virus scanner holding a file does."""
    monkeypatch.setattr(state, "REPLACE_RETRY_DELAY", 0)
    real, calls = os.replace, []

    def replace(src, dst):
        if fails_on(Path(src)):
            calls.append(Path(src).name)
            if times is None or len(calls) <= times:
                raise PermissionError(13, "in use by another process")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    return calls


def _leftover_temp(tmp_path):
    return [p.name for p in tmp_path.iterdir() if p.name.startswith(".")]


def test_move_held_briefly_is_retried(tmp_path, monkeypatch):
    _pair(tmp_path)
    calls = _flaky_replace(monkeypatch, lambda p: p.name == "jobs.ui.toml",
                           times=2)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "converted", r.message
    assert len(calls) == 3
    assert not (tmp_path / "jobs.ui.toml").exists()
    assert (tmp_path / "state" / "backup"
            / f"jobs.ui-moved-{STAMP}.toml").exists()


def test_move_always_held_restores_jobs_toml(tmp_path, monkeypatch):
    _pair(tmp_path)
    jobs_before = (tmp_path / "jobs.toml").read_bytes()
    calls = _flaky_replace(monkeypatch, lambda p: p.name == "jobs.ui.toml",
                           times=None)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "failed"
    assert "nothing changed" in r.message
    assert len(calls) == state.REPLACE_ATTEMPTS
    assert (tmp_path / "jobs.toml").read_bytes() == jobs_before
    assert (tmp_path / "jobs.ui.toml").read_text(encoding="utf-8") == UI_JOBS
    assert _leftover_temp(tmp_path) == []


def test_failed_restore_is_reported_truthfully(tmp_path, monkeypatch):
    _pair(tmp_path)
    calls = _flaky_replace(
        monkeypatch,
        lambda p: p.name == "jobs.ui.toml" or p.name.endswith(".restore"),
        times=None)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "failed"
    assert len(calls) == 2 * state.REPLACE_ATTEMPTS
    assert "nothing changed" not in r.message
    assert "jobs.toml was converted" in r.message
    assert f"jobs-before-page-{STAMP}.toml" in r.message
    assert f"jobs.ui-before-page-{STAMP}.toml" in r.message
    assert sorted(r.backups) == [f"jobs-before-page-{STAMP}.toml",
                                 f"jobs.ui-before-page-{STAMP}.toml"]
    assert is_page_owned((tmp_path / "jobs.toml").read_text(encoding="utf-8"))
    assert _leftover_temp(tmp_path) == []


def test_broken_ui_file_fails_and_changes_nothing(tmp_path):
    _pair(tmp_path, ui="[[job]]\nid = 'x'\nthis is not toml\n")
    before = _snapshot(tmp_path)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "failed"
    assert "jobs.ui.toml" in r.message
    assert _snapshot(tmp_path) == before


def test_broken_jobs_toml_fails_and_changes_nothing(tmp_path):
    _pair(tmp_path, jobs=JOBS.replace("period   = 'month'",
                                      "period   = 'week'"))
    before = _snapshot(tmp_path)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "failed"
    assert "period" in r.message
    assert _snapshot(tmp_path) == before


def test_missing_jobs_toml_fails(tmp_path):
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "failed"
    assert "jobs.toml" in r.message
    assert not (tmp_path / "jobs.toml").exists()


def test_a_failed_lock_release_keeps_the_conversion(tmp_path, monkeypatch):
    """The files are converted once _convert returns; a lock that cannot be
    removed afterwards must not report that as a failed conversion."""
    _pair(tmp_path)

    def boom(self):
        raise PermissionError("lock file in use")

    monkeypatch.setattr(state.Lock, "release", boom)
    r = convert_if_needed(tmp_path, _store(tmp_path), NOW, env=ENV)
    assert r.state == "converted", r.message
    assert is_page_owned((tmp_path / "jobs.toml").read_text(encoding="utf-8"))


def test_busy_when_lock_is_held(tmp_path):
    _pair(tmp_path)
    store = _store(tmp_path)
    lock = store.acquire("convert", 4242, NOW)
    assert lock is not None
    before = _snapshot(tmp_path)
    r = convert_if_needed(tmp_path, store, NOW, env=ENV)
    assert r.state == "busy"
    assert _snapshot(tmp_path) == before
    lock.release()
    assert convert_if_needed(tmp_path, store, NOW,
                             env=ENV).state == "converted"
