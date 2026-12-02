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
    for a in ["checks", "period", "folders", "settings", "outputs"]:
        assert f'/guide#{a}' in html
    assert html.count('class="guide-link"') + html.count('"guide-link"') >= 5


# ---------------------------------------------------------------- outputs

def _function_body(html: str, name: str) -> str:
    start = html.index(f"function {name}(")
    return html[start:html.index("\n  }\n", start)]


def test_page_has_outputs_section_and_delivery_dialog():
    html = PAGE.read_text(encoding="ascii")
    assert '<div id="outputs" class="part"' in html
    assert '<h3 class="ds-h3">Outputs</h3>' in html
    assert '<dialog id="output-dialog"' in html
    # the endpoints of the section and the dialog
    for marker in ['"/outputs"', '"/outputs/preview"', '"/deliver"',
                   "/api/pick-folder", "/api/config/jobs/"]:
        assert marker in html


def test_page_uses_the_exact_output_copy():
    html = PAGE.read_text(encoding="ascii")
    for label in ["Outputs", "Deliver to", "Versions", "Newest only",
                  "Keep history", "Subfolder", "Date", "Run date",
                  "Date from source folder", "How", "Copy",
                  "Add folder to watch", "Deliver again"]:
        assert f">{label}<" in html or f'"{label}"' in html, label
    for text in [
        "Run the job once to see what it produces.",
        "From the next run, the script writes here directly; the files "
        "will no longer appear in ",
        "If a later step of this job reads these files from the old place, "
        "choose Copy.",
        "A later step reads from here, so this output is copied.",
        "setting had no effect - copied instead",
        '"Succeeded - "', '" not delivered"',
        '"Written by the latest run ("',
        '" files move too:"', '"This replaces the check: "',
        '"written out in "', '", line "',
    ]:
        assert text in html, text


def test_page_offers_the_subfolder_presets_and_statuses():
    html = PAGE.read_text(encoding="ascii")
    for preset in ['["Year_Month", "{YYYY}_{MM}"]', '["Date", "{YYYY}-{MM}-{DD}"]',
                   '["Date and time", "{YYYY}-{MM}-{DD}_{hhmm}"]',
                   '["Year", "{YYYY}"]']:
        assert preset in html, preset
    for status in ["delivered", "not_produced", "failed", "copied_instead"]:
        assert f'"{status}"' in html, status


def test_edit_job_keeps_outputs_and_watch():
    # jobFromForm builds the job from the form; without carrying these over
    # every Edit job save would drop the job's output rules.
    html = PAGE.read_text(encoding="ascii")
    body = _function_body(html, "jobFromForm")
    assert "raw.outputs" in body and "raw.watch" in body
    assert "raw: raw" in _function_body(html, "fillEditor")


def test_saving_a_setting_rule_replaces_its_post_checks():
    html = PAGE.read_text(encoding="ascii")
    body = _function_body(html, "saveOutput")
    assert "replaces_post" in body
    assert "required = true" in body
    assert "generalized" in body  # the source is saved with <date>


def test_undelivered_outputs_are_cued_on_board_and_panel():
    html = PAGE.read_text(encoding="ascii")
    body = _function_body(html, "undeliveredText")
    assert 'n === 1 ? "output" : "outputs"' in body
    assert html.count("undeliveredText(") >= 3  # definition, board, panel


def test_test_install_run_names_the_delivery_targets():
    html = PAGE.read_text(encoding="ascii")
    body = _function_body(html, "runJob")
    assert "TEST_RUN_TEXT" in body
    assert '" Outputs are delivered to: "' in body
    assert '.join(", ") + "."' in body


def test_page_adds_no_colour_literal():
    # Colours come from the design-system tokens; the only literals are the
    # favicon's canvas fills and the dialog and toast shadows.
    import re
    html = PAGE.read_text(encoding="ascii")
    found = set(re.findall(
        r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)|hsla?\([^)]*\)", html))
    assert found <= {"#404040", "#8E8D83", "#E60000", "#FFFFFF",
                     "rgba(0, 0, 0, 0.2)", "rgba(0, 0, 0, 0.22)",
                     "rgba(64, 64, 64, 0.4)"}


def test_setting_levels_reach_down_to_the_outputs_own_folder():
    # every folder from the output's own folder up, not only the proposal
    # and the folders above it
    html = PAGE.read_text(encoding="ascii")
    body = _function_body(html, "settingLevels")
    assert "folderLevels(" in body and '"<date>"' in body
    load = _function_body(html, "loadOutputPreview")
    assert "settingLevels(" in load
    assert "folderLevels(p.setting_folder)" not in load
    # a rule without a delivery folder yet is previewed without one
    assert 'rule.deliver_to = "."' not in load


def test_how_lists_folder_settings_and_warns_for_the_rest():
    html = PAGE.read_text(encoding="ascii")
    assert '"Show all settings"' in html or ">Show all settings<" in html
    assert ("This setting does not look like a folder. Choosing it replaces "
            "its value with the delivery folder for every step.") in html
    body = _function_body(html, "openOutput")
    assert "folder_like" in body


def test_forced_copy_names_the_setting_passed_over():
    html = PAGE.read_text(encoding="ascii")
    assert "skipped_setting" in _function_body(html, "loadOutputPreview")
    assert '" (setting: "' in _function_body(html, "renderOutputPreview")


def test_page_builds_no_selector_from_a_server_value():
    html = PAGE.read_text(encoding="ascii")
    assert "option[value=\"' +" not in html
    assert "hasOption(" in _function_body(html, "loadOutputPreview")


def test_dialog_saves_placeholders_and_compares_expanded_paths():
    # generalized and setting_folder come back as jobs.toml holds them
    # ({projects}\...); the page compares paths with the expanded ones
    html = PAGE.read_text(encoding="ascii")
    save = _function_body(html, "saveOutput")
    assert "p.generalized" in save and "p.setting_folder" in save
    render = _function_body(html, "renderOutputPreview")
    assert "p.setting_folder_path" in render and "p.source_path" in render
    assert "data.written" in _function_body(html, "pickOutputFolder")


def test_setting_folder_line_reads_as_a_sentence():
    html = PAGE.read_text(encoding="ascii")
    assert '"currently points to", pick]' in html
    assert 'pick, "today"]' not in html


def test_shown_run_reloads_after_deliver_again():
    html = PAGE.read_text(encoding="ascii")
    assert "|| deliveriesChanged(job, state.run)" in html
