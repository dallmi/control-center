# Page-owned configuration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One `jobs.toml`, written only by the page, with one editor for every job (any command, checks, all fields) and the settings, a one-time conversion of the two current files, and a test install that never touches Task Scheduler.

**Architecture:** A new `config_doc` module reads `jobs.toml` as raw TOML data (placeholders unexpanded), edits it, renders the whole file in a fixed layout and saves it guarded by a version token, `load_config` validation and backups. A new `convert` module turns the hand-written pair into that layout once at start-up. The server's write endpoints work on the doc; the page's job dialog becomes a general job editor. A marker file switches an install into test mode.

**Tech Stack:** Python 3.11+ standard library only (`tomllib` reads, the writer is ours), vanilla JS in one page, pytest.

**Spec:** `docs/superpowers/specs/2026-12-02-page-owned-config-design.md`

## Global Constraints

- Branch `page-owned-config`; never commit to `main`, never push unless the owner asks.
- Stdlib only, Python 3.11+. Every file under `control_center/` and `jobs.example.toml` pure ASCII, LF line endings.
- After any change under `control_center/` or to `jobs.example.toml`, run `python3 scripts/build_installer.py` and commit `install_control_center.py` with the task (`tests/test_installer.py` fails otherwise).
- Every commit passes the pre-commit hook (`scripts/check_public_safe.sh`). Never write the organisation name, absolute local paths, person ids or real job data into the repo; tests use neutral paths such as `D:\Tools\...` or `tmp_path`.
- Page header line, exact: `# jobs.toml - written by the Control Center page; edit jobs in the page.`
- Job key order, exact: `id, name, group, cwd, period, schedule, remind_from_day, pause_seconds, vars, steps, pre, post, follow_up, notes`. Settings key order: `projects, conda_root, conda_env, remind_at, port, holidays`. Step key order: `name, cmd, cwd, expect_output`. Check key order: `check, glob | path | url, kind, name_period`.
- Backups in `<app>/state/backup/`: `jobs-<YYYYMMDD-HHMMSS>[-n].toml`, newest 20 kept; `jobs-before-page-<stamp>.toml` and `jobs.ui-before-page-<stamp>.toml` never pruned.
- Test mode marker: a file `TEST_INSTALL` in the app folder. Test-mode port: `settings.port + 1`.
- Test-mode Run confirmation text, exact: "This runs the real commands against the real project folders. Make sure the live install is not running this job."
- Full test run: `python3 -m pytest -q` (all pass) before every commit.

## Review Focus

1. Strings the TOML writer must round-trip: a single quote (`it's`), a trailing backslash (`C:\dir\`), a notes text with a newline, a backslash and `"""` in it - read back exactly. (Task 2)
2. A hand-saved file with a UTF-8 BOM, CRLF line endings and unquoted holiday dates (`holidays = [2026-12-25]`) - `read_doc` reads it, `render` writes the dates quoted. (Task 2)
3. A new job whose id differs from an existing one only in case (`CPLAN` vs `cplan`) - refused with 400 (Task Scheduler and NTFS ignore case). (Task 2)
4. Deleting a scheduled job from the page - its `CC-<id>` task is removed. (Task 6)
5. A converted file next to a leftover `jobs.ui.toml` (copied back by hand) - `load_config` ignores the leftover, no duplicate or ghost jobs. (Task 1)

---

### Task 1: Loader accepts notes and ignores jobs.ui.toml once converted

**Files:**
- Modify: `control_center/config.py` (`JOB_KEYS`, `load_config`, new public helpers)
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `PAGE_HEADER: str` (the exact header line incl. trailing `\n`); `is_page_owned(text: str) -> bool` (text, BOM stripped, starts with `PAGE_HEADER.rstrip("\n")`); `placeholder_context(settings: Settings) -> dict[str, str]` (the `ctx` `load_config` builds today); `expand(text: str, ctx: Mapping[str, str], env: Mapping[str, str], where: str) -> str` (public name for `_expand`, keep `_expand` as alias).

- [ ] **Step 1: Write the failing tests**

```python
def test_notes_key_is_accepted_and_ignored(tmp_path):
    write_config(tmp_path, JOB.replace("period", "notes = 'why'\nperiod"))
    cfg = load_config(tmp_path / "jobs.toml")
    assert cfg.jobs[0].id == "alpha"

def test_page_owned_file_ignores_leftover_ui_file(tmp_path):
    p = write_config(tmp_path, JOB)
    p.write_text(PAGE_HEADER + p.read_text(), encoding="utf-8")
    (tmp_path / "jobs.ui.toml").write_text(UI_JOB)  # a valid page job 'beta'
    cfg = load_config(p)
    assert [j.id for j in cfg.jobs] == ["alpha"] and cfg.ui_error is None

def test_hand_written_file_still_reads_ui_file(tmp_path):
    p = write_config(tmp_path, JOB)
    (tmp_path / "jobs.ui.toml").write_text(UI_JOB)
    assert [j.id for j in load_config(p).jobs] == ["alpha", "beta"]

def test_is_page_owned():
    assert is_page_owned("\ufeff" + PAGE_HEADER + "[settings]\n")
    assert not is_page_owned("# my jobs\n" + PAGE_HEADER)
```

(`JOB`, `UI_JOB`: small valid job blocks defined at the top of the test file; `UI_JOB` uses id `beta`, `cmd = 'python "D:\Tools\b.py"'`.)

- [ ] **Step 2: Run them, expect FAIL** - `python3 -m pytest -q tests/test_config.py -k "notes or page_owned or ui_file"`; expected: unknown key 'notes', NameError for `PAGE_HEADER`.
- [ ] **Step 3: Implement** - add `"notes"` to `JOB_KEYS` (validate it is a string in `_load_job`, not stored on `Job`); add `PAGE_HEADER`, `is_page_owned`, `placeholder_context`, `expand`; in `load_config` skip `_load_ui_jobs` when `is_page_owned(decoded text)`.
- [ ] **Step 4: Run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Rebuild installer, commit** - `python3 scripts/build_installer.py && git add control_center/config.py tests/test_config.py install_control_center.py && git commit -m "feat: loader takes notes and ignores jobs.ui.toml in a page-owned file"`

### Task 2: config_doc - read, render, save

**Files:**
- Create: `control_center/config_doc.py`
- Test: `tests/test_config_doc.py`

**Interfaces:**
- Consumes: Task 1 `PAGE_HEADER`; `config.load_config`, `config.format_schedule`, `config.parse_schedule`, `state._write_atomic(path, text, verify)`.
- Produces:
  - `Doc = dict` with keys `"settings": dict`, `"jobs": list[dict]` - values exactly as written (strings unexpanded; holiday dates as `'YYYY-MM-DD'` strings).
  - `read_doc(path: Path) -> tuple[Doc, str]` - doc and version (SHA-256 hex of the file bytes). Raises `ConfigError` for unreadable/invalid TOML.
  - `render(doc: Doc) -> str` - whole file: `PAGE_HEADER`, blank line, `[settings]`, then one `[[job]]` block per job, key orders from Global Constraints, `schedule` via `format_schedule` on one line, `steps`/`pre`/`post` as one inline table per line inside `[...]`, `vars` as one inline table, optional keys omitted when absent/empty/default (`group`, `remind_from_day`, `pause_seconds = 0`, `vars = {}`, empty `pre`/`post`, `follow_up = ''`, `notes = ''`, check `kind = 'blocking'`).
  - `toml_str(s: str) -> str` - moved from `ui_jobs._toml_str` (literal string when possible, else basic string with escapes).
  - `class VersionConflict(ConfigError)`.
  - `save(path: Path, doc: Doc, expected_version: str, backup_dir: Path) -> str` - returns the new version.
  - Edits, each `(doc, ...) -> Doc` returning a new doc, raising `ConfigError` (400) or `KeyError` (404): `add_job(doc, job: dict)` (a job without `id` gets `make_id(job["name"], taken)`; an id equal to a taken one ignoring case is refused), `replace_job(doc, job_id: str, job: dict)` (id must stay the same), `delete_job(doc, job_id)`, `replace_settings(doc, settings: dict)`, `set_schedule(doc, job_id, schedule_value: str | dict, period: str)`.
  - `make_id(stem: str, taken: set[str]) -> str` - moved from `ui_jobs`.

- [ ] **Step 1: Write the failing tests**

```python
def test_render_round_trip(tmp_path):            # render(read_doc(render(d))) == render(d)
def test_placeholders_kept_verbatim(tmp_path):    # cwd '{projects}\x', cmd '%APPDATA%\y.ps1' saved as written
def test_tricky_strings_round_trip(tmp_path):     # Review Focus 1: "it's", "C:\\dir\\", notes "a\nb\\c\"\"\"d"
def test_hand_file_bom_crlf_dates(tmp_path):      # Review Focus 2: BOM + CRLF + holidays = [2026-12-25]
    doc, _ = read_doc(p)
    assert doc["settings"]["holidays"] == ["2026-12-25"]
    assert "holidays   = ['2026-12-25']" in render(doc)
def test_key_order_and_defaults_omitted():       # exact lines of one rendered job, no 'group', no 'pre'
def test_save_refuses_stale_version(tmp_path):    # VersionConflict; file bytes unchanged
def test_save_refuses_invalid_doc(tmp_path):      # steps = [] -> ConfigError; file bytes unchanged; no backup
def test_save_backs_up_and_prunes(tmp_path):      # 22 saves -> 20 jobs-*.toml; a jobs-before-page-x.toml survives
def test_save_returns_new_version(tmp_path):      # == sha256 of the new file bytes
def test_add_job_refuses_case_clash():            # Review Focus 3: 'CPLAN' next to 'cplan' -> ConfigError
def test_replace_job_keeps_id():                  # replacing with another id -> ConfigError
def test_set_schedule_writes_period():            # set_schedule(doc, "a", {"business_day": 1, "times": ["16:55"]}, "month")
def test_delete_unknown_job_raises_keyerror():
```

- [ ] **Step 2: Run, expect FAIL** - `python3 -m pytest -q tests/test_config_doc.py` (module missing).
- [ ] **Step 3: Implement `config_doc.py`** - `read_doc` decodes with `utf-8-sig` (CRLF is fine for `tomllib`), converts `datetime.date` holidays to ISO strings. `save`: compare version, `render`, `_write_atomic(path, text, verify=...)` where `verify` loads the temp file with `load_config(tmp, ui_path=<nonexistent>)` and then backs up the current file. Notes render as a multi-line basic string (`"""` + escaped text + `"""`); inline-table keys quoted only when not `[A-Za-z0-9_-]+`.
- [ ] **Step 4: Run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Rebuild installer, commit** - `feat: config_doc reads, renders and saves the page-owned jobs.toml`

### Task 3: One-time conversion

**Files:**
- Create: `control_center/convert.py`
- Test: `tests/test_convert.py`

**Interfaces:**
- Consumes: Task 1 `is_page_owned`, `load_config`; Task 2 `read_doc`, `render`, `toml_str`; `StateStore.acquire(name, pid, now) -> Lock | None`.
- Produces:
  - `@dataclass ConversionResult: state: str` (`"done"` already page-owned, `"converted"` just now, `"failed"`, `"busy"` another process converts), `message: str = ""`, `backups: list[str]` (file names).
  - `convert_if_needed(app_dir: Path, store: StateStore, now: datetime) -> ConversionResult` - never raises; on failure leaves every file as it was.
  - `comments_to_notes(text: str) -> dict[str, list[str]]` - job id -> comment lines, rules from the spec ("Conversion", step 1).

- [ ] **Step 1: Write the failing tests**

```python
def test_comments_inside_job_and_trailing_go_to_that_job():
def test_comment_run_directly_above_header_goes_to_job_below():
def test_comment_above_header_after_blank_line_stays_with_job_above():
def test_commented_out_step_becomes_a_note():
def test_top_and_settings_comments_are_dropped():
def test_converts_pair_into_one_file(tmp_path):
    # example-like jobs.toml with comments + jobs.ui.toml with one page job
    r = convert_if_needed(tmp_path, store, NOW)
    assert r.state == "converted"
    assert is_page_owned((tmp_path / "jobs.toml").read_text())
    assert not (tmp_path / "jobs.ui.toml").exists()
    assert sorted(r.backups) == ["jobs-before-page-20261130-100000.toml",
                                 "jobs.ui-before-page-20261130-100000.toml"]
    # anti-goal: same settings and jobs as before, source aside
def test_loaded_jobs_equal_before_and_after(tmp_path):
def test_second_call_is_done_and_changes_nothing(tmp_path):
def test_failure_leaves_files_untouched(tmp_path):   # e.g. equality check forced to fail via monkeypatch
def test_busy_when_lock_is_held(tmp_path):
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** - lock name `convert`; read both files' text; doc from `read_doc` of `jobs.toml` + jobs of `jobs.ui.toml` appended; notes joined with `\n`; render; validate and compare `load_config` results (`dataclasses.replace(job, source="jobs.toml")` on both sides; settings equal); copy originals to `state/backup/*-before-page-<stamp>.toml`; write `jobs.toml` atomically; move `jobs.ui.toml` to `state/backup/jobs.ui-moved-<stamp>.toml`. Any exception -> `"failed"` with the message, files untouched.
- [ ] **Step 4: Run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Rebuild installer, commit** - `feat: convert jobs.toml and jobs.ui.toml into one page-owned file once`

### Task 4: Test mode and the CLI

**Files:**
- Create: `control_center/testmode.py`
- Modify: `control_center/__main__.py` (`_serve`, `_init`, `main`), `scripts/build_installer.py` (FOOTER: `--test`)
- Test: `tests/test_cli.py`, `tests/test_installer.py`

**Interfaces:**
- Consumes: Task 3 `convert_if_needed`.
- Produces:
  - `TEST_MARKER = "TEST_INSTALL"`; `is_test_install(app_dir: Path) -> bool`.
  - `class NoTaskPlatform` wrapping a `Platform`: `register_task`, `delete_task`, `create_startup_shortcut` do nothing, `list_tasks` returns `[]`; everything else delegates.
  - `main()` runs `convert_if_needed` before loading the config for `serve`, `run`, `remind`, `sync-schedules`; in test mode wraps the platform in `NoTaskPlatform`, `serve` listens on `settings.port + 1` and skips `_sync`, `remind` and `sync-schedules` print "test install: not scheduled" and return 0, `init` creates no shortcut.
  - `make_server(..., test_install: bool = False, conversion: ConversionResult | None = None)` (stored on the server; Task 5 reads them).
  - Installer: `python install_control_center.py <folder> --test` also writes `<folder>/TEST_INSTALL` (one explanatory line) and prints test-install next steps (copy `jobs.toml` and `jobs.ui.toml` from the live folder, then `control-center.cmd serve`).

- [ ] **Step 1: Write the failing tests**

```python
def test_test_install_never_touches_tasks(tmp_path):    # serve setup + remind + sync-schedules + init
    plat = FakePlatform(); (tmp_path / "TEST_INSTALL").write_text("x")
    ...
    assert plat.tasks == {} and plat.deleted == [] and plat.shortcuts == []
def test_test_install_serves_on_port_plus_one(tmp_path, monkeypatch):  # capture make_server port
def test_cli_converts_before_loading(tmp_path):          # 'run' on a hand-written pair converts first
def test_installer_test_flag_writes_marker(tmp_path):    # run generated installer main([str(d), "--test"])
def test_installer_without_flag_writes_no_marker(tmp_path):
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** as in Interfaces.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: test install mode and conversion at start-up`

### Task 5: Config API on the server

**Files:**
- Modify: `control_center/server.py`, `control_center/scheduler.py`
- Delete: `control_center/ui_jobs.py`, `tests/test_ui_jobs.py` (keep any test of `make_id`/`toml_str` by moving it to `tests/test_config_doc.py`)
- Modify: `control_center/status.py` (drop `_page_fields`, `script`, `args`, `scripts`; keep `source`)
- Test: `tests/test_server.py`, `tests/test_scheduler.py`, `tests/test_status.py`

**Interfaces:**
- Consumes: Task 2 doc API; Task 4 server attributes.
- Produces (all JSON; every write body carries `"version"`; answers carry the new `"version"` plus `"sync_error"` when Task Scheduler refused):
  - `GET /api/config` -> `{"doc": Doc, "version": str, "writable": bool, "reason": str}` (`writable` false until converted; `reason` = the conversion message).
  - `POST /api/config/jobs` `{"version", "job"}` -> `{"id", "version"}`; `PUT /api/config/jobs/<id>` `{"version", "job"}`; `DELETE /api/config/jobs/<id>` `{"version"}`; `PUT /api/config/settings` `{"version", "settings"}`.
  - `PUT /api/jobs/<id>/schedule` body gains `"version"` and `"period"` and goes through `config_doc.set_schedule`.
  - Status codes: 409 `VersionConflict` ("jobs.toml changed on disk since the page read it - reload and apply your change again.") and not-yet-converted (the reason); 400 `ConfigError`; 404 unknown id.
  - `/api/jobs` gains `"test_install": bool` and `"conversion": {"state", "message", "backups"}`.
  - `scheduler.sync_remind(cfg, platform, python_exe, app_dir) -> None` - registers `CC-remind` only; called after a settings save whose `remind_at` changed. No sync call at all when `server.test_install`.
  - `/api/ui-jobs` routes removed.

- [ ] **Step 1: Write the failing tests**

```python
def test_get_config_returns_raw_doc_and_version(conv_env):     # '{projects}' unexpanded in doc
def test_writes_refused_until_converted(env):                   # hand-written file -> 409 with reason
def test_add_edit_delete_job_round_trip(conv_env):
def test_stale_version_is_409_and_file_unchanged(conv_env):
def test_invalid_job_is_400_and_file_unchanged(conv_env):
def test_delete_removes_the_task(conv_env):                     # Review Focus 4: 'CC-alpha' gone from plat.tasks
def test_schedule_put_takes_period_and_version(conv_env):
def test_settings_save_resyncs_remind_task(conv_env):           # remind_at 07:45 -> CC-remind trigger 07:45
def test_test_install_writes_without_any_task_call(conv_env_test):
def test_listing_carries_test_install_and_conversion(conv_env):
```

(`conv_env`: like `env`, but the written `jobs.toml` starts with `PAGE_HEADER`. `conv_env_test`: same with `test_install=True`.)

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** - one helper `_doc_write(edit: Callable[[Doc], Doc], version: str, job_id: str | None) -> dict` under `srv.schedule_lock`: refuse when not page-owned, `read_doc`, `edit`, `save(..., self._backup_dir())`, reload config, sync (unless test install), answer. Remove `ui_jobs` imports and `UI_JOBS_FILE` uses that only served page jobs.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: config API for every job and the settings; page-job API removed`

### Task 6: File and folder pickers, paths for steps, script options for relative steps

**Files:**
- Modify: `control_center/platform.py` (`pick_file_script`, `pick_file`, `pick_files`, new `pick_folder`), `tests/fakes.py`, `control_center/server.py` (`_pick_file`, new `_pick_folder`, `_script_options`), `control_center/config_doc.py`
- Test: `tests/test_platform.py`, `tests/test_server.py`, `tests/test_config_doc.py`

**Interfaces:**
- Produces:
  - `pick_file(initial_dir: str, kind: str = "py") -> str | None`, `pick_files(initial_dir: str, kind: str = "py") -> list[str]`; `kind` in `"py"` (`Python files (*.py)|*.py`), `"ps1"` (`PowerShell scripts (*.ps1)|*.ps1`), `"any"` (`All files (*.*)|*.*`). `pick_folder(initial_dir: str) -> str | None` (FolderBrowserDialog, same TopMost owner and Base64 `PICKED:` output).
  - `config_doc.written_path(path: str, raw_cwd: str | None, settings: Settings, env) -> str` - relative to the expanded `raw_cwd` when inside it, else `{projects}\...` when inside projects, else absolute.
  - `POST /api/pick-file?kind=py|ps1|any&multiple=1` body `{"cwd": raw_cwd}` -> `{"paths": [...], "written": [...]}`; `POST /api/pick-folder` -> `{"path", "written"}`.
  - `POST /api/script-options` body `{"path", "cwd"?}` - a relative path is resolved against the expanded raw `cwd`.

- [ ] **Step 1: Write the failing tests**

```python
def test_pick_file_script_filters_by_kind():           # 'ps1' -> '*.ps1' filter line
def test_pick_folder_script_uses_folder_dialog():
def test_written_path_relative_projects_absolute():     # three cases with D:\Tools\proj as projects
def test_pick_file_answers_written_paths(conv_env):
def test_script_options_resolves_relative_path(conv_env):
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** as in Interfaces (`written_path` uses `os.path` like `ui_jobs._with_placeholder` did; compare with `normcase`).
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: pickers for .py, .ps1, any file and folders; step paths written relative`

### Task 7: The job editor in the page

**Files:**
- Modify: `control_center/static/index.html` (job dialog markup, CSS, JS from `openJobForm` to `deleteJob`)
- Test: `tests/test_static.py`

**Interfaces:**
- Consumes: Task 5 API, Task 6 pickers.
- Produces (JS): `openJobEditor(jobId | null)` (loads `/api/config`, keeps `state.config = {doc, version}`); `jobFromForm() -> job dict` in the doc's raw form; `splitCommand(cmd) -> {kind: "py"|"ps1"|"command", path, args}` (recognises `python "<p>" args`, `python <p> args`, `<p>.py args`, `<p>.ps1 args`).

Editor content, top to bottom (spec "The editor" sketch): Name; id (input for a new job, proposed from the name, text after the first save); Folder (text + "Pick folder"); Schedule summary + "Change" (opens the existing picker) and Period select; Steps (cards: grip for drag, name, command; "..." folds out folder, expected output, and for `.py` steps the existing argument helper; X); buttons "+ Python script", "+ PowerShell script", "+ Command"; folded "Checks before a run (n)", "Checks after a run (n)", "More" (group, follow-up, remind from day, wait between steps, variables as key/value rows), "Notes" (textarea). Placeholder hint under Folder: `{projects} {onedrive} {conda_python} %NAME%`. Check rows: type select in words (new file, file is local, exists, URL reachable; after: modified), the one target field the type takes (glob or path or URL), input/blocking for every check before a run, folded name pattern for "new file". A renamed step shows "starts a new line in Typical duration". Server errors appear in `#j-result`.

Wiring: "Edit job" and "Delete job" shown for every job; "Add job" button next to "Add Python job"; "Add Python job" opens the editor prefilled from the picked scripts (folder = first script's folder, one `python "<written>"` step per script). Remove the "added in page" badge and the scripts list under the title; `renderPlan` shows for every job. While `writable` is false, the editor opens read-only with the reason at the top.

- [ ] **Step 1: Write the failing test**

```python
def test_page_has_general_job_editor():
    html = PAGE.read_text(encoding="ascii")
    for marker in ['id="j-steps"', 'id="j-pre"', 'id="j-post"', 'id="j-notes"',
                   'id="j-period"', 'id="j-cwd-pick"', 'id="add-any-job"',
                   "/api/config", "function splitCommand(", "function jobFromForm("]:
        assert marker in html
    assert "/api/ui-jobs" not in html and "added in page" not in html
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** the editor as described, reusing `scriptCard`/`dragScript`/`argsBox` for step cards.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Check in the demo** (after Task 9 the demo is page-owned; until then convert the demo folder by starting it): `python3 scripts/demo.py <scratch>/demo`, open `http://127.0.0.1:8791/`, edit a multi-step job (reorder, add a `.ps1` command, add a check, save), reload, confirm the change and the file layout; no console errors.
- [ ] **Step 6: Commit** - `feat: one job editor for every job`

### Task 8: Settings dialog, schedule dialog period, test-install and conversion cues

**Files:**
- Modify: `control_center/static/index.html`
- Test: `tests/test_static.py`

**Interfaces:**
- Consumes: Task 5 `PUT /api/config/settings`, schedule PUT with `version` and `period`, `/api/jobs` `test_install` and `conversion`.
- Produces: header button "Settings" -> dialog `#settings-dialog` with the six settings (holidays as one date per line), note "Port changes take effect after restarting serve"; schedule dialog shows `#s-period`, set visibly to month/day when the schedule form switches between monthly and other, sends `version` (fetched from `/api/config` on open) and `period`; header shows "Test install" (`#test-mark`) when `test_install`; Run, and "Run N waiting jobs" once for all, ask with `ask()` and the exact Global Constraints text when `test_install`; a dismissible note `#conversion-note` while `conversion.state` is `"converted"` (names the backup files; dismissal remembered with `remember()`) and a persistent one when `"failed"`.

- [ ] **Step 1: Write the failing test**

```python
def test_page_has_settings_period_and_test_cues():
    html = PAGE.read_text(encoding="ascii")
    for marker in ['id="settings-dialog"', 'id="s-period"', 'id="test-mark"',
                   'id="conversion-note"', "test_install",
                   "This runs the real commands against the real project folders."]:
        assert marker in html
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Check in the demo**, once normally and once with a `TEST_INSTALL` file in the demo folder: settings save, period switch, Run confirmation, conversion note.
- [ ] **Step 6: Commit** - `feat: settings dialog, period in the schedule dialog, test-install and conversion cues`

### Task 9: Example, demo, README

**Files:**
- Modify: `jobs.example.toml` (page layout; the explanatory top comments move into the README), `scripts/demo.py` (writes `jobs.toml` page-owned, no `jobs.ui.toml`; its page jobs become ordinary jobs), `README.md` (configuration in the page; "Test install" section: install with `--test` into its own folder, copy `jobs.toml` and `jobs.ui.toml`, serve on port + 1, no tasks, Run asks first; "Going live" steps; "Emergency: editing the file by hand" note; going back to `main` by restoring the two `*-before-page-*` backups)
- Test: `tests/test_config.py`

- [ ] **Step 1: Write the failing test**

```python
def test_example_is_page_owned_and_loads():
    text = (ROOT / "jobs.example.toml").read_text(encoding="ascii")
    assert is_page_owned(text)
    cfg = load_config(ROOT / "jobs.example.toml", env={"OneDrive": "D:\\OneDrive"})
    assert len(cfg.jobs) >= 3
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** - generate the new example by converting the old one with `convert` logic (comments inside jobs become notes), then review by hand.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` and `bash scripts/check_public_safe.sh --tree` - all pass.
- [ ] **Step 5: End-to-end in the demo** - fresh demo folder with a hand-written pair (old layout) to watch the conversion, then the editor; then a test-mode demo. Screenshots go to the scratchpad, never into the repo.
- [ ] **Step 6: Commit** - `docs: page-owned configuration in example, demo and README`
