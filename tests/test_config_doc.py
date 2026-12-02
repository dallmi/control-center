import copy
import hashlib
import ntpath
import os
import re
import tomllib
import types

import pytest

from control_center.config import PAGE_HEADER, ConfigError, load_config
from control_center.config_doc import (
    VersionConflict, add_job, delete_job, make_id, read_doc, render,
    replace_job, replace_settings, save, set_schedule, toml_str,
)

ENV = {}  # hermetic: no OneDrive, no %NAME% from the machine


def _doc():
    return {
        "settings": {
            "projects": "D:\\Projects",
            "conda_root": "%LOCALAPPDATA%\\Anaconda",
            "conda_env": "Analytics",
            "remind_at": "08:30",
            "port": 8790,
            "holidays": ["2026-12-25"],
        },
        "jobs": [
            {"id": "a", "name": "A", "cwd": "{projects}\\a", "period": "day",
             "schedule": "manual",
             "steps": [{"name": "Go", "cmd": "echo a"}]},
            {"id": "b", "name": "B", "group": "g", "cwd": "{projects}\\b",
             "period": "month",
             "schedule": {"business_day": 1, "times": ["16:55"]},
             "remind_from_day": 5, "pause_seconds": 10,
             "vars": {"KEY": "{conda_python}"},
             "steps": [
                 {"name": "One", "cmd": "python one.py",
                  "expect_output": "OK"},
                 {"name": "Two", "cmd": "python two.py", "cwd": "sub"},
             ],
             "pre": [{"check": "new_file", "glob": "in\\*.xlsx",
                      "kind": "input",
                      "name_period": "X_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})"}],
             "post": [{"check": "modified", "path": "out\\x.parquet"}],
             "follow_up": "Tell someone.",
             "notes": "first line\nsecond line"},
        ],
    }


def _write(tmp_path, doc=None):
    path = tmp_path / "jobs.toml"
    path.write_text(render(doc or _doc()), encoding="utf-8", newline="\n")
    return path


# ---------------------------------------------------------------- read/render

def test_render_round_trip(tmp_path):
    text = render(_doc())
    assert text.startswith(PAGE_HEADER + "\n[settings]\n")
    path = _write(tmp_path)
    doc, _ = read_doc(path)
    assert doc == _doc()
    assert render(doc) == text
    cfg = load_config(path, env=ENV)
    assert [j.id for j in cfg.jobs] == ["a", "b"]


def test_placeholders_kept_verbatim(tmp_path):
    doc = _doc()
    doc["jobs"][0]["cwd"] = "{projects}\\x"
    doc["jobs"][0]["steps"][0]["cmd"] = "%APPDATA%\\y.ps1"
    path = _write(tmp_path, doc)
    text = path.read_text(encoding="utf-8")
    assert "cwd      = '{projects}\\x'" in text
    assert "cmd = '%APPDATA%\\y.ps1'" in text
    back, _ = read_doc(path)
    assert back["jobs"][0]["cwd"] == "{projects}\\x"
    assert back["jobs"][0]["steps"][0]["cmd"] == "%APPDATA%\\y.ps1"
    assert back["settings"]["conda_root"] == "%LOCALAPPDATA%\\Anaconda"


def test_tricky_strings_round_trip(tmp_path):
    notes = 'a\nb\\c"""d'
    doc = _doc()
    job = doc["jobs"][0]
    job["name"] = "it's"
    job["cwd"] = "C:\\dir\\"
    job["notes"] = notes
    job["follow_up"] = 'say "hi"\tnow'
    job["steps"][0]["cmd"] = "it's C:\\dir\\"
    path = _write(tmp_path, doc)
    back, _ = read_doc(path)
    assert back["jobs"][0]["name"] == "it's"
    assert back["jobs"][0]["cwd"] == "C:\\dir\\"
    assert back["jobs"][0]["notes"] == notes
    assert back["jobs"][0]["follow_up"] == 'say "hi"\tnow'
    assert back["jobs"][0]["steps"][0]["cmd"] == "it's C:\\dir\\"
    assert render(back) == render(doc)


@pytest.mark.parametrize("s", [
    "", "plain", "it's", "C:\\dir\\", "a\nb", "\r\n", 'q"uote', "x\x01y",
    "\x7f", "'''", '"""', "\u00e4\u00f6\u00fc",
])
def test_toml_str_reads_back(s):
    assert tomllib.loads(f"v = {toml_str(s)}")["v"] == s


@pytest.mark.parametrize("notes", [
    "", "\n", "\nlead", "trail\n", 'end"', 'end""', '"""', "\\", "a\r\nb",
    "tab\there", "x\x01y",
])
def test_notes_read_back(tmp_path, notes):
    doc = _doc()
    doc["jobs"][0]["notes"] = notes
    back, _ = read_doc(_write(tmp_path, doc))
    assert back["jobs"][0].get("notes", "") == notes


def test_hand_file_bom_crlf_dates(tmp_path):
    p = tmp_path / "jobs.toml"
    text = ("[settings]\r\n"
            "projects = 'D:\\Projects'\r\n"
            "conda_root = 'D:\\Tools\\Anaconda'\r\n"
            "conda_env = 'Analytics'\r\n"
            "holidays = [2026-12-25]\r\n")
    p.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    doc, version = read_doc(p)
    assert doc["settings"]["holidays"] == ["2026-12-25"]
    assert "holidays   = ['2026-12-25']" in render(doc)
    assert version == hashlib.sha256(p.read_bytes()).hexdigest()


def test_read_doc_refuses_invalid_toml(tmp_path):
    p = tmp_path / "jobs.toml"
    p.write_text("[settings\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid TOML"):
        read_doc(p)
    with pytest.raises(ConfigError, match="cannot read"):
        read_doc(tmp_path / "missing.toml")


def test_key_order_and_defaults_omitted():
    job = {
        "notes": "", "follow_up": "", "post": [], "pre": [], "vars": {},
        "pause_seconds": 0, "steps": [{"cmd": "echo", "name": "S"}],
        "schedule": {"times": ["07:30"], "days": "business"},
        "period": "day", "cwd": "{projects}", "name": "N", "id": "n",
        "remind_from_day": None,
    }
    doc = {"settings": _doc()["settings"], "jobs": [job]}
    block = render(doc).split("[[job]]\n", 1)[1]
    assert block.splitlines() == [
        "id       = 'n'",
        "name     = 'N'",
        "cwd      = '{projects}'",
        "period   = 'day'",
        "schedule = { days = 'business', times = ['07:30'] }",
        "steps = [",
        "  { name = 'S', cmd = 'echo' },",
        "]",
    ]


def test_key_order_full_job():
    doc = _doc()
    doc["jobs"][1]["vars"]["odd key"] = "w"
    doc["jobs"][1]["post"][0]["kind"] = "blocking"
    block = render(doc).split("[[job]]\n")[2]
    assert block.splitlines() == [
        "id       = 'b'",
        "name     = 'B'",
        "group    = 'g'",
        "cwd      = '{projects}\\b'",
        "period   = 'month'",
        "schedule = { business_day = 1, times = ['16:55'] }",
        "remind_from_day = 5",
        "pause_seconds = 10",
        "vars     = { KEY = '{conda_python}', 'odd key' = 'w' }",
        "steps = [",
        "  { name = 'One', cmd = 'python one.py', expect_output = 'OK' },",
        "  { name = 'Two', cmd = 'python two.py', cwd = 'sub' },",
        "]",
        "pre = [",
        "  { check = 'new_file', glob = 'in\\*.xlsx', kind = 'input', "
        "name_period = 'X_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})' },",
        "]",
        "post = [",
        "  { check = 'modified', path = 'out\\x.parquet' },",
        "]",
        "follow_up = 'Tell someone.'",
        'notes = """',
        'first line',
        'second line"""',
    ]


def test_settings_layout():
    head = render(_doc()).split("\n[[job]]")[0]
    assert head.splitlines() == [
        PAGE_HEADER.rstrip("\n"),
        "",
        "[settings]",
        "projects   = 'D:\\Projects'",
        "conda_root = '%LOCALAPPDATA%\\Anaconda'",
        "conda_env  = 'Analytics'",
        "remind_at  = '08:30'",
        "port       = 8790",
        "holidays   = ['2026-12-25']",
    ]


# ---------------------------------------------------------------- save

def test_save_refuses_stale_version(tmp_path):
    path = _write(tmp_path)
    before = path.read_bytes()
    doc, _ = read_doc(path)
    with pytest.raises(VersionConflict):
        save(path, doc, "0" * 64, tmp_path / "backup")
    assert path.read_bytes() == before
    assert not (tmp_path / "backup").exists()


def test_save_refuses_invalid_doc(tmp_path):
    path = _write(tmp_path)
    before = path.read_bytes()
    doc, version = read_doc(path)
    doc["jobs"][0]["steps"] = []
    with pytest.raises(ConfigError, match="steps must be a non-empty list"):
        save(path, doc, version, tmp_path / "backup")
    assert path.read_bytes() == before
    assert not (tmp_path / "backup").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["jobs.toml"]


def test_save_backs_up_and_prunes(tmp_path):
    path = _write(tmp_path)
    backup = tmp_path / "backup"
    backup.mkdir()
    keep = ["jobs-before-page-20261201-120000.toml",
            "jobs.ui-before-page-20261201-120000.toml",
            "jobs.ui-20261201-120000.toml", "notes.txt"]
    for name in keep:
        (backup / name).write_text("x", encoding="utf-8")
    doc, version = read_doc(path)
    for i in range(22):
        doc = replace_settings(doc, {**doc["settings"], "port": 9000 + i})
        version = save(path, doc, version, backup)
    made = sorted(p.name for p in backup.glob("jobs-*.toml")
                  if not p.name.startswith("jobs-before-page-"))
    assert len(made) == 20
    for name in keep:
        assert (backup / name).exists()
    # the newest backup holds the file as it was before the last save
    def key(name):
        m = re.fullmatch(r"jobs-(\d{8}-\d{6})(?:-(\d+))?\.toml", name)
        assert m, name
        return m.group(1), int(m.group(2) or 1)
    newest = max(made, key=key)
    assert "port       = 9020\n" in (backup / newest).read_text(
        encoding="utf-8")


def test_save_returns_new_version(tmp_path):
    path = _write(tmp_path)
    doc, version = read_doc(path)
    doc["jobs"][0]["name"] = "Renamed"
    new = save(path, doc, version, tmp_path / "backup")
    assert new == hashlib.sha256(path.read_bytes()).hexdigest()
    assert new != version
    assert read_doc(path) == (doc, new)
    assert load_config(path, env=ENV).job("a").name == "Renamed"


# ---------------------------------------------------------------- edits

def test_add_job_refuses_case_clash():
    doc = _doc()
    doc["jobs"][0]["id"] = "cplan"
    job = {"id": "CPLAN", "name": "C", "cwd": "{projects}", "period": "day",
           "steps": [{"name": "S", "cmd": "echo"}]}
    with pytest.raises(ConfigError, match="CPLAN"):
        add_job(doc, job)


def test_add_job_makes_id_and_leaves_doc_alone():
    doc = _doc()
    before = copy.deepcopy(doc)
    job = {"name": "A", "cwd": "{projects}", "period": "day",
           "steps": [{"name": "S", "cmd": "echo"}]}
    new = add_job(doc, job)
    assert doc == before
    assert "id" not in job
    assert new["jobs"][-1]["id"] == "a_2"
    assert new["jobs"][:-1] == before["jobs"]


def test_replace_job_keeps_id():
    doc = _doc()
    job = dict(doc["jobs"][0], name="New")
    new = replace_job(doc, "a", job)
    assert new["jobs"][0]["name"] == "New"
    assert doc["jobs"][0]["name"] == "A"
    with pytest.raises(ConfigError, match="id"):
        replace_job(doc, "a", dict(job, id="z"))
    with pytest.raises(KeyError):
        replace_job(doc, "nope", job)


def test_set_schedule_writes_period():
    doc = _doc()
    new = set_schedule(doc, "a", {"business_day": 1, "times": ["16:55"]},
                       "month")
    job = new["jobs"][0]
    assert job["period"] == "month"
    assert job["schedule"] == {"business_day": 1, "times": ["16:55"]}
    assert doc["jobs"][0]["schedule"] == "manual"
    assert "schedule = { business_day = 1, times = ['16:55'] }" in \
        render(new).split("[[job]]")[1]
    with pytest.raises(KeyError):
        set_schedule(doc, "nope", "manual", "day")


def test_delete_unknown_job_raises_keyerror():
    doc = _doc()
    with pytest.raises(KeyError):
        delete_job(doc, "nope")
    new = delete_job(doc, "a")
    assert [j["id"] for j in new["jobs"]] == ["b"]
    assert len(doc["jobs"]) == 2


def test_replace_settings():
    doc = _doc()
    new = replace_settings(doc, {**doc["settings"], "remind_at": "09:00"})
    assert new["settings"]["remind_at"] == "09:00"
    assert doc["settings"]["remind_at"] == "08:30"
    assert new["jobs"] == doc["jobs"]


def test_make_id():
    assert make_id("Export Report", set()) == "export_report"
    assert make_id("report", {"Report"}) == "report_2"
    assert make_id("export-report", {"export-report"}) == "export-report_2"
    assert make_id("export-report",
                   {"export-report", "export-report_2"}) == "export-report_3"
    assert make_id("\u00dcbersicht", set()) == "bersicht"
    assert make_id("___", set()) == "job"


def test_projects_placeholder_native_paths(tmp_path):
    from control_center import config_doc
    projects = str(tmp_path / "cc")
    inside = str(tmp_path / "cc" / "Reports" / "x.py")
    outside = str(tmp_path / "tools" / "x.py")
    sep = os.sep
    assert config_doc._with_placeholder(inside, projects) == \
        f"{{projects}}{sep}Reports{sep}x.py"
    assert config_doc._with_placeholder(projects, projects) == "{projects}"
    assert config_doc._with_placeholder(outside, projects) == outside


@pytest.mark.parametrize("path, projects, expected", [
    # drive letter and folder case differ
    ("d:\\projects\\Rep\\x.py", "D:\\Projects",
     "{projects}\\Rep\\x.py"),
    # trailing separator in the setting: it is part of the expansion
    ("D:\\Projects\\Rep\\x.py", "D:\\Projects\\",
     "{projects}Rep\\x.py"),
    ("D:\\Projects", "D:\\Projects\\", "{projects}"),
    # a sibling folder sharing the prefix is outside
    ("D:\\Projects2\\x.py", "D:\\Projects", "D:\\Projects2\\x.py"),
    # UNC path in different case
    ("\\\\SRV\\share\\proj\\a\\x.py", "\\\\srv\\Share\\Proj",
     "{projects}\\a\\x.py"),
    # another drive stays absolute
    ("E:\\Projects\\x.py", "D:\\Projects", "E:\\Projects\\x.py"),
])
def test_projects_placeholder_windows_rules(monkeypatch, path, projects,
                                            expected):
    from control_center import config_doc
    monkeypatch.setattr(config_doc, "os",
                        types.SimpleNamespace(path=ntpath, sep="\\"))
    assert config_doc._with_placeholder(path, projects) == expected


def _settings(projects):
    return types.SimpleNamespace(projects=projects, conda_python="",
                                 onedrive="")


def test_written_path_relative_projects_absolute(monkeypatch):
    from control_center import config_doc
    monkeypatch.setattr(config_doc, "os",
                        types.SimpleNamespace(path=ntpath, sep="\\"))
    st = _settings("D:\\Tools\\proj")
    w = lambda p, cwd=None: config_doc.written_path(p, cwd, st, {})
    # inside the job folder: relative
    assert w("d:\\tools\\proj\\Rep\\run.py", "{projects}\\Rep") == "run.py"
    assert w("D:\\Tools\\proj\\Rep\\sub\\a.ps1", "{projects}\\Rep") \
        == "sub\\a.ps1"
    assert w("D:\\Tools\\proj\\Rep", "{projects}\\Rep") == "."
    # outside the job folder but inside projects
    assert w("D:\\Tools\\proj\\Other\\x.py", "{projects}\\Rep") == \
        "{projects}\\Other\\x.py"
    # without cwd: the same two rules
    assert w("D:\\Tools\\proj\\Other\\x.py") == "{projects}\\Other\\x.py"
    # elsewhere: absolute; a sibling sharing the cwd prefix is outside
    assert w("E:\\x\\y.py", "{projects}\\Rep") == "E:\\x\\y.py"
    assert w("D:\\Tools\\proj\\Rep2\\y.py", "D:\\Tools\\proj\\Rep") == \
        "{projects}\\Rep2\\y.py"
    with pytest.raises(ConfigError, match="unknown placeholder"):
        w("D:\\x.py", "{nope}\\a")


# ---------------------------------------------------------------- odd input

@pytest.mark.parametrize("key", ["a.b", "x y", "ä"])
def test_odd_top_level_keys_stay_one_key(key):
    doc = _doc()
    doc["settings"][key] = "s"
    doc["jobs"][0][key] = "j"
    raw = tomllib.loads(render(doc))
    assert raw["settings"][key] == "s"
    assert raw["job"][0][key] == "j"


def test_save_refuses_lone_surrogate(tmp_path):
    path = _write(tmp_path)
    before = path.read_bytes()
    doc, version = read_doc(path)
    doc["jobs"][0]["name"] = "bad \ud800 name"
    with pytest.raises(ConfigError, match="UTF-8"):
        save(path, doc, version, tmp_path / "backup")
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["jobs.toml"]


@pytest.mark.parametrize("text, message", [
    ("[job]\nid = 'a'\n", "'job' must be a list of \\[\\[job\\]\\] tables"),
    ("job = ['a']\n", "'job' must be a list of \\[\\[job\\]\\] tables"),
    ("settings = 'x'\n", "\\[settings\\] must be a table"),
])
def test_read_doc_refuses_wrong_shape(tmp_path, text, message):
    p = tmp_path / "jobs.toml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="jobs.toml: " + message):
        read_doc(p)


# ---------------------------------------------------------------- page input

SINGLE_LINE = "must be a single line without control characters"


@pytest.mark.parametrize("path, bad", [
    (("name",), "A\nB"),
    (("cwd",), "{projects}\\a\r"),
    (("steps", 1, "cmd"), "python two.py\nrm x"),
    (("steps", 0, "expect_output"), "O\x00K"),
    (("pre", 0, "glob"), "in\\*.xlsx\x1b"),
    (("vars", "KEY"), "x\x7f"),
    (("group",), "g\n"),
])
def test_page_edits_refuse_control_characters(path, bad):
    doc = _doc()
    job = copy.deepcopy(doc["jobs"][1])
    target = job
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = bad
    where = "".join(
        f"[{k}]" if isinstance(k, int) else (f".{k}" if i else k)
        for i, k in enumerate(path))
    if path[0] == "vars":
        where = "vars.KEY"
    message = f"job 'b': {where} {SINGLE_LINE}"
    with pytest.raises(ConfigError) as exc:
        replace_job(doc, "b", job)
    assert str(exc.value) == message
    with pytest.raises(ConfigError) as exc:
        add_job(doc, dict(job, id="c"))
    assert str(exc.value) == message.replace("job 'b'", "job 'c'")


def test_page_edits_allow_tabs_and_multi_line_notes():
    doc = _doc()
    job = dict(doc["jobs"][1], name="A\tB",
               notes="line one\nline two\r\nline\tthree")
    assert replace_job(doc, "b", job)["jobs"][1]["notes"] == job["notes"]


def test_page_edits_allow_a_multi_line_follow_up(tmp_path):
    """A hand-written multi-line follow_up survives an unchanged save."""
    doc = _doc()
    job = dict(doc["jobs"][1], follow_up="Tell someone.\nThen\tfile it.\r\n")
    new = replace_job(doc, "b", job)
    assert new["jobs"][1]["follow_up"] == job["follow_up"]
    path = tmp_path / "jobs.toml"
    path.write_text(render(new), encoding="utf-8", newline="\n")
    assert read_doc(path)[0]["jobs"][1]["follow_up"] == job["follow_up"]
    with pytest.raises(ConfigError) as exc:
        replace_job(doc, "b", dict(job, follow_up="bell\x07"))
    assert str(exc.value) == ("job 'b': follow_up must not contain control "
                              "characters other than line breaks and tabs")
    with pytest.raises(ConfigError) as exc:
        replace_job(doc, "b", dict(job, notes="bell\x07"))
    assert str(exc.value) == ("job 'b': notes must not contain control "
                              "characters other than line breaks and tabs")


def test_settings_and_schedule_edits_refuse_control_characters():
    doc = _doc()
    for key, value, where in [
            ("projects", "D:\\Projects\n", "projects"),
            ("conda_env", "Ana\rlytics", "conda_env"),
            ("holidays", ["2026-12-25", "2026-12-26\n"], "holidays[1]")]:
        with pytest.raises(ConfigError) as exc:
            replace_settings(doc, dict(doc["settings"], **{key: value}))
        assert str(exc.value) == f"settings: {where} {SINGLE_LINE}"
    with pytest.raises(ConfigError) as exc:
        set_schedule(doc, "a", {"days": "daily", "times": ["07:30\n"]},
                     "day")
    assert str(exc.value) == f"job 'a': schedule.times[0] {SINGLE_LINE}"
    with pytest.raises(ConfigError) as exc:
        set_schedule(doc, "a", "manual", "day\n")
    assert str(exc.value) == f"job 'a': period {SINGLE_LINE}"


def test_read_and_render_do_not_check_control_characters(tmp_path):
    """A converted hand file keeps whatever it held; only page edits are
    checked."""
    doc = _doc()
    doc["jobs"][0]["name"] = "A\x01"
    text = render(doc)
    path = tmp_path / "jobs.toml"
    path.write_text(text, encoding="utf-8", newline="\n")
    assert read_doc(path)[0]["jobs"][0]["name"] == "A\x01"
    # an unrelated page edit leaves that job alone
    assert set_schedule(read_doc(path)[0], "b", "manual", "day")


@pytest.mark.parametrize("job_id", ["remind", "Remind", "REMIND"])
def test_add_job_refuses_the_reserved_id(job_id):
    doc = _doc()
    job = dict(doc["jobs"][0], id=job_id)
    with pytest.raises(ConfigError) as exc:
        add_job(doc, job)
    assert str(exc.value) == \
        f"job id '{job_id}' is reserved for the reminder task"


def test_add_job_never_makes_the_reserved_id():
    doc = _doc()
    job = {k: v for k, v in doc["jobs"][0].items() if k != "id"}
    assert add_job(doc, dict(job, name="Remind"))["jobs"][-1]["id"] == \
        "remind_2"


def test_outputs_and_watch_round_trip(tmp_path):
    doc = _doc()
    doc["jobs"][0]["outputs"] = [
        {"source": "out\\<date>\\a.csv", "deliver_to": "D:\\Team"},
        {"source": "out\\b", "kind": "folder", "deliver_to": "D:\\Team",
         "how": "env:OUT_DIR", "setting_folder": "D:\\Tools\\out",
         "versions": "history", "subfolder": "{YYYY}_{MM}", "shift": -1,
         "required": True},
    ]
    doc["jobs"][0]["watch"] = ["D:\\Tools\\out"]
    text = render(doc)
    assert "outputs = [\n" in text
    assert "kind = 'file'" not in text and "how = 'copy'" not in text
    assert "versions = 'newest'" not in text and "date = 'run'" not in text
    assert "required = false" not in text and "shift = 0" not in text
    assert re.search(r"^watch\s+= \['D:\\Tools\\out'\]$", text, re.M)
    path = _write(tmp_path, doc)
    back, _ = read_doc(path)
    first = back["jobs"][0]["outputs"][0]
    assert first == {"source": "out\\<date>\\a.csv", "deliver_to": "D:\\Team"}
    assert back["jobs"][0]["outputs"][1] == doc["jobs"][0]["outputs"][1]
    assert back["jobs"][0]["watch"] == ["D:\\Tools\\out"]
    assert render(back) == text
    job = load_config(path, env=ENV).jobs[0]
    assert len(job.outputs) == 2 and len(job.watch) == 1


def test_empty_outputs_and_watch_are_left_out():
    doc = _doc()
    doc["jobs"][0]["outputs"] = []
    doc["jobs"][0]["watch"] = []
    text = render(doc)
    assert "outputs" not in text and "watch" not in text
