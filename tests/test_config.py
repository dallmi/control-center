from datetime import date
from pathlib import Path

import pytest

from control_center.config import (
    Check, ConfigError, Schedule, format_schedule, load_config,
    PAGE_HEADER, is_page_owned, parse_schedule, save_schedule,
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


def test_save_schedule_writes_weekdays(tmp_path):
    jobs = (
        "[[job]]\n"
        "id = 'j'\n"
        "name = 'J'\n"
        "cwd = '{projects}\\j'\n"
        "period = 'day'\n"
        "schedule = 'manual'\n"
        "steps = [ { name = 'S', cmd = 'a.ps1' } ]\n"
    )
    p = write_config(tmp_path, jobs)
    new = Schedule("weekdays", times=("09:00",), weekdays=("tue", "thu"))
    save_schedule(p, "j", new)
    assert load_config(p, env=ENV).job("j").schedule == new


def test_save_schedule_roundtrip(tmp_path):
    jobs = (
        "# top comment\n"
        "[[job]]\n"
        "id = 'other'\n"
        "name = 'Other'\n"
        "cwd = '{projects}\\o'\n"
        "period = 'day'\n"
        "schedule = 'manual'   \n"
        "steps = [ { name = 'S', cmd = 'a.ps1' } ]\n"
        "\n"
        "[[job]]\n"
        "id = 'geduld'\n"
        "name = 'GEDULD'\n"
        "# keep this comment\n"
        "cwd = '{projects}\\g'\n"
        "period = 'month'\n"
        "  schedule = { days = 'business', times = ['18:00'] }\n"
        "steps = [\n"
        "  { name = 'S', cmd = 'a.ps1' },\n"
        "]\n"
        "# tail comment\n"
    )
    p = write_config(tmp_path, jobs)
    before = p.read_text().splitlines()
    new = Schedule("days", "daily", None, ("06:00",))
    save_schedule(p, "geduld", new)
    assert load_config(p, env=ENV).job("geduld").schedule == new
    assert load_config(p, env=ENV).job("other").schedule == Schedule("manual")
    after = p.read_text().splitlines()
    assert len(after) == len(before)
    changed = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
    assert len(changed) == 1
    assert "geduld" not in after[changed[0]]
    assert after[changed[0]].lstrip().startswith("schedule")
    assert "# keep this comment" in after


def test_save_schedule_inserts_when_missing(tmp_path):
    jobs = job_block(schedule=None)
    p = write_config(tmp_path, jobs)
    before = p.read_text().splitlines()
    save_schedule(p, "j1", Schedule("day", None, 2, ("08:00",)))
    after = p.read_text().splitlines()
    assert len(after) == len(before) + 1
    assert load_config(p, env=ENV).job("j1").schedule == Schedule(
        "day", None, 2, ("08:00",))
    idx = after.index("id = 'j1'")
    assert after[idx + 1].startswith("schedule")


def test_save_schedule_unknown_job_or_invalid(tmp_path):
    p = write_config(tmp_path, job_block())
    with pytest.raises(ConfigError):
        save_schedule(p, "zzz", Schedule("manual"))
    with pytest.raises(ConfigError):
        save_schedule(p, "j1", Schedule("days", "weekly", None, ("07:00",)))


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


def test_save_schedule_invalid_result_leaves_file_untouched(tmp_path):
    # Valid TOML, but the schedule spans lines: rewriting only the first
    # line would leave a dangling fragment and break the file.
    jobs = job_block(
        schedule="{ days = 'business', times = [\n  '07:30',\n] }")
    p = write_config(tmp_path, jobs)
    assert load_config(p, env=ENV).job("j1").schedule.times == ("07:30",)
    before = p.read_bytes()
    with pytest.raises(ConfigError) as exc:
        save_schedule(p, "j1", Schedule("manual"))
    assert "jobs.toml" in str(exc.value)
    assert p.read_bytes() == before
    assert sorted(x.name for x in tmp_path.iterdir()) == ["jobs.toml"]


def test_save_schedule_retries_replace(tmp_path, monkeypatch):
    from control_center import config, state
    p = write_config(tmp_path, job_block())
    real = state.os.replace
    calls = []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError(13, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(state.os, "replace", flaky)
    monkeypatch.setattr(state, "REPLACE_RETRY_DELAY", 0)
    save_schedule(p, "j1", Schedule("day", None, 2, ("08:00",)))
    assert len(calls) == 3
    assert load_config(p, env=ENV).job("j1").schedule.n == 2
    assert sorted(x.name for x in tmp_path.iterdir()) == ["jobs.toml"]


def test_save_schedule_keeps_bom_and_crlf(tmp_path):
    p = write_config(tmp_path, job_block())
    p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes().replace(b"\n", b"\r\n"))
    save_schedule(p, "j1", Schedule("day", None, 2, ("08:00",)))
    data = p.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf[settings]")
    assert b"schedule = { day = 2, times = ['08:00'] }\r\n" in data
    assert data.count(b"\n") == data.count(b"\r\n")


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
