import dataclasses
from datetime import date
from pathlib import Path

import pytest

from control_center.config import (
    Check, ConfigError, Schedule, format_schedule, load_config,
    PAGE_HEADER, is_absolute_text, is_page_owned, load_output_rule,
    parse_schedule,
)
from tests.fakes import write_config

ROOT = Path(__file__).resolve().parent.parent

THREE_JOBS = """
[[job]]
id = 'cplan'
name = 'CPLAN daily'
group = 'cplan'
cwd = '{projects}\\cplan'
period = 'day'
schedule = { days = 'business', times = ['07:30', '09:00', '11:00'] }
vars = { CPLAN_PYTHON = '{conda_python}', CACHE = '%LOCALAPPDATA%\\cc' }
steps = [
  { name = 'Check', cmd = 'check.ps1', expect_output = 'RESULT: ok' },
  { name = 'Refresh', cmd = '{conda_python} refresh.py' },
]
pre = [
  { check = 'new_file', glob = '{onedrive}\\In\\*.csv', kind = 'input' },
  { check = 'http_reachable', url = 'https://example.org/api' },
]
post = [ { check = 'modified', glob = 'out\\x.html' } ]
follow_up = 'Paste again.'

[[job]]
id = 'brightcove'
name = 'Brightcove monthly'
cwd = '{projects}\\bc'
period = 'month'
schedule = { business_day = 1, times = ['18:00'] }
remind_from_day = 5
steps = [ { name = 'One', cmd = 'python one.py' } ]

[[job]]
id = 'stop'
name = 'Stop'
cwd = '{projects}\\cplan'
period = 'day'
schedule = 'manual'
steps = [ { name = 'Stop', cmd = 'stop.ps1' } ]
"""

ENV = {"OneDriveCommercial": "OD", "LOCALAPPDATA": "LA"}


def test_loads_example_shape(tmp_path):
    cfg = load_config(write_config(tmp_path, THREE_JOBS), env=ENV)
    assert cfg.job("cplan").schedule == Schedule(
        "days", "business", None, ("07:30", "09:00", "11:00"))
    assert cfg.job("brightcove").schedule == Schedule(
        "business_day", None, 1, ("18:00",))
    assert cfg.job("stop").schedule == Schedule("manual")
    cplan = cfg.job("cplan")
    assert cplan.group == "cplan"
    assert cplan.pre[0] == Check("new_file", "OD\\In\\*.csv", "input")
    assert cplan.pre[1] == Check("http_reachable", "https://example.org/api")
    assert cplan.steps[0].expect_output == "RESULT: ok"
    assert cfg.job("brightcove").remind_from_day == 5
    assert cfg.job("brightcove").group is None
    assert cfg.settings.port == 8790
    assert cfg.settings.holidays == frozenset()
    with pytest.raises(ConfigError):
        cfg.job("nope")


def test_placeholders_expand(tmp_path):
    cfg = load_config(write_config(tmp_path, THREE_JOBS), env=ENV)
    job = cfg.job("cplan")
    assert job.cwd == Path(str(tmp_path) + "\\cplan")
    py = job.vars["CPLAN_PYTHON"]
    assert py.endswith("python.exe") and "envs" in py
    assert py == str(cfg.settings.conda_python)
    assert job.vars["CACHE"] == "LA\\cc"
    assert job.steps[1].cmd.startswith(py + " ")


def test_unknown_env_name_left_as_is(tmp_path):
    jobs = THREE_JOBS.replace("%LOCALAPPDATA%", "%NOPE%")
    cfg = load_config(write_config(tmp_path, jobs), env=ENV)
    assert cfg.job("cplan").vars["CACHE"] == "%NOPE%\\cc"


def test_onedrive_resolution(tmp_path):
    p = write_config(tmp_path, job_block())
    env = {"OneDriveCommercial": "X", "OneDrive": "Y"}
    assert load_config(p, env=env).settings.onedrive == "X"
    assert load_config(p, env={"OneDrive": "Y"}).settings.onedrive == "Y"
    assert load_config(p, env={}).settings.onedrive == ""


def test_holidays_parsed(tmp_path):
    p = write_config(tmp_path, THREE_JOBS, "holidays = ['2026-12-25']")
    assert load_config(p, env=ENV).settings.holidays == frozenset(
        {date(2026, 12, 25)})


def job_block(**over):
    fields = {
        "id": "'j1'", "name": "'Job'", "cwd": "'{projects}\\x'",
        "period": "'day'", "schedule": "'manual'",
        "steps": "[ { name = 'S', cmd = 'a.ps1' } ]",
    }
    fields.update(over)
    return "[[job]]\n" + "".join(
        f"{k} = {v}\n" for k, v in fields.items() if v is not None)


@pytest.mark.parametrize("jobs, env, needles", [
    ("[[job]\nid = 'j1'", ENV, ["jobs.toml"]),
    (job_block() + job_block(), ENV, ["j1", "id"]),
    (job_block(pre="[ { check = 'bogus', path = 'a' } ]"), ENV,
     ["j1", "check"]),
    (job_block(schedule="{ days = 'business', times = ['7:30'] }"), ENV,
     ["j1", "times"]),
    (job_block(period="'week'"), ENV, ["j1", "period"]),
    (job_block(cwd="'{unknown}\\x'"), ENV, ["j1", "cwd"]),
    (job_block(cwd="'{onedrive}\\x'"), {}, ["j1", "cwd"]),
    (job_block(steps="[ { name = 'S' } ]"), ENV, ["j1", "cmd"]),
    (job_block(pre="[ { check = 'exists' } ]"), ENV, ["j1", "pre"]),
    (job_block(pre="[ { check = 'exists', path = 'a', kind = 'x' } ]"), ENV,
     ["j1", "kind"]),
    (job_block(schedule="{ days = 'business', times = ['25:00'] }"), ENV,
     ["j1", "times"]),
    (job_block(schedule="'weekly'"), ENV, ["j1", "schedule"]),
])
def test_config_errors(tmp_path, jobs, env, needles):
    p = write_config(tmp_path, jobs)
    with pytest.raises(ConfigError) as exc:
        load_config(p, env=env)
    for n in needles:
        assert n in str(exc.value)


def test_missing_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.toml", env=ENV)


def test_parse_and_format_schedule():
    assert parse_schedule("manual", "w") == Schedule("manual")
    s = parse_schedule({"day": 3, "times": ["06:00"]}, "w")
    assert s == Schedule("day", None, 3, ("06:00",))
    assert format_schedule(Schedule("days", "business", None,
                                    ("07:30", "09:00"))) == \
        "{ days = 'business', times = ['07:30', '09:00'] }"
    assert format_schedule(Schedule("manual")) == "'manual'"
    for sched in (s, Schedule("business_day", None, 1, ("18:00",))):
        assert parse_schedule(_toml_value(format_schedule(sched)), "w") == sched


def _toml_value(text):
    import tomllib
    return tomllib.loads("v = " + text)["v"]


def test_weekdays_schedule_parses_canonical_order():
    s = parse_schedule({"weekdays": ["thu", "tue"], "times": ["09:00"]}, "x")
    assert s.kind == "weekdays" and s.weekdays == ("tue", "thu")
    assert format_schedule(s) == "{ weekdays = ['tue', 'thu'], times = ['09:00'] }"


@pytest.mark.parametrize("bad", [[], ["tues"], ["tue", "tue"], "tue", [1]])
def test_weekdays_schedule_rejects(bad):
    with pytest.raises(ConfigError, match="weekdays"):
        parse_schedule({"weekdays": bad, "times": ["09:00"]}, "x")


def test_example_is_page_owned_and_loads():
    text = (ROOT / "jobs.example.toml").read_text(encoding="ascii")
    assert is_page_owned(text)
    assert "\r" not in text
    env = {"OneDrive": "D:\\OneDrive"}
    cfg = load_config(ROOT / "jobs.example.toml", env=env)
    assert len(cfg.jobs) >= 3
    # the page-owned example loads exactly what the hand-written one did
    old = load_config(ROOT / "tests" / "fixtures" / "jobs.old-layout.toml",
                      env=env)
    assert cfg.settings == old.settings
    # ... except the schedules (every example job is manual) and the one
    # check that named a credentials file, replaced by a neutral folder check
    def plain(j):
        pre = tuple(c for c in j.pre if c.check != "exists")
        return dataclasses.replace(j, source="", schedule=Schedule("manual"),
                                   pre=pre)
    assert [plain(j) for j in cfg.jobs] == [plain(j) for j in old.jobs]
    assert all(j.schedule == Schedule("manual") for j in cfg.jobs)
    brightcove = cfg.job("brightcove")
    assert [c.target for c in brightcove.pre if c.check == "exists"] == \
        ["UnifiedPipeline\\scripts"]
    low = text.lower()
    for word in ("secret", "token", "password", "credential", "key"):
        assert word not in low


def test_example_file_parses():
    cfg = load_config(ROOT / "jobs.example.toml",
                      env={"OneDriveCommercial": "O", "LOCALAPPDATA": "L"})
    assert {j.id for j in cfg.jobs} == {
        "cplan", "geduld", "brightcove", "cplan_stop"}
    assert cfg.job("cplan").group == cfg.job("cplan_stop").group == "cplan"
    assert cfg.job("geduld").remind_from_day == 5
    assert cfg.job("cplan_stop").schedule == Schedule("manual")
    assert len(cfg.job("brightcove").steps) == 5
    assert cfg.job("brightcove").post == (Check(
        "modified",
        "UnifiedPipeline\\output\\parquet\\facts\\*.parquet"),)
    assert cfg.job("geduld").steps[0].cmd.endswith("--rename --no-open")


# ------------------------------------------------ strict loading (final review)

@pytest.mark.parametrize("jobs, settings, needles", [
    (job_block(steps="[ { name = 'S', cmd = 'a', expect_ouput = 'x' } ]"), "",
     ["j1", "expect_ouput"]),
    (job_block(psot="[ { check = 'modified', path = 'a' } ]"), "",
     ["j1", "psot"]),
    (job_block(shedule="'manual'"), "", ["j1", "shedule"]),
    (job_block(pre="[ { check = 'exists', path = 'a', knd = 'input' } ]"), "",
     ["j1", "knd"]),
    (job_block(), "remnd_at = '08:30'", ["settings", "remnd_at"]),
    (job_block(id="'my job'"), "", ["my job", "id"]),
    (job_block(id="'a/b'"), "", ["a/b", "id"]),
    (job_block(pre="[ { check = 'modified', path = 'a' } ]"), "",
     ["j1", "pre", "modified"]),
    (job_block(post="[ { check = 'new_file', glob = '*.csv' } ]"), "",
     ["j1", "post", "new_file"]),
    (job_block(schedule="{ business_day = 20, times = ['18:00'] }"), "",
     ["j1", "business_day", "1..19"]),
])
def test_config_rejects_mistakes(tmp_path, jobs, settings, needles):
    p = write_config(tmp_path, jobs, settings)
    with pytest.raises(ConfigError) as exc:
        load_config(p, env=ENV)
    for n in needles:
        assert n in str(exc.value)


def test_business_day_19_is_valid(tmp_path):
    p = write_config(tmp_path, job_block(
        schedule="{ business_day = 19, times = ['18:00'] }"))
    assert load_config(p, env=ENV).job("j1").schedule.n == 19


@pytest.mark.parametrize("value", ["07:3٠", "07:30\n", "٠٧:30"])
def test_times_need_ascii_digits_and_nothing_else(value):
    with pytest.raises(ConfigError):
        parse_schedule({"days": "daily", "times": [value]}, "w")


def test_job_id_charset_accepted(tmp_path):
    p = write_config(tmp_path, job_block(id="'cplan_stop-2'"))
    assert load_config(p, env=ENV).jobs[0].id == "cplan_stop-2"


def test_non_utf8_file_is_config_error(tmp_path):
    p = write_config(tmp_path, job_block(name="'Grüße'"))
    p.write_bytes(p.read_text(encoding="utf-8").encode("cp1252"))
    with pytest.raises(ConfigError) as exc:
        load_config(p, env=ENV)
    assert "jobs.toml" in str(exc.value)
    assert "save jobs.toml as UTF-8" in str(exc.value)


def test_bom_file_loads(tmp_path):
    p = write_config(tmp_path, job_block(name="'Grüße'"))
    p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
    assert load_config(p, env=ENV).jobs[0].name == "Grüße"


# ------------------------------------------------ name_period (content hashes)

GED_RX = "GEDULD_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})"


def test_name_period_loaded(tmp_path):
    pre = ("[ { check = 'new_file', glob = 'in\\*.xlsx', kind = 'input', "
           f"name_period = '{GED_RX}' }} ]")
    cfg = load_config(write_config(tmp_path, job_block(pre=pre, period="'month'")),
                      env=ENV)
    (chk,) = cfg.job("j1").pre
    assert chk == Check("new_file", "in\\*.xlsx", "input", GED_RX)
    assert chk.name_period == GED_RX
    plain = Check("new_file", "x", "input")
    assert plain.name_period is None


@pytest.mark.parametrize("check, needles", [
    ("{ check = 'new_file', glob = 'a', name_period = 'GEDULD_[0-9]{4}' }",
     ["j1", "name_period", "(?P<y>", "(?P<m>"]),
    ("{ check = 'new_file', glob = 'a', name_period = '(?P<y>[0-9]{4})' }",
     ["j1", "name_period", "(?P<m>"]),
    ("{ check = 'new_file', glob = 'a', name_period = '(?P<y>[0-9]{4}' }",
     ["j1", "name_period", "regular expression"]),
    ("{ check = 'new_file', glob = 'a', name_period = 5 }",
     ["j1", "name_period", "string"]),
    (f"{{ check = 'exists', path = 'a', name_period = '{GED_RX}' }}",
     ["j1", "name_period", "new_file"]),
])
def test_name_period_rejected(tmp_path, check, needles):
    p = write_config(tmp_path, job_block(pre=f"[ {check} ]"))
    with pytest.raises(ConfigError) as exc:
        load_config(p, env=ENV)
    for n in needles:
        assert n in str(exc.value)


def test_example_geduld_has_name_period():
    cfg = load_config(ROOT / "jobs.example.toml",
                      env={"OneDriveCommercial": "O", "LOCALAPPDATA": "L"})
    (chk,) = cfg.job("geduld").pre
    assert chk.check == "new_file" and chk.kind == "input"
    assert chk.name_period == GED_RX


def test_name_period_needs_month_job(tmp_path):
    pre = f"[ {{ check = 'new_file', glob = 'a', name_period = '{GED_RX}' }} ]"
    p = write_config(tmp_path, job_block(pre=pre, period="'day'"))
    with pytest.raises(ConfigError) as exc:
        load_config(p, env=ENV)
    assert "j1" in str(exc.value) and "name_period" in str(exc.value)
    assert "month" in str(exc.value)


# ------------------------------------------------------------ jobs.ui.toml

UI_JOB_A = """
[[job]]
id = 'a'
name = 'A'
cwd = '{projects}'
period = 'day'
steps = [{ name = 'Go', cmd = 'echo a' }]
"""
UI_JOB_PAGE = UI_JOB_A.replace("'a'", "'page'").replace("echo a", "echo p")


def _write_ui(tmp_path, text):
    (tmp_path / "jobs.ui.toml").write_text(text, encoding="utf-8",
                                           newline="\n")


def test_ui_jobs_are_merged(tmp_path):
    _write_ui(tmp_path, UI_JOB_PAGE)
    cfg = load_config(write_config(tmp_path, UI_JOB_A))
    assert [j.id for j in cfg.jobs] == ["a", "page"]
    assert [j.source for j in cfg.jobs] == ["jobs.toml", "jobs.ui.toml"]
    assert cfg.ui_error is None
    assert str(cfg.job("page").cwd) == str(tmp_path)  # {projects} expanded


def test_missing_ui_file_is_fine(tmp_path):
    cfg = load_config(write_config(tmp_path, UI_JOB_A))
    assert cfg.ui_error is None and [j.id for j in cfg.jobs] == ["a"]


@pytest.mark.parametrize("ui_text", [
    "[[job]]\nid = ",
    "[settings]\nport = 1\n",
    "extra = 1\n",
    UI_JOB_A,
    UI_JOB_PAGE + UI_JOB_PAGE,
    "[[job]]\nid = 'x'\n",
])
def test_broken_ui_file_degrades(tmp_path, ui_text):
    _write_ui(tmp_path, ui_text)
    cfg = load_config(write_config(tmp_path, UI_JOB_A))
    assert [j.id for j in cfg.jobs] == ["a"]
    assert cfg.ui_error.startswith("jobs.ui.toml: ")


def test_non_utf8_ui_file_error_names_ui_file_once(tmp_path):
    (tmp_path / "jobs.ui.toml").write_bytes(b"a\xff\xfe = 1\n")
    cfg = load_config(write_config(tmp_path, UI_JOB_A))
    assert [j.id for j in cfg.jobs] == ["a"]
    assert cfg.ui_error == ("jobs.ui.toml: not UTF-8 (byte 1) - "
                            "save jobs.ui.toml as UTF-8")
    assert cfg.ui_error.count("jobs.ui.toml: ") == 1


def test_unknown_job_names_ui_error(tmp_path):
    _write_ui(tmp_path, "[[job]]\nid = ")
    cfg = load_config(write_config(tmp_path, UI_JOB_A))
    with pytest.raises(ConfigError, match="jobs.ui.toml: "):
        cfg.job("page")


def test_broken_main_file_stays_fatal_with_ui_file(tmp_path):
    _write_ui(tmp_path, UI_JOB_PAGE)
    with pytest.raises(ConfigError):
        load_config(write_config(tmp_path, "[[job]]\nid = 'a'\n"))


# ------------------------------------------------ step folders, pause between steps

def test_step_cwd_and_pause_seconds(tmp_path):
    p = write_config(tmp_path, job_block(
        steps="[ { name = 'S', cmd = 'a.py', cwd = '{projects}\\y' },"
              " { name = 'T', cmd = 'b.py' } ]",
        pause_seconds="15"))
    job = load_config(p, env=ENV).job("j1")
    assert str(job.steps[0].cwd) == f"{tmp_path}\\y"
    assert job.steps[1].cwd is None  # runs in the job's folder
    assert job.pause_seconds == 15


def test_pause_seconds_defaults_to_none(tmp_path):
    job = load_config(write_config(tmp_path, job_block()), env=ENV).job("j1")
    assert job.pause_seconds == 0 and job.steps[0].cwd is None


@pytest.mark.parametrize("value", ["-1", "3601", "1.5", "'10'", "true"])
def test_pause_seconds_rejects(tmp_path, value):
    p = write_config(tmp_path, job_block(pause_seconds=value))
    with pytest.raises(ConfigError, match="pause_seconds"):
        load_config(p, env=ENV)


def test_step_cwd_must_be_text_and_expandable(tmp_path):
    for steps in ("[ { name = 'S', cmd = 'a.py', cwd = 5 } ]",
                  "[ { name = 'S', cmd = 'a.py', cwd = '{nope}' } ]"):
        with pytest.raises(ConfigError, match="cwd"):
            load_config(write_config(tmp_path, job_block(steps=steps)),
                        env=ENV)


# ------------------------------------------------- notes, page-owned file

JOB = """
[[job]]
id = 'alpha'
name = 'Alpha'
cwd = '{projects}'
period = 'day'
steps = [{ name = 'Go', cmd = 'echo a' }]
"""
UI_JOB = """
[[job]]
id = 'beta'
name = 'Beta'
cwd = '{projects}'
period = 'day'
steps = [{ name = 'Go', cmd = 'python "D:\\Tools\\b.py"' }]
"""


def test_notes_key_is_accepted_and_ignored(tmp_path):
    write_config(tmp_path, JOB.replace("period", "notes = 'why'\nperiod"))
    cfg = load_config(tmp_path / "jobs.toml")
    assert cfg.jobs[0].id == "alpha"


def test_notes_must_be_a_string(tmp_path):
    write_config(tmp_path, JOB.replace("period", "notes = 5\nperiod"))
    with pytest.raises(ConfigError, match="job 'alpha': notes must be a string"):
        load_config(tmp_path / "jobs.toml")


def test_page_owned_file_ignores_leftover_ui_file(tmp_path):
    p = write_config(tmp_path, JOB)
    p.write_text(PAGE_HEADER + p.read_text(), encoding="utf-8")
    (tmp_path / "jobs.ui.toml").write_text(UI_JOB)
    cfg = load_config(p)
    assert [j.id for j in cfg.jobs] == ["alpha"] and cfg.ui_error is None


def test_hand_written_file_still_reads_ui_file(tmp_path):
    p = write_config(tmp_path, JOB)
    (tmp_path / "jobs.ui.toml").write_text(UI_JOB)
    assert [j.id for j in load_config(p).jobs] == ["alpha", "beta"]


def test_is_page_owned():
    assert is_page_owned("\ufeff" + PAGE_HEADER + "[settings]\n")
    assert not is_page_owned("# my jobs\n" + PAGE_HEADER)


def test_no_old_write_path_is_kept():
    """The page writes jobs.toml through config_doc only."""
    from control_center import config
    for name in ("save_schedule", "_valid_toml", "_SCHED_RE", "_ID_RE",
                 "_HEADER_RE"):
        assert not hasattr(config, name), name


# ---------------------------------------------------------------- outputs

RULE = "source = 'out\\<date>\\a.csv', deliver_to = 'D:\\Team'"


def _outputs(tmp_path, *rules):
    write_config(tmp_path, JOB + "outputs = [" + ", ".join(
        "{ " + r + " }" for r in rules) + "]\n")
    return load_config(tmp_path / "jobs.toml").jobs[0].outputs


def test_output_rule_loads_with_defaults(tmp_path):
    r = _outputs(tmp_path, RULE)[0]
    assert (r.kind, r.versions, r.date, r.shift, r.shift_unit, r.how,
            r.required, r.subfolder, r.setting_folder) == (
        "file", "newest", "run", 0, "month", "copy", False, "", None)
    assert r.source.endswith("out\\<date>\\a.csv")  # <date> kept as is
    assert r.deliver_to == Path("D:\\Team")


def test_subfolder_tokens_are_not_expanded(tmp_path):
    r = _outputs(tmp_path, RULE + ", versions = 'history', "
                 "subfolder = '{YYYY}_{MM}'")[0]
    assert r.subfolder == "{YYYY}_{MM}" and r.versions == "history"


def test_rule_paths_are_expanded(tmp_path):
    r = _outputs(tmp_path, "source = '{projects}\\o.csv', "
                 "deliver_to = '{projects}\\t', how = 'env:OUT_DIR', "
                 "setting_folder = '{projects}\\s'")[0]
    assert r.source.startswith(str(tmp_path))
    assert str(r.deliver_to).startswith(str(tmp_path))
    assert str(r.setting_folder).startswith(str(tmp_path))
    assert r.how == "env:OUT_DIR"


def test_option_how_names_an_existing_step(tmp_path):
    r = _outputs(tmp_path, RULE + ", how = 'option:Go:--out-dir', "
                 "setting_folder = 'D:\\x'")[0]
    assert r.how == "option:Go:--out-dir"


@pytest.mark.parametrize("bad", [
    "versions = 'history'", "subfolder = '{YYYY}\\x'",
    "subfolder = '{projects}'", "subfolder = '..'", "subfolder = 'a?b'",
    "how = 'env:1X'", "how = 'option:Nope:--out', setting_folder = 'D:\\x'",
    "how = 'option:go:--out', setting_folder = 'D:\\x'",
    "how = 'env:OUT_DIR'", "setting_folder = 'D:\\x'",
    "date = 'source', how = 'env:A', setting_folder = 'D:\\x'",
    "shift = 5000", "shift = 'x'", "shift = true", "shift_unit = 'week'",
    "kind = 'dir'", "date = 'later'", "versions = 'all'", "bogus = 1"])
def test_bad_output_rules_are_refused(tmp_path, bad):
    with pytest.raises(ConfigError, match=r"job 'alpha': outputs\[0\]"):
        _outputs(tmp_path, RULE + ", " + bad)


def test_date_from_source_needs_a_date_marker(tmp_path):
    with pytest.raises(ConfigError, match=r"outputs\[0\]"):
        _outputs(tmp_path, "source = 'out\\a.csv', deliver_to = 'D:\\T', "
                 "date = 'source'")
    assert _outputs(tmp_path, RULE + ", date = 'source'")[0].date == "source"


def test_history_with_subfolder_loads(tmp_path):
    assert _outputs(tmp_path, RULE + ", versions = 'history', "
                    "subfolder = '{YYYY}-{MM}-{DD}_{hhmm}'")


def test_two_rules_cannot_share_a_setting(tmp_path):
    a = RULE + ", how = 'env:OUT_DIR', setting_folder = 'D:\\x'"
    with pytest.raises(ConfigError, match=r"outputs\[1\]"):
        _outputs(tmp_path, a, a.replace("a.csv", "b.csv"))
    b = RULE.replace("a.csv", "b.csv") + ", how = 'env:OTHER', " \
        "setting_folder = 'D:\\y'"
    assert len(_outputs(tmp_path, a, b)) == 2
    # copy rules may repeat
    assert len(_outputs(tmp_path, RULE, RULE)) == 2


def test_outputs_must_be_a_list_of_tables(tmp_path):
    write_config(tmp_path, JOB + "outputs = 'x'\n")
    with pytest.raises(ConfigError, match="outputs"):
        load_config(tmp_path / "jobs.toml")


def test_watch_folders_load_expanded(tmp_path):
    write_config(tmp_path, JOB + "watch = ['{projects}\\x', 'D:\\Tools\\out']\n")
    w = load_config(tmp_path / "jobs.toml").jobs[0].watch
    assert w == (Path(str(tmp_path) + "\\x"), Path("D:\\Tools\\out"))


def test_job_without_outputs_has_empty_defaults(tmp_path):
    write_config(tmp_path, JOB)
    j = load_config(tmp_path / "jobs.toml").jobs[0]
    assert j.outputs == () and j.watch == ()


@pytest.mark.parametrize("text, ok", [
    ("D:\\Team", True), ("d:/team", True), ("\\\\server\\share\\x", True),
    ("/srv/team", True), ("output", False), (".", False), ("", False),
    ("D:team", False), ("\\Team", False), ("%OUT%\\x", False),
    ("{projects}\\x", False)])
def test_is_absolute_text_reads_windows_text_anywhere(text, ok):
    assert is_absolute_text(text) is ok


ABS_MSG = ("must be an absolute folder "
           "(a drive letter or \\\\server\\share path)")


@pytest.mark.parametrize("field, rule", [
    ("deliver_to", "source = 'out\\a.csv', deliver_to = 'output'"),
    ("deliver_to", "source = 'out\\a.csv', deliver_to = '%NOT_SET%\\x'"),
    ("setting_folder", RULE + ", how = 'env:OUT_DIR', "
     "setting_folder = 'output'")])
def test_relative_rule_folders_are_refused(tmp_path, field, rule):
    with pytest.raises(ConfigError) as e:
        _outputs(tmp_path, rule)
    assert str(e.value) == f"job 'alpha': outputs[0]: {field} {ABS_MSG}"


@pytest.mark.parametrize("entry", ["out", "", "."])
def test_relative_watch_folders_are_refused(tmp_path, entry):
    write_config(tmp_path, JOB + f"watch = ['D:\\Tools', '{entry}']\n")
    with pytest.raises(ConfigError) as e:
        load_config(tmp_path / "jobs.toml")
    assert str(e.value) == f"job 'alpha': watch[1] {ABS_MSG}"


def test_preview_rule_refuses_a_relative_folder_too():
    with pytest.raises(ConfigError, match="deliver_to must be an absolute"):
        load_output_rule({"source": "D:\\a.csv", "deliver_to": "."},
                         frozenset(), {"projects": "D:\\P"}, {})
