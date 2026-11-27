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
                   'id="add-job"', 'id="jobform"', 'id="j-pick"', 'id="d-edit-job"',
                   'id="d-delete-job"', "/api/pick-file", "/api/ui-jobs", "ui_error",
                   "addBlocked"]:
        assert marker in html


def test_page_shows_next_run_column_with_weekday_date_and_time():
    html = PAGE.read_text(encoding="ascii")
    assert "<th>Next run</th>" in html
    assert "job.next_attempt" in html
    assert "function stamp(" in html  # "Mon 30.11. 07:30" for last and next run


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
