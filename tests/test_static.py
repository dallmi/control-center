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
