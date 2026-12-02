# Output delivery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A user picks a job's outputs from what a run wrote and a folder in the page; the Control Center then redirects the output through a setting the script already offers, or copies it after a successful run.

**Architecture:** `config` learns per-job `outputs` rules and `watch` folders. Pure logic lives in two new modules: `outputs` (date generalising, matching, target folders, option splicing) and `script_scan` (settings and written-out paths found in a job's scripts, read as text). `delivery` records what a run wrote and delivers it; the runner calls it before the steps (settings) and after the post-checks (copy, redirect check). A `deliver` CLI command retries failed deliveries. The server gains an outputs API; the page gains an Outputs section and a delivery dialog.

**Tech Stack:** Python 3.11+ standard library only, vanilla JS in one page, pytest.

**Spec:** `docs/superpowers/specs/2026-12-02-output-delivery-design.md`

## Global Constraints

- Branch `output-delivery`; never commit to `main`, never push unless the owner asks.
- Stdlib only, Python 3.11+. Every file under `control_center/` and `jobs.example.toml` pure ASCII, LF line endings.
- After any change under `control_center/` or to `jobs.example.toml`, run `python3 scripts/build_installer.py` and commit `install_control_center.py` with the task.
- Every commit passes the pre-commit hook (`scripts/check_public_safe.sh`). Never write the organisation name, absolute local paths, person ids or real job data into the repo; tests use `tmp_path` or neutral paths such as `D:\Tools\...`.
- Nothing in a target folder is ever deleted; only a file with the same name as a delivered file is replaced. Copies go to a temporary name in the target folder, then `os.replace`.
- `deliver_to` and `setting_folder` are never created by the Control Center; dated subfolders and a folder output's relative subfolders are.
- Date marker in a rule's `source`, exact: `<date>`. Subfolder tokens, exact: `{YYYY}`, `{MM}`, `{DD}`, `{hhmm}`. Presets, exact: `Year_Month` = `{YYYY}_{MM}`, `Date` = `{YYYY}-{MM}-{DD}`, `Date and time` = `{YYYY}-{MM}-{DD}_{hhmm}`, `Year` = `{YYYY}`.
- Delivery statuses, exact: `delivered`, `not_produced`, `failed`, `copied_instead`.
- UI copy, exact: section **Outputs**; labels **Deliver to**, **Versions**, **Newest only**, **Keep history**, **Subfolder**, **Date**, **Run date**, **Date from source folder**, **How**, **Copy**, **Add folder to watch**, **Deliver again**; empty state "Run the job once to see what it produces."; direct write "From the next run, the script writes here directly; the files will no longer appear in `<folder>`."; always-on hint "If a later step of this job reads these files from the old place, choose Copy."; forced copy "A later step reads from here, so this output is copied."; fallback "setting had no effect - copied instead"; board "Succeeded - N output(s) not delivered".
- Test-install Run confirmation: the existing `TEST_RUN_TEXT`, plus, when the job has outputs, " Outputs are delivered to: " + the target folders joined by ", " + ".".
- Recording limits: depth 4 below each watched folder, 30 s budget for the whole scan, 1000 entries; the app's `state/` never listed.
- Full test run: `python3 -m pytest -q` (all pass) before every commit.

## Review Focus

1. **Edit job** keeps a job's `outputs` and `watch`: `jobFromForm()` builds the job from scratch today and would drop them on every save. (Task 8)
2. A target file held open (Excel) - `os.replace` raises `PermissionError`: the rule shows `failed` with the reason, the temporary file is removed, the old target file is unchanged, the run stays `succeeded`. (Task 5)
3. A written path that differs from the rule's `source` only in letter case (`Output\Report.CSV`) still matches: Windows paths are case-insensitive. (Task 2)
4. A watched folder that is unreachable (network drive offline) is skipped and named in the incomplete note; the run's outcome is unaffected. (Task 4)
5. Numbers that only look like dates stay literal: `report_2027_13.csv`, an id `1234567890123`, `v2027` inside a word. (Task 2)

---

### Task 1: Output rules and watched folders in the configuration

**Files:**
- Modify: `control_center/config.py` (`JOB_KEYS`, `Job`, `_load_job`, new `OutputRule`, `_load_outputs`)
- Modify: `control_center/config_doc.py` (`JOB_ORDER`, `LIST_KEYS`, `_item`, `_omitted`)
- Test: `tests/test_config.py`, `tests/test_config_doc.py`

**Interfaces:**
- Produces: `OutputRule` (frozen dataclass): `source: str` (expanded, `<date>` kept), `kind: str` (`"file"` | `"folder"`), `deliver_to: Path`, `versions: str = "newest"`, `subfolder: str = ""` (not expanded), `date: str = "run"`, `shift: int = 0`, `shift_unit: str = "month"`, `how: str = "copy"`, `setting_folder: Path | None = None`, `required: bool = False`. `Job.outputs: tuple[OutputRule, ...] = ()`, `Job.watch: tuple[Path, ...] = ()`. `OUTPUT_KEYS` frozenset of those field names. `SUBFOLDER_TOKENS = ("{YYYY}", "{MM}", "{DD}", "{hhmm}")`. `HOW_RE = re.compile(r"copy|env:[A-Za-z_][A-Za-z0-9_]*|option:(.+):(-{1,2}[A-Za-z][A-Za-z0-9_-]*)")`.
- `config_doc`: `JOB_ORDER` gets `"outputs", "watch"` after `"post"`; `OUTPUT_ORDER = ("source", "kind", "deliver_to", "how", "setting_folder", "versions", "subfolder", "date", "shift", "shift_unit", "required")`; `OUTPUT_DEFAULTS = {"kind": "file", "versions": "newest", "date": "run", "shift": 0, "shift_unit": "month", "how": "copy", "required": False}`; `outputs` rendered one inline table per line; `watch` one line list; both omitted when empty.

Validation (each a `ConfigError` naming `job '<id>': outputs[i]`): unknown key; `kind`, `versions`, `date`, `shift_unit` outside their sets (`day|month|year` for the unit); `shift` not an int in -1200..1200; `history` without `subfolder`; `subfolder` with `\ / : * ? " < > |`, `..` or a `{...}` that is not a token; `how` not matching `HOW_RE`; `option:` naming a step name the job does not have; `setting_folder` missing when `how != "copy"` or present when copy; `date = "source"` with a setting or with no `<date>` in `source`; two rules with the same non-copy `how`.

- [ ] **Step 1: Write the failing tests**

```python
def test_output_rule_loads_with_defaults(tmp_path):
    write_config(tmp_path, JOB + "outputs = [{ source = 'out\\\\<date>\\\\a.csv', deliver_to = 'D:\\\\Team' }]\n")
    r = load_config(tmp_path / "jobs.toml").jobs[0].outputs[0]
    assert (r.kind, r.versions, r.date, r.shift, r.how, r.required) == ("file", "newest", "run", 0, "copy", False)
    assert r.source.endswith("out\\<date>\\a.csv") and r.deliver_to == Path("D:\\Team")

def test_subfolder_tokens_are_not_expanded(tmp_path): ...   # subfolder '{YYYY}_{MM}' loads verbatim
@pytest.mark.parametrize("bad", [
    "versions = 'history'", "subfolder = '{YYYY}\\\\x'", "subfolder = '{projects}'",
    "how = 'env:1X'", "how = 'option:Nope:--out', setting_folder = 'D:\\\\x'",
    "how = 'env:OUT_DIR'", "date = 'source'", "shift = 5000", "shift_unit = 'week'"])
def test_bad_output_rules_are_refused(tmp_path, bad): ...   # raises ConfigError mentioning "outputs[0]"
def test_two_rules_cannot_share_a_setting(tmp_path): ...
def test_watch_folders_load_expanded(tmp_path): ...         # watch = ['{projects}\\x'] -> Path under projects
```

In `tests/test_config_doc.py`:

```python
def test_outputs_and_watch_round_trip(tmp_path):
    # a job with one copy rule (defaults left out) and one env rule, and watch = ['D:\\Tools\\out']
    # render -> read_doc gives the same dicts; the text has outputs = [ on its own line and no "kind = 'file'"
```

- [ ] **Step 2: Run, expect FAIL** - `python3 -m pytest -q tests/test_config.py tests/test_config_doc.py`.
- [ ] **Step 3: Implement** as in Interfaces. `source`, `deliver_to`, `setting_folder`, `watch` go through `expand()`; `<date>` passes through untouched (no braces, no percent signs).
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: output rules and watched folders in jobs.toml`

---

### Task 2: Matching, dates and targets

**Files:**
- Create: `control_center/outputs.py`
- Test: `tests/test_outputs.py`

**Interfaces:**
- Consumes: `OutputRule` (Task 1); `quote` from `commands.py`.
- Produces:
  - `DATE_MARK = "<date>"`; `PRESETS: dict[str, str]` (Global Constraints).
  - `generalize(path: str) -> str` - replaces each date part with `<date>`. A date part is, bounded by non-digits: `YYYY[_-]MM[_-]DD`, `YYYYMMDD`, `YYYY[_-]MM`, `YYYYMM`, or a whole path segment `YYYY`; `YYYY` in 1990..2099, `MM` 01..12, `DD` 01..31.
  - `match(rule: OutputRule, path: Path) -> Match | None`; `Match` (frozen dataclass): `relative: Path` (below the rule's folder, `Path(name)` for a file rule), `when: date | None` (first date part, missing month/day = 1). Case-insensitive; `/` and `\` equal.
  - `shift_date(d: datetime, n: int, unit: str) -> datetime` - month and year shifts clamp to the month's last day.
  - `subfolder_name(pattern: str, when: datetime) -> str`.
  - `target_folder(rule: OutputRule, run_start: datetime, source_date: date | None) -> Path` - `deliver_to` for `newest`; otherwise `deliver_to / subfolder_name(...)` with the run date shifted, or the source date when `rule.date == "source"`.
  - `with_option(cmd: str, flag: str, value: str) -> str` - replaces `flag value` (value bare or double-quoted) when the flag is there, else appends `flag "value"` using `quote`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("raw, out", [
    (r"R\Circle\2027_01\a.csv", r"R\Circle\<date>\a.csv"),
    (r"R\daily_2027-01-31.csv", r"R\daily_<date>.csv"),
    (r"R\x_202701.csv", r"R\x_<date>.csv"),
    (r"R\2027\a.csv", r"R\<date>\a.csv"),
    (r"R\report_2027_13.csv", r"R\report_2027_13.csv"),
    (r"R\1234567890123.json", r"R\1234567890123.json"),
    (r"R\v2027x\a.csv", r"R\v2027x\a.csv")])
def test_generalize(raw, out): assert generalize(raw) == out

def test_match_is_case_insensitive_and_reads_the_date():
    r = rule(source=r"D:\R\<date>\a.csv")
    m = match(r, Path(r"d:\r\2027_02\A.CSV"))
    assert m and m.when == date(2027, 2, 1) and m.relative == Path("A.CSV")

def test_folder_rule_keeps_relative_path(): ...      # kind folder, D:\R\pack -> D:\R\pack\sub\x.md -> relative sub\x.md
def test_shift_clamps_to_month_end():
    assert shift_date(datetime(2027, 1, 31), 1, "month") == datetime(2027, 2, 28)
def test_target_history_run_date_plus_one_month():
    r = rule(versions="history", subfolder="{YYYY}_{MM}", shift=1, deliver_to=Path(r"D:\T"))
    assert target_folder(r, datetime(2027, 1, 15, 7, 30), None) == Path(r"D:\T\2027_02")
def test_target_from_source_date(): ...
def test_with_option_replaces_and_appends():
    assert with_option('agentpack.ps1 -Out "C:\\a b" -NoOpen', "-Out", r"D:\T") == 'agentpack.ps1 -Out "D:\\T" -NoOpen'
    assert with_option("x.py --a 1", "--out", r"D:\T") == 'x.py --a 1 --out "D:\\T"'
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** as in Interfaces.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: output matching, dated targets and option splicing`

---

### Task 3: What a job's scripts offer

**Files:**
- Create: `control_center/script_scan.py`
- Test: `tests/test_script_scan.py`

**Interfaces:**
- Consumes: `script_args.options_from_source(source: str) -> dict` (existing), `Job`, `Step`.
- Produces:
  - `Setting` (frozen): `how: str` (`env:NAME` or `option:<step name>:<flag>`), `name: str`, `default: str | None` (literal only), `file: str` (relative to the job's `cwd` when below it), `line: int`, `folder_like: bool`, `step: int` (index of the first step whose files mention it).
  - `PathLiteral` (frozen): `folder: str`, `file: str`, `line: int`, `step: int`.
  - `ScanResult` (frozen): `settings: tuple[Setting, ...]`, `paths: tuple[PathLiteral, ...]`.
  - `FOLDER_WORDS = ("DIR", "PATH", "OUT", "FOLDER", "ROOT", "DEST")`.
  - `step_files(step: Step, job_cwd: Path) -> list[Path]` - the `.py` or `.ps1` the step's command names (first token, resolved against the step's folder); for a `.ps1`, plus every `-m a.b.c` (as `a/b/c.py`) and every `*.py` path in it that exists.
  - `scan_job(job: Job) -> ScanResult` - text only, never imports or runs; unreadable or larger than `script_args.MAX_BYTES` files are skipped.

What is collected: env names from `os.environ.get(N, d)`, `os.environ[N]`, `os.getenv(N, d)` where `N` is a literal or a module-level string constant; argparse options of a `.py` step whose dest, flag or help contains a folder word (case-insensitive) or whose default looks like a path; `.ps1` `param(...)` entries `[string]$Name` as `option:<step>:-Name`; absolute path literals (`X:\` or `X:/` or `\\`) in `.py` string constants and f-strings (literal part before the first placeholder) and in `.ps1` quoted strings, reduced to a folder (the text up to the last separator when the last segment has a `.` or the literal was cut at a placeholder, else the whole literal), `/` turned into `\`. `folder_like` = name contains a folder word, or default looks like a path.

- [ ] **Step 1: Write the failing tests** (fixtures written into `tmp_path`, neutral names)

```python
def test_env_name_through_module_constant(tmp_path):
    (tmp_path / "pkg").mkdir(); (tmp_path / "pkg" / "build.py").write_text(
        'import os\nAGENT_DIR_ENV = "TEAM_AGENT_DIR"\nx = os.environ.get(AGENT_DIR_ENV)\n')
    (tmp_path / "pack.ps1").write_text("param([string]$Out)\n& $python -m pkg.build @args\n")
    res = scan_job(job(tmp_path, steps=[step("Pack", "pack.ps1 -NoOpen")]))
    hows = {s.how: s for s in res.settings}
    assert "env:TEAM_AGENT_DIR" in hows and hows["env:TEAM_AGENT_DIR"].folder_like
    assert "option:Pack:-Out" in hows and hows["option:Pack:-Out"].line == 1

def test_env_default_literal_and_computed(tmp_path): ...   # 'D:\\Out' kept; f'{X}\\Out' -> None
def test_fstring_path_gives_folder(tmp_path):
    # to_csv(f"Q:/Data/Reporting/daily_{c}.csv") -> PathLiteral folder "Q:\\Data\\Reporting", line 1
def test_non_folder_env_names_are_not_folder_like(tmp_path): ...   # CPLAN_PYTHON-like "TOOL_PYTHON" -> folder_like False
def test_missing_or_binary_files_are_skipped(tmp_path): ...
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** with `ast` for `.py` and line-based regexes for `.ps1`.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: find the settings and written-out paths in a job's scripts`

---

### Task 4: Recording what a run wrote

**Files:**
- Create: `control_center/delivery.py` (recording part)
- Modify: `control_center/state.py` (`written` files, `prune`)
- Test: `tests/test_delivery.py`, `tests/test_state.py`

**Interfaces:**
- Consumes: `ScanResult` (Task 3), `OutputRule` (Task 1). A post-check contributes the folder of its target (the part before the first wildcard).
- Produces:
  - `watched_folders(job: Job, scan: ScanResult) -> list[tuple[Path, str]]` - deduplicated (case-insensitive), in this order with these origins, exact: `"job folder"`, `"step folder"`, `"post-check"`, `"setting default"`, `"written in <file>"`, `"delivery target"` (each rule's `deliver_to` and `setting_folder`), `"added"` (`job.watch`).
  - `Written` (dataclass): `entries: list[dict]` (`{"path": str, "size": int, "mtime": str}`), `incomplete: str | None` (`"time"`, `"cap"`, or `"unreachable: <folder>, ..."`).
  - `record_written(folders: list[Path], since: datetime, skip: Path, *, depth: int = 4, budget: float = 30.0, cap: int = 1000, monotonic: Callable[[], float] = time.monotonic) -> Written` - mtime `>=` `since` (whole seconds), never below `skip`.
  - `StateStore.write_written(job_id: str, run_id: str, w: Written) -> None` to `state/written/<job_id>/<run_id>.json`; `StateStore.read_written(job_id, run_id) -> Written | None`; `prune` deletes the file with its run.

- [ ] **Step 1: Write the failing tests**

```python
def test_records_only_files_changed_since_start(tmp_path): ...   # old file (mtime set back) left out, new one in
def test_depth_and_cap(tmp_path): ...                            # depth 1 misses a/b/c.txt; cap 2 -> incomplete "cap"
def test_time_budget(tmp_path):
    ticks = iter([0, 0, 31, 31, 31])
    w = record_written([tmp_path], START, tmp_path / "state", monotonic=lambda: next(ticks))
    assert w.incomplete == "time"
def test_unreachable_folder_is_named(tmp_path):
    w = record_written([tmp_path / "gone"], START, tmp_path / "state")
    assert w.entries == [] and w.incomplete.startswith("unreachable:")
def test_state_folder_is_never_listed(tmp_path): ...
def test_watched_folders_origins(tmp_path): ...   # a job with step cwd, post glob, watch entry and a scan path -> origins as specified
```

`tests/test_state.py`: `test_written_round_trip_and_prune`.

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** with `os.scandir` walking breadth-first; any `OSError` on a folder adds it to the unreachable list and goes on.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: record the files a run wrote in its watched folders`

---

### Task 5: Delivering in the run

**Files:**
- Modify: `control_center/delivery.py` (delivery part), `control_center/runner.py` (`execute`, `run_step`, `run_job`), `control_center/commands.py` (`step_env`), `control_center/state.py` (`RunRecord.deliveries`)
- Test: `tests/test_delivery.py`, `tests/test_runner.py`, `tests/test_commands.py`

**Interfaces:**
- Consumes: Tasks 1, 2, 4.
- Produces:
  - `step_env(job, base, settings=None, overrides: Mapping[str, str] | None = None)` - `overrides` applied after `job.vars`.
  - `SettingPlan` (dataclass): `env: dict[str, str]`, `cmds: dict[int, str]` (step index -> command for this run), `targets: dict[int, Path]` (rule index -> target), `missing: list[str]` (`deliver_to` folders that do not exist).
  - `plan_settings(job: Job, run_start: datetime) -> SettingPlan` - for each non-copy rule: `target_folder(rule, run_start, None)`; `env:N` -> `env[N]`; `option:<step>:<flag>` -> `with_option` on that step's command; creates the dated subfolder when `deliver_to` exists.
  - `copy_into(src: Path, folder: Path, relative: Path, beat: Callable[[], None]) -> None` - creates `folder / relative.parent`, copies in 1 MiB chunks to `.<name>.cc-tmp` calling `beat()` between chunks, `os.replace`; removes the temp file on any error and re-raises.
  - `Delivery` (dataclass): `items: list[dict]` (`{"rule": int, "status": str, "target": str, "files": int, "reason": str}`), `missing_required: list[str]` (rule sources).
  - `deliver(job: Job, written: Written, run_start: datetime, plan: SettingPlan, beat: Callable[[], None]) -> Delivery` - copy rules: files of this run matching the rule -> `target_folder` (source date from the match) -> `copy_into`; missing `deliver_to` -> `failed`. Setting rules: files under the target -> `delivered`; else files under `setting_folder` -> `copy_into(target, path relative to setting_folder)` and `copied_instead`; else `not_produced`. A rule with nothing -> `not_produced`; when `required`, its source joins `missing_required`.
  - `RunRecord.deliveries: list[dict]` (default `[]`, read with `d.get("deliveries", [])`).
  - Runner order: pre-checks -> `plan_settings`; `plan.missing` -> `finish("skipped", "delivery folder missing: " + ", ".join(missing))` -> steps (with `plan.cmds` and `overrides=plan.env`) -> `record_written` (also after a failed or cancelled step; never after skipped/no_new_data) and `store.write_written` (an `OSError` is printed, never fails the run) -> post-checks -> `deliver` -> `missing_required` -> `finish("failed", "exited 0 but did not write: " + "; ".join(...))` -> seen hashes -> `finish("succeeded")`. Delivery problems never change the outcome.
  - `run_job`: after the existing notification, if any item is `failed`: `platform.notify(f"{job.name}: output not delivered", "; ".join(reasons))`.

- [ ] **Step 1: Write the failing tests**

```python
def test_copy_rule_delivers_newest_only(tmp_path): ...       # second run overwrites same name, other files in target untouched
def test_history_goes_to_dated_subfolder(tmp_path): ...      # {YYYY}_{MM}, shift 1, run 2027-01-15 -> T\2027_02\a.csv
def test_copy_into_locked_target_keeps_old_file(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "replace", raise_permission_error)
    # deliver -> item status "failed", reason mentions the target, old file content unchanged, no *.cc-tmp left
def test_missing_deliver_to_is_failed_not_created(tmp_path): ...
def test_setting_rule_env_reaches_step(tmp_path): ...        # runner with FakePlatform, step echoes %OUT_DIR% -> target path
def test_setting_rule_option_is_spliced(tmp_path): ...
def test_setting_ignored_is_copied_instead(tmp_path): ...    # step writes under setting_folder\r\2027_02\x.csv -> target\r\2027_02\x.csv
def test_required_rule_not_produced_fails_run(tmp_path): ... # outcome failed, reason "exited 0 but did not write: ..."
def test_missing_setting_folder_skips_run(tmp_path): ...     # outcome skipped, no step ran
def test_delivery_failure_keeps_succeeded_and_notifies(tmp_path): ...
def test_failed_step_still_records_written(tmp_path): ...
def test_long_copy_beats(tmp_path): ...                      # 3 MiB file -> beat called >= 3 times
```

- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** as in Interfaces.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: deliver outputs by setting or copy during the run`

---

### Task 6: Deliver again, and the board cue's data

**Files:**
- Modify: `control_center/delivery.py` (`redeliver`), `control_center/__main__.py` (`deliver` command), `control_center/server.py` (`POST /api/runs/<job>/<run>/deliver`)
- Test: `tests/test_delivery.py`, `tests/test_cli.py`, `tests/test_server.py`

**Interfaces:**
- Consumes: Tasks 4, 5.
- Produces:
  - `redeliver(cfg: Config, job_id: str, run_id: str, store: StateStore, platform: Platform, now: Callable[[], datetime] = datetime.now) -> RunRecord | None` - takes the job lock (and group lock) as `run_job` does, returns None when busy; re-runs `deliver` for the rules whose item is `failed`, from the run's recorded `written` and the record's `started`; replaces those items in `rec.deliveries`, saves the record, notifies like Task 5 when still failing.
  - CLI: `control-center.cmd deliver <job> <run_id>`; exit 0 when nothing is left failed, 1 otherwise.
  - `POST /api/runs/<job>/<run>/deliver` -> 404 unknown run; 400 `"nothing to deliver again"` when no item is `failed` or the run's written list is gone; 409 when the job or group lock is busy (same probe as `_start`); else `spawn_detached([... "deliver", job, run])` and 202 `{"started": true}`.
  - The board needs no new field: `JobStatus.last.to_dict()` carries `deliveries`.

- [ ] **Step 1: Write the failing tests** - `test_redeliver_retries_only_failed_items`, `test_redeliver_busy_lock_returns_none`, `test_cli_deliver_exit_codes`, `test_deliver_again_endpoint_spawns` (fake `spawn_detached` records the argv), `test_deliver_again_refuses_without_failed_items`, `test_deliver_again_needs_good_host`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: deliver again without re-running the job`

---

### Task 7: Outputs API

**Files:**
- Modify: `control_center/server.py` (`GET /api/jobs/<job>/outputs`, `POST /api/jobs/<job>/outputs/preview`), `control_center/delivery.py` (`propose_setting_folder`, `later_step_reads`)
- Test: `tests/test_server.py`, `tests/test_delivery.py`

**Interfaces:**
- Consumes: Tasks 2-5. Rules are saved by the page through the existing `PUT /api/config/jobs/<id>` (whole job, version-checked).
- Produces:
  - `propose_setting_folder(written: Written, found_in: Path) -> Path` - deepest folder containing every entry below the watched folder `found_in`.
  - `later_step_reads(job: Job, scan: ScanResult, setting_step: int, folder: Path) -> bool` - a `PathLiteral` of a step after `setting_step` at or below `folder` (case-insensitive).
  - `GET /api/jobs/<job>/outputs` -> `{"run_id": str|null, "written": [entry...], "incomplete": str|null, "watched": [{"folder", "origin"}], "settings": [{"how", "name", "default", "file", "line", "folder_like"}], "paths": [{"folder", "file", "line"}], "rules": [{"index", "status", "target", "reason"}]}` (latest run with a written list; statuses from that run's `deliveries`).
  - `POST /api/jobs/<job>/outputs/preview` body `{"rule": {raw rule}, "index": int|null}` -> `{"target": str, "generalized": str, "date_note": str|null, "setting_folder": str|null, "moves": [paths], "later_step_reads": bool, "replaces_post": [int], "conflict": str|null, "suggested_how": str}`. `generalized` = `generalize(source)`; `date_note` = `"matches each month's folder"` / `"each day's folder"` / `"each year's folder"` by the widest date part; `setting_folder` = the rule's, else the literal default, else `propose_setting_folder`; `moves` = latest written entries below it; `replaces_post` = indexes of post-checks whose target is at or below the setting folder; `conflict` = `"<how> is already used by output <n>"`; `suggested_how` = the first setting whose current value (job `vars`, else literal default) is a folder containing the source, else `"copy"` - and `"copy"` whenever `later_step_reads` (the owner's default: write directly where a setting is linked). `settings` in the GET answer are sorted folder-like first.

- [ ] **Step 1: Write the failing tests** - `test_outputs_lists_latest_written_and_watched`, `test_outputs_before_any_run`, `test_preview_target_and_date_note`, `test_preview_proposes_common_folder` (`_Reports\A\2027_02\a.csv`, `_Reports\B\2027_02\b.csv` -> `_Reports`), `test_preview_later_step_reads`, `test_preview_replaces_post_check`, `test_preview_conflict`, `test_outputs_needs_good_host`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** The scan runs per request (files are small); a scan error is a 200 with empty `settings`/`paths`.
- [ ] **Step 4: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `feat: outputs API with preview for the delivery dialog`

---

### Task 8: The page

**Files:**
- Modify: `control_center/static/index.html`
- Test: `tests/test_static.py`

**Interfaces:**
- Consumes: Task 6 and 7 endpoints; `GET /api/config` + `PUT /api/config/jobs/<id>` for saving rules and watch folders; existing `pick-folder`, `ask()`, `toast()`, `el()`.
- Produces: in the job panel a section `#outputs` (heading **Outputs**): one row per rule (source, **Deliver to** folder, how - `copy` or `setting: <name>` - and the last status; **Deliver again** on `failed`); "written out in `<file>`, line N" for copy-only outputs; the written list grouped by folder with a tick per file and folder (collapsed, "Written by the latest run (N files)"); the incomplete note; watched folders with origin and **Add folder to watch**; the empty state text. Dialog `#output-dialog`: the fields of Global Constraints with live preview from the preview endpoint; for a setting, the direct-write sentence, "These N files move too:", the setting folder with its parent levels to choose, the forced-copy sentence when `later_step_reads`, the always-on hint, the post-checks it replaces; saving removes `replaces_post` entries from the job's `post`, sets `required` when any were removed, and PUTs the job. `jobFromForm()` copies `outputs` and `watch` from the edited job's raw dict. Board and panel show "Succeeded - N output(s) not delivered" with the warning cue when the last run has `failed` items. Test-install Run confirmation appends the delivery targets.

- [ ] **Step 1: Write the failing tests** (string and structure checks, as the existing static tests do): the exact copy strings of Global Constraints are present; `#outputs` and `#output-dialog` exist; `jobFromForm` source contains `raw.outputs` and `raw.watch` carried over; the page calls `/outputs/preview` and `/deliver`; no new colour literal outside the design-system variables.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement**, design-system classes only (white dominant, greys for layout, red and bronze as small accents).
- [ ] **Step 4: Check in the browser** with `python3 scripts/demo.py` data served on a scratch port: tick an output, save, run, see the status; **Edit job** and save, then confirm the rule is still in `jobs.toml`. No console errors.
- [ ] **Step 5: Rebuild installer, run** `python3 -m pytest -q` - all pass.
- [ ] **Step 6: Commit** - `feat: Outputs section and delivery dialog in the page`

---

### Task 9: Demo data, README and the guide

**Files:**
- Modify: `scripts/demo.py` (one demo job with a copy rule, one with a setting rule, a run with a written list and one `failed` delivery), `README.md` (section "Outputs": watching, rules, copy vs setting, history and dates, failures and **Deliver again**, the `group` advice for jobs writing into one folder, going back to `main` means removing `outputs`/`watch`), `control_center/static/guide.html` (a short chapter "Deliver outputs" with anchor `outputs`; a context link from the Outputs heading), `scripts/guide_stage.py` and `scripts/guide-shots/shots.mjs` (one screenshot `shot-NN-outputs.png` of the delivery dialog from demo data)
- Test: `tests/test_guide.py`, `tests/test_guide_images.py`, `tests/test_static.py`

- [ ] **Step 1: Write the failing tests** - guide has `id="outputs"` and the new image is referenced; the page links to `/guide#outputs`; every image in `static/guide/img/` is used.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement**; look at the new screenshot (demo paths only, no user name, no development-machine path).
- [ ] **Step 4:** `bash scripts/check_public_safe.sh --tree`; rebuild installer and confirm it stays under the 2.5 MB budget; `python3 -m pytest -q` - all pass.
- [ ] **Step 5: Commit** - `docs: outputs in the README, the guide and the demo`
