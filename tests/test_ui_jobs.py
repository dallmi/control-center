import ntpath
import os
import tomllib
import types

import pytest

from control_center.config import (
    UI_JOBS_FILE, ConfigError, Schedule, load_config,
)
from control_center.ui_jobs import (
    PageJob, Script, UiFileConflict, add_job, delete_job, make_id, page_job,
    render, update_job, update_schedule, validate,
)
from tests.fakes import write_config

MANUAL = Schedule("manual")
WEEKLY = Schedule("weekdays", times=("09:00",), weekdays=("tue", "thu"))
MONTHLY = Schedule("day", n=5, times=("18:00",))

MAIN_JOB = """
[[job]]
id = 'a'
name = 'A'
cwd = '{projects}'
period = 'day'
steps = [{ name = 'Go', cmd = 'echo a' }]
"""


def _setup(tmp_path, jobs_toml=""):
    """jobs.toml in tmp_path/cc, which is also the projects folder."""
    cc = tmp_path / "cc"
    cc.mkdir()
    path = write_config(cc, jobs_toml)
    return path, cc / UI_JOBS_FILE, tmp_path / "backup"


def _script(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_text("print('hi')\n", encoding="utf-8")
    return str(p)


def _backups(backup_dir):
    return sorted(backup_dir.glob("jobs.ui-*.toml")) \
        if backup_dir.exists() else []


def test_make_id_ignores_case_of_taken():
    assert make_id("report", {"Report"}) == "report_2"


def test_make_id():
    assert make_id("Export Report", set()) == "export_report"
    assert make_id("export-report", {"export-report"}) == "export-report_2"
    assert make_id("export-report",
                   {"export-report", "export-report_2"}) == "export-report_3"
    assert make_id("\u00dcbersicht", set()) == "bersicht"
    assert make_id("___", set()) == "job"


@pytest.mark.parametrize("folder, file", [
    ("A B", "it's.py"),
    ("\u00dcbersicht", "x.py"),
])
def test_roundtrip_paths(tmp_path, folder, file):
    path, ui, backup = _setup(tmp_path)
    script = _script(tmp_path / "tools" / folder, file)  # outside projects
    name = "It's \"\u00dcbersicht\"\t\\ report"
    args = '--name "it\'s" --quiet'
    jid = add_job(load_config(path), script, name, args, WEEKLY, backup)

    text = ui.read_bytes().decode("utf-8")
    assert "{projects}" not in text
    tomllib.loads(text)  # valid TOML on its own
    cfg = load_config(path)
    assert cfg.ui_error is None
    pj = page_job(cfg.job(jid))
    assert pj == PageJob(jid, name, script, args, WEEKLY)
    assert cfg.job(jid).source == UI_JOBS_FILE
    assert str(cfg.job(jid).cwd) == os.path.dirname(script)


def test_projects_placeholder(tmp_path):
    path, ui, backup = _setup(tmp_path)
    script = _script(tmp_path / "cc" / "Reports" / "scripts",
                     "export_report.py")
    jid = add_job(load_config(path), script, "Export report", "", MANUAL,
                  backup)
    text = ui.read_text(encoding="utf-8")
    sep = os.sep
    assert (f"cwd      = '{{projects}}{sep}Reports{sep}scripts'"
            in text)
    assert (f"cmd = 'python \"{{projects}}{sep}Reports{sep}scripts{sep}"
            "export_report.py\"'" in text)
    assert str(tmp_path) not in text
    cfg = load_config(path)
    assert page_job(cfg.job(jid)).script == script
    assert cfg.job(jid).steps[0].name == "Run export_report.py"


def test_render_layout(tmp_path):
    job = PageJob("export_report", "Export report",
                  str(tmp_path / "p" / "export_report.py"), "--quiet",
                  WEEKLY)
    text = render([job], str(tmp_path / "p"))
    sep = os.sep
    assert text.startswith("# ")
    assert ("written by the Control Center page; hand-added comments are "
            "not kept") in text
    assert text.endswith(
        "[[job]]\n"
        "id       = 'export_report'\n"
        "name     = 'Export report'\n"
        "cwd      = '{projects}'\n"
        "period   = 'day'\n"
        "schedule = { weekdays = ['tue', 'thu'], times = ['09:00'] }\n"
        "steps = [\n"
        "  { name = 'Run export_report.py', cmd = 'python "
        f"\"{{projects}}{sep}export_report.py\" --quiet' }},\n"
        "]\n")


@pytest.mark.parametrize("bad", [
    "50%.py", "{x}.py", "rel.py", "x.txt", "missing.py"])
def test_validate_rejects_scripts(tmp_path, bad):
    if bad == "rel.py":
        script = bad
    elif bad == "missing.py":
        script = str(tmp_path / bad)
    else:
        script = _script(tmp_path, bad)
    with pytest.raises(ConfigError, match="script"):
        validate(script, "Name", "")


def test_validate_accepts_upper_case_suffix(tmp_path):
    validate(_script(tmp_path, "X.PY"), "Name", "--a 'b c'")


@pytest.mark.parametrize("args", [
    "a & b", "%X%", "{projects}", "a\nb", "a | b", "a < b", "a > b", "a ^ b"])
def test_validate_rejects_args(tmp_path, args):
    with pytest.raises(ConfigError, match="arguments"):
        validate(_script(tmp_path, "x.py"), "Name", args)


@pytest.mark.parametrize("name", ["", "  ", "a\nb", "a\rb"])
def test_validate_rejects_names(tmp_path, name):
    with pytest.raises(ConfigError, match="name"):
        validate(_script(tmp_path, "x.py"), name, "")


def test_period_follows_schedule(tmp_path):
    path, ui, backup = _setup(tmp_path)
    s1 = _script(tmp_path / "tools", "one.py")
    s2 = _script(tmp_path / "tools", "two.py")
    j1 = add_job(load_config(path), s1, "One", "", MONTHLY, backup)
    j2 = add_job(load_config(path), s2, "Two", "",
                 Schedule("business_day", n=2, times=("08:00",)), backup)
    j3 = add_job(load_config(path), s2, "Two again", "", WEEKLY, backup)
    j4 = add_job(load_config(path), s1, "Manual", "", MANUAL, backup)
    cfg = load_config(path)
    assert [j.id for j in cfg.jobs] == ["one", "two", "two_2", "one_2"]
    assert [cfg.job(j).period for j in (j1, j2, j3, j4)] == [
        "month", "month", "day", "day"]


def test_update_schedule_also_sets_period(tmp_path):
    path, ui, backup = _setup(tmp_path)
    script = _script(tmp_path / "tools", "x.py")
    jid = add_job(load_config(path), script, "X", "--a", MANUAL, backup)
    update_schedule(load_config(path), jid, MONTHLY, backup)
    job = load_config(path).job(jid)
    assert job.period == "month" and job.schedule == MONTHLY
    assert page_job(job) == PageJob(jid, "X", script, "--a", MONTHLY)


def test_update_job_keeps_id(tmp_path):
    path, ui, backup = _setup(tmp_path)
    old = _script(tmp_path / "tools", "old.py")
    new = _script(tmp_path / "other", "new.py")
    jid = add_job(load_config(path), old, "Old", "", MANUAL, backup)
    update_job(load_config(path), jid, new, "New", "-v", WEEKLY, backup)
    cfg = load_config(path)
    assert [j.id for j in cfg.jobs] == ["old"]
    assert page_job(cfg.job(jid)) == PageJob(jid, "New", new, "-v", WEEKLY)


def test_update_job_validates(tmp_path):
    path, ui, backup = _setup(tmp_path)
    jid = add_job(load_config(path), _script(tmp_path / "t", "x.py"), "X",
                  "", MANUAL, backup)
    with pytest.raises(ConfigError, match="arguments"):
        update_job(load_config(path), jid, _script(tmp_path / "t", "x.py"),
                   "X", "a & b", MANUAL, backup)


def test_ids_unique_across_both_files(tmp_path):
    path, ui, backup = _setup(tmp_path, MAIN_JOB)
    jid = add_job(load_config(path), _script(tmp_path / "t", "a.py"), "A",
                  "", MANUAL, backup)
    assert jid == "a_2"
    assert [j.id for j in load_config(path).jobs] == ["a", "a_2"]


def test_delete_keeps_backup(tmp_path):
    path, ui, backup = _setup(tmp_path)
    keep = add_job(load_config(path), _script(tmp_path / "t", "keep.py"),
                   "Keep", "", MANUAL, backup)
    gone = add_job(load_config(path), _script(tmp_path / "t", "gone.py"),
                   "Gone", "", MANUAL, backup)
    before = ui.read_bytes()
    assert len(_backups(backup)) == 1  # first add had nothing to copy
    delete_job(load_config(path), gone, backup)
    cfg = load_config(path)
    assert [j.id for j in cfg.jobs] == [keep]
    assert "gone" not in ui.read_text(encoding="utf-8")
    backups = _backups(backup)
    assert len(backups) == 2
    assert before in {p.read_bytes() for p in backups}


def test_delete_last_job_leaves_empty_file(tmp_path):
    path, ui, backup = _setup(tmp_path)
    jid = add_job(load_config(path), _script(tmp_path / "t", "x.py"), "X",
                  "", MANUAL, backup)
    delete_job(load_config(path), jid, backup)
    cfg = load_config(path)
    assert cfg.jobs == () and cfg.ui_error is None
    assert ui.exists()


def test_refuses_writes_while_ui_file_broken(tmp_path):
    path, ui, backup = _setup(tmp_path, MAIN_JOB)
    ui.write_text("[[job]]\nid = ", encoding="utf-8")
    cfg = load_config(path)
    script = _script(tmp_path / "t", "x.py")
    calls = [
        lambda: add_job(cfg, script, "X", "", MANUAL, backup),
        lambda: update_job(cfg, "x", script, "X", "", MANUAL, backup),
        lambda: update_schedule(cfg, "x", MANUAL, backup),
        lambda: delete_job(cfg, "x", backup),
    ]
    for call in calls:
        with pytest.raises(ConfigError, match="fix jobs.ui.toml first: "):
            call()
    assert ui.read_text(encoding="utf-8") == "[[job]]\nid = "
    assert _backups(backup) == []


def test_refuses_jobs_toml_job(tmp_path):
    path, ui, backup = _setup(tmp_path, MAIN_JOB)
    cfg = load_config(path)
    script = _script(tmp_path / "t", "x.py")
    calls = [
        lambda: update_job(cfg, "a", script, "X", "", MANUAL, backup),
        lambda: update_schedule(cfg, "a", MANUAL, backup),
        lambda: delete_job(cfg, "a", backup),
    ]
    for call in calls:
        with pytest.raises(ConfigError,
                           match="job 'a' is defined in jobs.toml"):
            call()
    assert not ui.exists()


def test_unknown_id_is_key_error(tmp_path):
    path, ui, backup = _setup(tmp_path, MAIN_JOB)
    cfg = load_config(path)
    script = _script(tmp_path / "t", "x.py")
    with pytest.raises(KeyError):
        update_job(cfg, "nope", script, "X", "", MANUAL, backup)
    with pytest.raises(KeyError):
        update_schedule(cfg, "nope", MANUAL, backup)
    with pytest.raises(KeyError):
        delete_job(cfg, "nope", backup)


def test_failed_validation_leaves_file_untouched(tmp_path, monkeypatch):
    path, ui, backup = _setup(tmp_path)
    script = _script(tmp_path / "t", "x.py")
    jid = add_job(load_config(path), script, "X", "", MANUAL, backup)
    before = ui.read_bytes()

    bad_schedule = Schedule("day", n=40, times=("09:00",))
    with pytest.raises(ConfigError, match="not saved"):
        update_schedule(load_config(path), jid, bad_schedule, backup)

    from control_center import ui_jobs
    monkeypatch.setattr(ui_jobs, "render", lambda jobs, projects: "x = ")
    with pytest.raises(ConfigError, match="not saved"):
        add_job(load_config(path), script, "Y", "", MANUAL, backup)

    assert ui.read_bytes() == before
    assert sorted(p.name for p in ui.parent.iterdir()) == [
        "jobs.toml", UI_JOBS_FILE]  # no temp file left
    assert _backups(backup) == []  # nothing replaced, nothing backed up


def test_backups_capped_at_20(tmp_path):
    path, ui, backup = _setup(tmp_path)
    script = _script(tmp_path / "t", "x.py")
    jid = add_job(load_config(path), script, "X 0", "", MANUAL, backup)
    for i in range(1, 26):
        before = ui.read_bytes()
        update_job(load_config(path), jid, script, f"X {i}", "", MANUAL,
                   backup)
    backups = list(backup.iterdir())
    assert len(backups) == 20
    contents = {p.read_bytes() for p in backups}
    assert before in contents  # the newest copy is kept
    assert b"'X 0'" not in b"".join(contents)  # the oldest went


def test_listing_works_when_script_missing(tmp_path):
    path, ui, backup = _setup(tmp_path)
    script = _script(tmp_path / "t", "x.py")
    jid = add_job(load_config(path), script, "X", "--a", WEEKLY, backup)
    os.remove(script)
    cfg = load_config(path)
    assert cfg.ui_error is None
    assert page_job(cfg.job(jid)) == PageJob(jid, "X", script, "--a",
                                             WEEKLY)
    update_schedule(cfg, jid, MANUAL, backup)  # schedule edit still works
    assert load_config(path).job(jid).schedule == MANUAL


def test_page_job_rejects_foreign_command(tmp_path):
    path, ui, backup = _setup(tmp_path, MAIN_JOB)
    with pytest.raises(ConfigError, match="job 'a'"):
        page_job(load_config(path).job("a"))


@pytest.mark.parametrize("bad", ["a\x01b", "a\x1fb", "a\x7fb", "a\x00b"])
def test_validate_rejects_control_characters(tmp_path, bad):
    script = _script(tmp_path, "x.py")
    with pytest.raises(ConfigError, match="control character"):
        validate(script, bad, "")
    with pytest.raises(ConfigError, match="control character"):
        validate(script, "Name", bad)


def test_validate_allows_tab(tmp_path):
    validate(_script(tmp_path, "x.py"), "A\tB", "--a\tb")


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
    from control_center import ui_jobs
    monkeypatch.setattr(ui_jobs, "os",
                        types.SimpleNamespace(path=ntpath, sep="\\"))
    assert ui_jobs._with_placeholder(path, projects) == expected


def test_conflicts_are_ui_file_conflicts(tmp_path):
    path, ui, backup = _setup(tmp_path, MAIN_JOB)
    cfg = load_config(path)
    with pytest.raises(UiFileConflict):
        delete_job(cfg, "a", backup)
    with pytest.raises(UiFileConflict):
        page_job(cfg.job("a"))
    ui.write_text("[[job]]\nid = ", encoding="utf-8")
    with pytest.raises(UiFileConflict):
        add_job(load_config(path), _script(tmp_path / "t", "x.py"), "X", "",
                MANUAL, backup)


# ------------------------------------------------ several scripts in one job

def test_sequence_roundtrip_and_layout(tmp_path):
    path, ui, backup = _setup(tmp_path)
    a = _script(tmp_path / "cc" / "one", "01_export.py")
    b = _script(tmp_path / "cc" / "two", "02_clean.py")
    c = _script(tmp_path / "elsewhere", "03_publish.py")
    jid = add_job(load_config(path), a, "Month end", "--full", WEEKLY, backup,
                  more=(Script(b), Script(c, "--to prod")), pause_seconds=10)
    assert jid == "01_export"

    cfg = load_config(path)
    job = cfg.job(jid)
    assert cfg.ui_error is None
    assert [s.name for s in job.steps] == [
        "Run 01_export.py", "Run 02_clean.py", "Run 03_publish.py"]
    # every script runs in its own folder
    assert [str(s.cwd) for s in job.steps] == [
        os.path.dirname(a), os.path.dirname(b), os.path.dirname(c)]
    assert job.pause_seconds == 10
    pj = page_job(job)
    assert pj == PageJob(jid, "Month end", a, "--full", WEEKLY,
                         (Script(b), Script(c, "--to prod")), 10)
    assert pj.scripts == (Script(a, "--full"), Script(b), Script(c, "--to prod"))

    text = ui.read_text(encoding="utf-8")
    sep = os.sep
    assert "pause_seconds = 10\n" in text
    assert (f"  {{ name = 'Run 02_clean.py', cmd = 'python "
            f"\"{{projects}}{sep}two{sep}02_clean.py\"', "
            f"cwd = '{{projects}}{sep}two' }},\n") in text


def test_one_script_job_is_written_as_before(tmp_path):
    job = PageJob("x", "X", str(tmp_path / "p" / "x.py"), "", MANUAL,
                  pause_seconds=10)
    text = render([job], str(tmp_path / "p"))
    assert "pause_seconds" not in text and "cwd = " not in text.split("steps")[1]


def test_sequence_reorder_through_update(tmp_path):
    path, _, backup = _setup(tmp_path)
    a = _script(tmp_path / "t", "a.py")
    b = _script(tmp_path / "t", "b.py")
    jid = add_job(load_config(path), a, "Seq", "", MANUAL, backup,
                  more=(Script(b),), pause_seconds=5)
    update_job(load_config(path), jid, b, "Seq", "", MANUAL, backup,
               more=(Script(a, "-v"),), pause_seconds=0)
    job = load_config(path).job(jid)
    assert [s.name for s in job.steps] == ["Run b.py", "Run a.py"]
    assert job.pause_seconds == 0
    assert page_job(job).scripts == (Script(b), Script(a, "-v"))


def test_same_file_name_twice_gets_distinct_step_names(tmp_path):
    path, _, backup = _setup(tmp_path)
    a = _script(tmp_path / "one", "load.py")
    b = _script(tmp_path / "two", "load.py")
    jid = add_job(load_config(path), a, "Twice", "", MANUAL, backup,
                  more=(Script(b), Script(a, "--again")))
    assert [s.name for s in load_config(path).job(jid).steps] == [
        "Run load.py", "Run load.py (2)", "Run load.py (3)"]


def test_sequence_validates_every_script_and_the_pause(tmp_path):
    path, ui, backup = _setup(tmp_path)
    a = _script(tmp_path / "t", "a.py")
    cfg = load_config(path)
    with pytest.raises(ConfigError, match="script not found"):
        add_job(cfg, a, "S", "", MANUAL, backup,
                more=(Script(str(tmp_path / "t" / "gone.py")),))
    with pytest.raises(ConfigError, match="arguments must not contain"):
        add_job(cfg, a, "S", "", MANUAL, backup, more=(Script(a, "a & b"),))
    for bad in (-1, 3601, 2.5, True):
        with pytest.raises(ConfigError, match="wait between scripts"):
            add_job(cfg, a, "S", "", MANUAL, backup, more=(Script(a),),
                    pause_seconds=bad)
    with pytest.raises(ConfigError, match="at most 20 scripts"):
        add_job(cfg, a, "S", "", MANUAL, backup,
                more=tuple(Script(a) for _ in range(20)))
    assert not ui.exists()


def test_update_schedule_keeps_the_scripts_and_the_pause(tmp_path):
    path, _, backup = _setup(tmp_path)
    a = _script(tmp_path / "t", "a.py")
    b = _script(tmp_path / "t", "b.py")
    jid = add_job(load_config(path), a, "Seq", "", MANUAL, backup,
                  more=(Script(b, "-x"),), pause_seconds=7)
    update_schedule(load_config(path), jid, WEEKLY, backup)
    pj = page_job(load_config(path).job(jid))
    assert pj.schedule == WEEKLY and pj.more == (Script(b, "-x"),)
    assert pj.pause_seconds == 7
