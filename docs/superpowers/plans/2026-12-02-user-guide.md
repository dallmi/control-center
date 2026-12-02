# User guide Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A printable user guide at `/guide` with real (staged) screenshots, opened from a Guide button and from "?" context links in the page, shipped inside the single installer.

**Architecture:** `control_center/static/guide.html` plus PNGs in `control_center/static/guide/img/`, served by the existing server (a bytes reply for images). The installer carries the PNGs as Base64 text. A development-only pipeline stages a fake Control Center folder with Windows-style paths and seeded runs (`scripts/guide_stage.py`, stdlib), captures it with Playwright (`scripts/guide-shots/`), and palette-reduces the PNGs.

**Tech Stack:** Python 3.11+ stdlib (app, staging), vanilla HTML/CSS, Node + Playwright and Pillow on the development Mac only.

**Spec:** `docs/superpowers/specs/2026-12-02-user-guide-design.md`

## Global Constraints

- Branch `user-guide` (based on `page-owned-config`); never commit to `main` or `page-owned-config`; never push unless the owner asks.
- Runtime stdlib only. Every text file under `control_center/` pure ASCII, LF. The installer stays pure ASCII.
- Installer budget, exact: `install_control_center.py` at most 2.5 MB (2_621_440 bytes), enforced by a test.
- Screenshots: `control_center/static/guide/img/shot-NN-slug.png`, at most 1400 px wide and 80 KB each, 10 to 14 files; name pattern exactly `^shot-[0-9]{2}-[a-z0-9-]+\.png$`.
- Chapter anchors, exact: `what-it-does`, `folders`, `add-a-job`, `checks`, `schedules`, `running`, `failures`, `setup`; sub-anchors `period` (in schedules) and `settings` (in setup).
- No secrets content anywhere in the guide or the staged screenshots: the guide text must not contain (case-insensitive) `secret`, `password`, `credential`, `api key`, `token`.
- Screenshots and staged data show only invented jobs and Windows-style paths (`D:\Projects\...`); never `/Users`, `/private`, `/tmp`, a user name or the organisation name.
- `html-guide` pattern and pitfalls from `OS/Arbeit/.claude/skills/html-guide/SKILL.md` and `template.html` (read both): images as separate files (no data URIs), steps not atomic in print, left-aligned column, cover on its own printed page, `print-color-adjust` only on `html`, sticky only in `@media screen`, no grid with break-inside in print. Colours from the vendored design system (white dominates, greys for layout, red/bronze small accents), no webfonts, no emojis, no network loads.
- After any change under `control_center/`, run `python3 scripts/build_installer.py` and commit the installer with the task. Full suite `python3 -m pytest -q` before every commit; the pre-commit hook must pass.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A request for `/guide/img/../index.html`, `/guide/img/x.js` or a name outside the pattern - refused (404), never served from outside `static/guide/img`. (Task 2)
2. A staged screenshot folder whose `jobs.toml`, run records or logs contain a development-machine path (`/Users`, `/private`, `/tmp`) or a secrets-like file name - the staging test fails. (Task 4)
3. A PNG whose bytes change on the way through the installer (Base64 line wrapping, a trailing newline) - the installed file equals the source byte for byte. (Task 1)
4. The guide printed to PDF in Safari and Chrome comes out blank or with images split - manual print check before the last commit. (Task 7)
5. A context link pointing at an anchor that a later guide edit renamed - a test cross-checks every `/guide#...` link in the page against the guide's ids. (Task 6)

---

### Task 1: Installer carries binary files

**Files:**
- Modify: `scripts/installer_lib.py`, `scripts/build_installer.py` (`bundled_files`, `FOOTER`, `HEADER`)
- Test: `tests/test_installer.py`

**Interfaces:**
- Produces: `installer_lib.embed_binary(name: str, data: bytes) -> str` (emits `BINARY[name] = (` + Base64 lines of at most 76 chars as adjacent string literals + `)`); `render_installer(files: dict[str, str], header: str, footer: str, binaries: dict[str, bytes] | None = None) -> str`. Header ends with `FILES = {}` and `BINARY = {}`. `build_installer.bundled_binaries() -> dict[str, bytes]` collects every `*.png` under `control_center/static/` (no dotfiles). The FOOTER writes `BINARY` entries with `base64.b64decode` via `write_bytes`.

- [ ] **Step 1: Write the failing tests**

```python
def test_binary_files_round_trip(tmp_path, monkeypatch):   # a 300-byte PNG-like blob incl. b"\x00\r\n'''\\" in a temp tree -> installed bytes equal
def test_installer_is_ascii_and_within_budget():
    data = (ROOT / "install_control_center.py").read_bytes()
    data.decode("ascii")
    assert len(data) <= 2_621_440
def test_real_pngs_are_bundled():                          # every png under control_center/static is a BINARY key
```

- [ ] **Step 2: Run, expect FAIL** - `python3 -m pytest -q tests/test_installer.py`.
- [ ] **Step 3: Implement** as in Interfaces; the existing round-trip test also covers PNGs (extend `_bundled()` if it lists text files only).
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: the installer carries binary files as Base64`

### Task 2: Serve the guide and its images

**Files:**
- Modify: `control_center/server.py` (`_Reply`, `_dispatch`, `_page`, `_route` GET)
- Create: `control_center/static/guide.html` (a minimal placeholder with the ten anchor ids and the `/*__DS_CSS__*/` marker; Task 6 writes the content)
- Test: `tests/test_server.py`

**Interfaces:**
- Produces: `_Reply(..., data: bytes | None = None)`; `GET /guide` -> `guide.html` with the design-system CSS injected at `CSS_MARKER` (as `_page` does), `text/html; charset=utf-8`; `GET /guide/img/<name>` -> the file bytes, `image/png`, header `Cache-Control: no-cache`, only when `name` fully matches `^shot-[0-9]{2}-[a-z0-9-]+\.png$` and the file exists, else 404. Same Host check as every GET.

- [ ] **Step 1: Write the failing tests**

```python
def test_guide_is_served_with_css(env):         # 200, text/html, contains '--grey-1' (injected) and id="checks"
def test_guide_image_is_served(env):            # write a png into STATIC_DIR/guide/img via monkeypatch of STATIC_DIR to a tmp copy; 200, image/png, exact bytes
def test_guide_image_refuses_other_names(env):  # Review Focus 1: '/guide/img/x.js', '/guide/img/%2e%2e', '/guide/img/shot-1-a.png', missing file -> 404
def test_guide_needs_good_host(env):            # bad Host -> 403
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: serve the guide page and its images`

### Task 3: Guide button and context links in the page

**Files:**
- Modify: `control_center/static/index.html`
- Test: `tests/test_static.py`

**Interfaces:**
- Produces: header link `#guide-open` (text "Guide", `href="/guide"`, `target="_blank"`, `rel="noopener"`) next to `#help-open`; context links of class `guide-link` (text "?", `title="Guide: <topic>"`, `target="_blank"`, `rel="noopener"`, styled small and grey like `.icon-btn`) at: the editor's Checks section summaries -> `/guide#checks`; the editor's Period label -> `/guide#period`; the editor's Folder label -> `/guide#folders`; the schedule dialog's period -> `/guide#period`; the Settings dialog title -> `/guide#settings`. The keyboard help dialog gets one line: "The full user guide: Guide (top right)".

- [ ] **Step 1: Write the failing test**

```python
def test_page_links_to_the_guide():
    html = PAGE.read_text(encoding="ascii")
    assert 'id="guide-open"' in html and 'href="/guide"' in html
    for a in ["checks", "period", "folders", "settings"]:
        assert f'/guide#{a}' in html
    assert html.count('class="guide-link"') + html.count('"guide-link"') >= 5
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** (build the links with `el()`; a link inside a `<summary>` must not toggle the details - stop the click's propagation).
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: Guide button and context links to the guide`

### Task 4: Staged screenshot folder

**Files:**
- Create: `scripts/guide_stage.py`
- Test: `tests/test_guide_stage.py`

**Interfaces:**
- Consumes: `config_doc.render`, `config.PAGE_HEADER`, `state.StateStore` (`new_run`, `save`, `log_path`), `control_center.__main__.main` or `server.make_server` for serving.
- Produces: `stage(folder: Path, now: datetime, running_pid: int) -> None` - writes `<folder>/jobs.toml` (page-owned; settings `projects = 'D:\Projects'`, `conda_root = '%LOCALAPPDATA%\Anaconda'`, `conda_env = 'Analytics'`; 5-7 invented jobs in the reference layout, e.g. "Web analytics monthly" with steps `python scripts\1_extract.py`, `python scripts\2_transform.py`, `python scripts\3_build_dashboard.py`, a `.ps1` job with `expect_output`, checks `new_file` on `input\*.csv` with `kind = 'input'` and `modified` on `output\...`, one job with `name_period`, one with `group`, notes on one); `<folder>/TEST_INSTALL` absent; about four weeks of run records with logs (Windows-style paths in every log line), one record in state "running" with `pid = running_pid`, one failed run with a Python traceback naming `D:\Projects\...`. CLI: `python3 scripts/guide_stage.py <folder> [--serve PORT]` stages, then (with `--serve`) serves the folder with `make_server` and its own pid as the running pid, printing `READY http://127.0.0.1:PORT/` once listening; it never runs a job and registers no task (use `testmode.NoTaskPlatform` around the dev platform and never call `_sync`).

- [ ] **Step 1: Write the failing tests**

```python
def test_stage_loads_and_is_page_owned(tmp_path):      # load_config(env={"LOCALAPPDATA": "C:\\x"}) ok; is_page_owned
def test_stage_has_no_machine_paths_or_secrets(tmp_path):  # Review Focus 2: no '/Users', '/private', '/tmp', 'secret', 'token', 'password', 'credential' in any file under folder
def test_stage_has_running_and_failed_runs(tmp_path):  # exactly one running record with the given pid; >= 1 failed with 'Traceback' in its log
def test_stage_uses_windows_paths(tmp_path):           # raw projects == 'D:\\Projects'; every log mentions 'D:\\Projects'
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: staged Control Center folder for guide screenshots`

### Task 5: Capture and reduce the screenshots

**Files:**
- Create: `scripts/guide-shots/package.json` (devDependency `playwright`, script `shots`), `scripts/guide-shots/shots.mjs`, `scripts/guide_reduce.py`
- Create: `control_center/static/guide/img/shot-*.png` (the output)
- Modify: `.gitignore` (`scripts/guide-shots/node_modules/`)
- Test: `tests/test_guide_images.py`

**Interfaces:**
- `shots.mjs`: starts `python3 scripts/guide_stage.py <tmp folder> --serve <free port>` (tmp folder from `os.tmpdir()`, deleted afterwards), waits for `READY`, opens Chromium at 1400x900, drives the page and saves these files (final set may drop to 10 but names keep their numbers' order): `shot-01-board.png` (board, one job open), `shot-02-job-panel.png` (job detail with steps preview and latest run), `shot-03-editor-top.png` (editor: name, folder, schedule, period), `shot-04-steps.png` (step list), `shot-05-step-details.png` ("..." open on a `.py` step with arguments), `shot-06-checks.png` (checks before a run open), `shot-07-more.png` (More section), `shot-08-schedule-dialog.png`, `shot-09-settings.png`, `shot-10-running.png` (running job with log), `shot-11-failed.png` (failed run with error highlighted), `shot-12-add-job.png` (empty Add job editor). Element crops where a dialog is the subject. Kills the stage process on exit, also on error.
- `guide_reduce.py <dir>`: Pillow palette quantization (adaptive, up to 256 colours) and `optimize=True`; resizes wider than 1400 px; prints each size; exits 1 if any file exceeds 80 KB.
- README "Working on the page": `cd scripts/guide-shots && npm install && npx playwright install chromium && npm run shots`, then `python3 scripts/guide_reduce.py control_center/static/guide/img`.

- [ ] **Step 1: Write the failing test**

```python
def test_guide_images_are_few_small_and_named():
    imgs = sorted((ROOT / "control_center/static/guide/img").glob("*.png"))
    assert 10 <= len(imgs) <= 14
    for p in imgs:
        assert re.fullmatch(r"shot-[0-9]{2}-[a-z0-9-]+\.png", p.name)
        assert p.stat().st_size <= 80 * 1024
        w = int.from_bytes(p.read_bytes()[16:20], "big")   # PNG IHDR width
        assert w <= 1400
```

- [ ] **Step 2: Run, expect FAIL** (no images yet).
- [ ] **Step 3: Implement the scripts, run them, look at every PNG** (no development-machine path, no user name, nothing secrets-like, the intended UI state visible).
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` (incl. the budget test from Task 1) - all pass.
- [ ] **Step 5: Commit** - `feat: guide screenshots from a staged Control Center`

### Task 6: The guide

**Files:**
- Modify: `control_center/static/guide.html` (replace the placeholder)
- Test: `tests/test_guide.py`

**Interfaces:**
- Consumes: the screenshot names from Task 5, the anchors from Global Constraints, the context links from Task 3.
- Produces: the guide in the `html-guide` structure: top bar (no-print: "Print / PDF" button, "Open the Control Center" link to `/`), cover (kicker "Control Center", one-sentence value h1, 2-3 sentence intro), a table of contents, the eight chapters from the spec ("Chapters") with the listed anchors, numbered steps with **bold UI labels exactly as the page writes them**, screenshots as `<div class="shot"><img src="/guide/img/shot-NN-slug.png" alt="..."></div>` plus `.cap`, tip boxes, footer. Chapter 2 shows the reference layout as a small folder tree in `<pre>`. Chapter 8 is a complete setup guide drawing its facts from README sections "Install on the work machine", "Updating", "Test install", "Going live", "Going back to the previous version", "Configuration". Every image in `static/guide/img/` used exactly once or more.

- [ ] **Step 1: Write the failing tests**

```python
def test_guide_images_all_referenced_and_present():   # set of /guide/img/... srcs == set of files in static/guide/img
def test_guide_has_all_anchors():                     # ten ids present
def test_page_context_links_hit_guide_anchors():      # Review Focus 5: every '/guide#x' in index.html has id="x" in guide.html
def test_guide_is_ascii_offline_and_says_nothing_about_secrets():
    html = GUIDE.read_text(encoding="ascii")
    assert "http://" not in html and "https://" not in html and "data:image" not in html
    low = html.lower()
    for w in ["secret", "password", "credential", "api key", "token"]:
        assert w not in low
def test_guide_names_only_ui_labels_that_exist():     # each label in a list the guide bolds (Add job, Edit job, Settings, Run, Guide, Pick folder, Checks before a run, ...) appears in index.html
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Write the guide.**
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: the user guide`

### Task 7: Check in the browser and in print, README

**Files:**
- Modify: `README.md` ("The page": the Guide; "Working on the page": the screenshot pipeline), maybe `control_center/static/guide.html` for fixes found here
- Test: none new

- [ ] **Step 1:** Serve the staged folder (`python3 scripts/guide_stage.py <scratch> --serve 8799`), open `/`, click **Guide** and each context link; every one lands on its chapter; no console errors.
- [ ] **Step 2:** Print `/guide` to PDF from Chrome (Playwright `page.pdf`) and look at every page (Review Focus 4): cover alone on page 1, no blank pages, no image split across pages, no orphaned headings. Save the PDF and page images only in the session scratchpad, never in the repo.
- [ ] **Step 3:** Update the README sections; run `bash scripts/check_public_safe.sh --tree` and `python3 -m pytest -q`; rebuild installer; confirm the installer size against the 2.5 MB budget.
- [ ] **Step 4: Commit** - `docs: the guide in the README and the screenshot pipeline`
