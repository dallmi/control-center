"""The page and the vendored design-system CSS ship as-is to the work machine."""
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "control_center" / "static"
PAGE = STATIC / "index.html"
CSS = STATIC / "design-system.css"


def test_page_and_css_are_pure_ascii():
    PAGE.read_bytes().decode("ascii")
    CSS.read_bytes().decode("ascii")


def test_page_has_css_marker_and_csrf_header():
    html = PAGE.read_text(encoding="ascii")
    assert "/*__DS_CSS__*/" in html
    assert "X-Control-Center" in html


def test_page_loads_nothing_from_the_network():
    html = PAGE.read_text(encoding="ascii")
    assert "http://" not in html
    assert "https://" not in html


def test_vendored_css_defines_tokens_and_table():
    css = CSS.read_text(encoding="ascii")
    assert "--grey-1" in css
    assert ".ds-table" in css


def test_page_shows_last_check_line():
    html = PAGE.read_text(encoding="ascii")
    assert "job.last_check" in html
    assert "no new data" in html


def test_page_has_picker_and_job_form():
    html = PAGE.read_text(encoding="ascii")
    for marker in ['id="s-wd-mon"', 'id="s-wd-sun"', 'type="time"', 'id="s-time-add"',
                   'id="add-job"', 'id="jobform"', 'id="d-edit-job"',
                   'id="d-delete-job"', "/api/pick-file", "ui_error",
                   "addBlocked"]:
        assert marker in html


def test_page_shows_next_run_column_with_weekday_date_and_time():
    html = PAGE.read_text(encoding="ascii")
    assert '<div class="head-next">Next run</div>' in html
    assert "job.next_attempt" in html
    assert "function stamp(" in html  # "Mon 30.11. 07:30" for last and next run


def test_page_draws_the_board_from_the_listing():
    html = PAGE.read_text(encoding="ascii")
    # lanes: past runs and the attempts ahead, per job, in three ranges
    for marker in ["job.recent", "job.upcoming", "res.data.holidays",
                   'data-mode="day"', 'data-mode="week"', 'data-mode="month"',
                   'id="axis"', 'id="job-rows"', 'id="activity-rows"']:
        assert marker in html


def test_page_has_dialogs_preview_and_queue():
    html = PAGE.read_text(encoding="ascii")
    for marker in ['<dialog id="sched-dialog"', '<dialog id="job-dialog"',
                   '<dialog id="confirm-dialog"', '<dialog id="help-dialog"',
                   "/api/schedule/preview", 'id="s-preview"',
                   'id="run-waiting"', 'id="queue"', 'id="toasts"']:
        assert marker in html
    # the browser's own confirm box is gone
    assert "window.confirm" not in html


def test_page_builds_no_markup_from_data():
    # Job names, log lines and reasons reach the page as text nodes only;
    # innerHTML is used once, for the built-in icons.
    html = PAGE.read_text(encoding="ascii")
    assert html.count("innerHTML") == 1
    assert "insertAdjacentHTML" not in html and "document.write" not in html


def test_page_declares_each_top_level_name_once():
    # A second `var X` in the same scope silently replaces the first.
    import re
    html = PAGE.read_text(encoding="ascii")
    names = re.findall(r"^  (?:var|function) ([A-Za-z_$][\w$]*)", html, re.M)
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert dupes == []


def test_page_shows_typical_durations():
    html = PAGE.read_text(encoding="ascii")
    assert 'id="durations"' in html
    assert "Typical duration" in html
    assert "data.durations" in html


def test_page_has_script_sequences_and_argument_forms():
    html = PAGE.read_text(encoding="ascii")
    for marker in ['id="j-steps"', 'id="j-pause"', "/api/pick-file?multiple=1",
                   "/api/script-options", "pause_seconds",
                   "function dragScript(", "function readArgs(",
                   "function writeArgs("]:
        assert marker in html


def test_save_buttons_say_that_they_are_saving_and_errors_scroll_into_view():
    html = PAGE.read_text(encoding="ascii")
    assert html.count('setLabel(button, "Saving...")') == 1
    assert "function busy(" in html
    assert '<span class="lbl">Save job</span>' in html
    assert '<span class="lbl">Save schedule</span>' in html
    assert "scrollIntoView" in html


def test_page_previews_the_configured_steps():
    html = PAGE.read_text(encoding="ascii")
    for marker in ['id="plan-view"', "job.steps", "job.steps_changed",
                   "function renderPlan("]:
        assert marker in html


def test_page_has_general_job_editor():
    html = PAGE.read_text(encoding="ascii")
    for marker in ['id="j-steps"', 'id="j-pre"', 'id="j-post"', 'id="j-notes"',
                   'id="j-period"', 'id="j-cwd-pick"', 'id="add-any-job"',
                   "/api/config", "function splitCommand(", "function jobFromForm("]:
        assert marker in html
    assert "/api/ui-jobs" not in html and "added in page" not in html


def test_page_has_settings_period_and_test_cues():
    html = PAGE.read_text(encoding="ascii")
    for marker in ['id="settings-dialog"', 'id="s-period"', 'id="test-mark"',
                   'id="conversion-note"', "test_install",
                   "This runs the real commands against the real project folders."]:
        assert marker in html


def test_page_keeps_shell_chains_as_text_and_follows_folder_changes():
    html = PAGE.read_text(encoding="ascii")
    # a line with &, |, < or > outside quotes never becomes option controls
    assert "function chainsCommands(" in html
    assert "chainsCommands(item.args)" in html
    # writeArgs before the options are read changes nothing
    assert "if (!item.options) { return; }" in html
    # both job-folder handlers redraw the argument controls at once
    assert html.count("item.options = null; loadOptions(item); renderArgs(item);") == 3


def test_page_follow_up_spans_lines():
    html = PAGE.read_text(encoding="ascii")
    assert '<textarea id="j-follow"' in html
    assert '<input id="j-follow"' not in html
    assert ".note.follow { white-space: pre-line; }" in html


def test_page_says_a_test_install_schedules_nothing():
    html = PAGE.read_text(encoding="ascii")
    assert '"test install: not scheduled"' in html
    assert html.count("scheduledText(") == 3  # definition, schedule, job save
    assert "nextRunText(job, next)" in html
    assert "A test install has no Task Scheduler task to remove." in html
    assert "conv.logged" in html


def test_page_never_sends_jobs_to_the_file():
    html = PAGE.read_text(encoding="ascii")
    assert "define jobs in jobs.toml" not in html
    assert "or Add job for any other command" in html


def test_page_links_to_the_guide():
    html = PAGE.read_text(encoding="ascii")
    assert 'id="guide-open"' in html and 'href="/guide"' in html
    for a in ["checks", "period", "folders", "settings"]:
        assert f'/guide#{a}' in html
    assert html.count('class="guide-link"') + html.count('"guide-link"') >= 5
