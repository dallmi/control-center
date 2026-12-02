"""The user guide: its images, anchors and the page labels it names."""
import html as htmllib
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "control_center" / "static"
GUIDE = STATIC / "guide.html"
PAGE = STATIC / "index.html"
IMG_DIR = STATIC / "guide" / "img"

CHAPTERS = ["what-it-does", "folders", "add-a-job", "checks", "schedules",
            "running", "failures", "outputs", "setup"]
ANCHORS = CHAPTERS + ["period", "settings"]

# Labels of the page the guide must name in bold, exactly as the page writes them.
LABELS = ["Add job", "Add Python job", "Edit job", "Edit schedule", "Delete job",
          "Settings", "Run", "Guide", "Pick folder", "Change", "Period",
          "Python script", "PowerShell script", "Command",
          "Checks before a run", "Checks after a run", "Name pattern",
          "Folder for this step", "Other arguments", "Save job",
          "Save schedule", "Save settings", "Add time", "Projects folder",
          "Conda root", "Conda environment", "Reminder time", "Holidays",
          "Needs attention", "Overdue", "Waiting for input", "Jump to the error",
          "Typical duration", "Reload", "Cancel run", "Outputs", "Deliver to",
          "Versions", "Newest only", "Keep history", "Subfolder", "Date",
          "Run date", "Date from source folder", "How", "Copy",
          "Add folder to watch", "Deliver again", "Save output"]


def _guide() -> str:
    return GUIDE.read_text(encoding="ascii")


def _bold_texts(html: str) -> list[str]:
    out = []
    for inner in re.findall(r"<b>(.*?)</b>", html, flags=re.S):
        text = htmllib.unescape(re.sub(r"<[^>]+>", "", inner))
        out.append(" ".join(text.split()))
    return out


def test_guide_images_all_referenced_and_present():
    html = _guide()
    srcs = re.findall(r'<img\s[^>]*src="([^"]+)"', html)
    assert srcs, "the guide shows no screenshot"
    for src in srcs:
        assert src.startswith("/guide/img/"), src
    named = {s[len("/guide/img/"):] for s in srcs}
    files = {p.name for p in IMG_DIR.glob("*.png")}
    assert named == files


def test_every_screenshot_has_alt_text_and_caption():
    html = _guide()
    for tag in re.findall(r"<img\s[^>]*>", html):
        alt = re.search(r'alt="([^"]*)"', tag)
        assert alt and alt.group(1).strip(), tag
    assert html.count('<div class="shot">') == html.count('<div class="cap">')


def test_guide_has_all_anchors():
    html = _guide()
    for anchor in ANCHORS:
        assert html.count(f'id="{anchor}"') == 1, anchor


def test_guide_contents_link_every_chapter():
    html = _guide()
    toc = re.search(r'<nav class="toc".*?</nav>', html, flags=re.S)
    assert toc, "no table of contents"
    for anchor in CHAPTERS:
        assert f'href="#{anchor}"' in toc.group(0), anchor


def test_page_context_links_hit_guide_anchors():
    page = PAGE.read_text(encoding="ascii")
    guide = _guide()
    links = set(re.findall(r'/guide#([A-Za-z0-9_-]+)', page))
    assert links, "the page has no context links into the guide"
    for anchor in links:
        assert f'id="{anchor}"' in guide, anchor


def test_guide_is_ascii_offline_and_says_nothing_about_secrets():
    html = GUIDE.read_text(encoding="ascii")
    assert "http://" not in html and "https://" not in html and "data:image" not in html
    assert "data:" not in html and "@import" not in html and "url(" not in html
    low = html.lower()
    for w in ["secret", "password", "credential", "api key", "token"]:
        assert w not in low


def test_guide_keeps_css_marker_and_top_bar():
    html = _guide()
    assert "/*__DS_CSS__*/" in html
    assert 'onclick="window.print()"' in html
    assert ">Print / PDF<" in html
    assert re.search(r'<a [^>]*href="/"[^>]*>Open the Control Center</a>', html)


def test_guide_names_only_ui_labels_that_exist():
    page = PAGE.read_text(encoding="ascii")
    bold = _bold_texts(_guide())
    for label in LABELS:
        assert label in bold, f"the guide does not name {label!r} in bold"
        assert label in page, f"the page has no {label!r}"
    for text in bold:
        assert text in page, f"the guide bolds {text!r}, which the page does not show"


def test_guide_has_no_dev_paths_or_names():
    low = _guide().lower()
    for w in ["/users", "/private", "/tmp", "localhost"]:
        assert w not in low


def test_guide_shows_the_delivery_dialog():
    html = _guide()
    assert "/guide/img/shot-13-outputs.png" in html
    assert (IMG_DIR / "shot-13-outputs.png").is_file()
    chapter = re.search(r'<section class="step" id="outputs">.*?</section>',
                        html, flags=re.S).group(0)
    assert "shot-13-outputs.png" in chapter
    assert "Succeeded - 1 output not delivered" in chapter
