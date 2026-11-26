# Control Center Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local, stdlib-only Python app for a Windows virtual desktop that schedules the owner's recurring data jobs through Windows Task Scheduler, checks pre- and postconditions, runs jobs with logged steps, reminds of due runs, and shows everything on a page served from 127.0.0.1.

**Architecture:** A package `control_center/` with pure-logic modules (config, periods, checks, state, commands, runner, status, remind, scheduler) and one Windows adapter module behind a `Platform` protocol, so all logic is tested on any OS with a fake platform. A CLI (`python -m control_center serve|run|remind|sync-schedules|init`) is what both the owner and Task Scheduler call. A generated, pure-ASCII `install_control_center.py` carries every file to the work machine by copy and paste.

**Tech Stack:** Python 3.11+ standard library (`tomllib`, `http.server`, `subprocess`, `dataclasses`, `json`), vanilla HTML/JS, the organisation's design-system CSS; pytest for tests only; PowerShell 5.1 for Task Scheduler, notifications and shortcuts.

**Spec:** `docs/superpowers/specs/2026-11-26-control-center-design.md`

## Global Constraints

- Runtime: Python >= 3.11, standard library only. pytest is a dev dependency, never imported by `control_center/`.
- Every file the installer ships is pure ASCII. Non-ASCII glyphs in the UI are HTML entities (`&#10003;`, `&#10007;`, `&#9679;`).
- Never in the repo: the organisation's name (also as part of a word), person identifiers, absolute local paths, `jobs.toml`, `state/`. `.gitignore` gets `jobs.toml` and `state/`. The pre-commit hook (`scripts/check_public_safe.sh`) must pass on every commit.
- Server binds `127.0.0.1` only; default port `8790`.
- Scheduled task names start with `CC-`; nothing else in Task Scheduler is ever modified or deleted.
- Generated PowerShell must run on Windows PowerShell 5.1; it sets `$ErrorActionPreference = 'Continue'` and passes `-ErrorAction Stop` to cmdlets it relies on (lesson from the probe).
- Outcome strings, exactly: `running`, `succeeded`, `failed`, `skipped`, `no_new_data`, `cancelled`, `interrupted`.
- Fixed values: heartbeat every 30 s; lock/record stale after 3 min; keep newest 50 runs per job; UI polls every 2 s while a run is active, else 30 s; log tail 500 lines; `http_reachable` timeout 20 s; task `ExecutionTimeLimit` 6 h.
- Child processes on Windows start with `CREATE_NO_WINDOW`; scheduled tasks call `pythonw.exe` next to the configured interpreter when it exists, else `python.exe`.
- UI: design-system CSS only (`--grey-*`, `--primary`, `--bronze-*`, `.ds-*` classes); white dominates, greys carry layout, red and bronze are small accents. No Tailwind/Bootstrap/Material, no CDN.
- Code, comments, docs, commit messages in English.

## Review Focus

1. **Paths with spaces or parentheses** (the OneDrive folder is `OneDrive - <Org>`; user profiles can contain spaces) in `conda_root`, script paths and globs → commands are quoted and still run; globs still match. Test in Task 5 and Task 3.
2. **Job output that is not UTF-8** (cp1252/cp850 console bytes, umlauts) → log tail and `expect_output` decode with replacement and never raise. Test in Task 6 and Task 10.
3. **A run that crosses midnight or a month boundary** → it counts for the period it started in; the next period is not marked done. Test in Task 7.
4. **Malformed `jobs.toml`** (TOML syntax error, duplicate job id, unknown check name, time `7:30`, unknown placeholder) → `ConfigError` naming the job and field; `serve` shows the message on the page instead of crashing; a scheduled `run` notifies it. Tests in Task 1 and Task 9.
5. **A foreign web page POSTing to `127.0.0.1:8790`** (CSRF against a local server) → state-changing requests without header `X-Control-Center: 1` get 403. Test in Task 10.

---

## File Structure

```
control_center/
  __init__.py          version string only
  __main__.py          CLI (Task 9)
  config.py            jobs.toml -> dataclasses, placeholders, save_schedule (Task 1)
  periods.py           business days, periods, attempt times (Task 2)
  checks.py            pre/postconditions, fingerprints (Task 3)
  state.py             run records, logs, locks, seen, retention (Task 4)
  commands.py          step -> command line, conda wrapping (Task 5)
  runner.py            one run end to end (Task 6)
  status.py            due state, job status, schedule text (Task 7)
  remind.py            reminder summary (Task 7)
  platform.py          Platform protocol, TaskSpec, WindowsPlatform, PosixPlatform (Task 8)
  scheduler.py         desired tasks, sync (Task 8)
  server.py            HTTP server + JSON API (Task 10)
  static/index.html    the page (Task 11)
  static/design-system.css   vendored, ASCII-escaped (Task 11)
jobs.example.toml      placeholders only (Task 1)
control-center.cmd     generated by the installer, not in the repo (Task 12)
scripts/installer_lib.py, scripts/build_installer.py, scripts/vendor_design_css.py
tests/fakes.py         FakePlatform, make_config helper (Task 1, extended in Task 8)
tests/test_<module>.py one per module
```

---

### Task 1: Config loading

**Files:**
- Create: `control_center/__init__.py`, `control_center/config.py`, `jobs.example.toml`, `tests/fakes.py`, `tests/test_config.py`
- Modify: `.gitignore` (add `jobs.toml`, `state/`)

**Interfaces:**
- Produces:
  - `class ConfigError(ValueError)`
  - `@dataclass(frozen=True) class Check: check: str; target: str; kind: str = "blocking"` — `check` in `{"new_file","files_local","exists","http_reachable","modified"}`, `kind` in `{"blocking","input"}`; `target` is the glob/path/url after placeholder expansion.
  - `@dataclass(frozen=True) class Step: name: str; cmd: str; expect_output: str | None = None`
  - `@dataclass(frozen=True) class Schedule: kind: str; days: str | None = None; n: int | None = None; times: tuple[str, ...] = ()` — `kind` in `{"manual","days","business_day","day"}`; `days` in `{"business","daily"}` for kind `days`; `times` as `"HH:MM"`.
  - `@dataclass(frozen=True) class Job: id: str; name: str; cwd: Path; period: str; schedule: Schedule; steps: tuple[Step, ...]; pre: tuple[Check, ...]; post: tuple[Check, ...]; vars: dict[str, str]; group: str | None; follow_up: str; remind_from_day: int | None`
  - `@dataclass(frozen=True) class Settings: projects: str; conda_root: Path; conda_env: str; conda_python: Path; remind_at: str; port: int; holidays: frozenset[date]; onedrive: str`
  - `@dataclass(frozen=True) class Config: path: Path; settings: Settings; jobs: tuple[Job, ...]` with `def job(self, job_id: str) -> Job` (raises `ConfigError`)
  - `def load_config(path: Path, env: Mapping[str, str] | None = None) -> Config`
  - `def parse_schedule(value: object, where: str) -> Schedule` — accepts `'manual'` or a table `{days=..., times=[...]}`, `{business_day=N, times=[...]}`, `{day=N, times=[...]}`
  - `def format_schedule(s: Schedule) -> str` — one-line TOML, e.g. `{ days = 'business', times = ['07:30', '09:00'] }`
  - `def save_schedule(path: Path, job_id: str, schedule: Schedule) -> None`
  - `tests/fakes.py`: `def write_config(tmp_path: Path, jobs_toml: str, settings_extra: str = "") -> Path` writes a minimal valid `jobs.toml` (settings with `projects = '<tmp_path>'`) plus the given job blocks.

Check tables in TOML use `glob`, `path` or `url` as the key for the target (`{ check = 'modified', glob = '...' }`, `{ check = 'exists', path = '...' }`, `{ check = 'http_reachable', url = '...' }`); the loader maps whichever is present to `Check.target`.

Placeholders: `{projects}`, `{conda_python}`, `{onedrive}` in `cwd`, check targets, `vars` values and `steps[].cmd`; `%NAME%` expands from `env` (default `os.environ`) in all settings and those fields. `conda_python = <conda_root>\envs\<conda_env>\python.exe` (use `Path` joins). `onedrive` = env `OneDriveCommercial`, else `OneDrive`, else `""`; `{onedrive}` in a field while it is `""` is a `ConfigError`. `period` must be `day` or `month`. Times must match `^\d{2}:\d{2}$` and be valid. Unknown placeholder `{x}` is an error.

`save_schedule` replaces exactly the one line starting with `schedule` (after optional spaces) inside the `[[job]]` block whose `id` matches, preserving every other line and comment byte for byte; if the job has no such line, insert it after the `id` line. The example file documents "keep `schedule` on one line".

- [ ] **Step 1: Write the failing tests** in `tests/test_config.py`:
  - `test_loads_example_shape`: a config with one job of each schedule form loads; `cfg.job("cplan").schedule == Schedule("days", "business", None, ("07:30","09:00","11:00"))`; `cfg.job("brightcove").schedule == Schedule("business_day", None, 1, ("18:00",))`; manual → `Schedule("manual")`.
  - `test_placeholders_expand`: `cwd = '{projects}\\cplan'` → `cfg.job("cplan").cwd == Path(tmp_path) / "cplan"` (build expectation with the same separator the loader uses); `vars = { CPLAN_PYTHON = '{conda_python}' }` → value ends with `python.exe` and contains `envs`; `%LOCALAPPDATA%` from the passed `env` mapping.
  - `test_onedrive_resolution`: env with `OneDriveCommercial="X"` and `OneDrive="Y"` → `settings.onedrive == "X"`.
  - Review Focus 4 — `test_config_errors` (parametrized): TOML syntax error; duplicate `id`; `check = 'bogus'`; `times = ['7:30']`; `period = 'week'`; `{unknown}`; `{onedrive}` with no OneDrive env → each raises `ConfigError` whose message contains the job id and the offending field name.
  - `test_save_schedule_roundtrip`: save `Schedule("days","daily",None,("06:00",))` for job `geduld`; reload equals it; every line outside that one is unchanged, including a comment line placed inside the job block.
  - `test_example_file_parses`: `jobs.example.toml` loads with `env={"OneDriveCommercial": "O", "LOCALAPPDATA": "L"}`.
- [ ] **Step 2:** Run `python -m pytest tests/test_config.py -q` — expected: FAIL (module missing).
- [ ] **Step 3:** Implement `control_center/config.py` with the interfaces above; write `jobs.example.toml` with `[settings]` (`projects = 'X:\path\to\Projects'`, `conda_root = '%LOCALAPPDATA%\Anaconda'`, `conda_env = 'Analytics'`, `remind_at = '08:30'`, `port = 8790`, `holidays = []`) and the four jobs exactly as in spec §5/§6.2 (CPLAN daily, GEDULD monthly with `remind_from_day = 5`, Brightcove monthly from `{projects}\brightcove_ori`, CPLAN stop servers `schedule = 'manual'`, `group = 'cplan'` on both CPLAN jobs). Steps use relative script paths as in spec §5. Add `.gitignore` entries.
- [ ] **Step 4:** Run `python -m pytest tests/test_config.py -q` — expected: PASS.
- [ ] **Step 5:** Commit: `git add control_center tests jobs.example.toml .gitignore && git commit -m "Add config loading for jobs.toml"`

---

### Task 2: Periods and attempt times

**Files:**
- Create: `control_center/periods.py`, `tests/test_periods.py`

**Interfaces:**
- Consumes: `Schedule` (Task 1).
- Produces:
  - `def is_business_day(d: date, holidays: frozenset[date]) -> bool` — Mon–Fri and not in holidays.
  - `def nth_business_day(year: int, month: int, n: int, holidays: frozenset[date]) -> date`
  - `def period_start(period: str, at: datetime) -> datetime` — `day`: `at` at 00:00; `month`: 1st of month at 00:00.
  - `def is_attempt_day(schedule: Schedule, d: date, holidays) -> bool` — `days/business`: business day; `days/daily`: always; `business_day N`: `d == nth_business_day(...)`; `day N`: `d.day == N`; `manual`: never.
  - `def attempts_on(schedule: Schedule, d: date, holidays) -> list[datetime]` — `[]` unless attempt day, else one datetime per `times`, sorted.
  - `def next_attempt(schedule: Schedule, after: datetime, holidays) -> datetime | None` — first attempt strictly after `after`, searching at most 62 days ahead.

- [ ] **Step 1: Write the failing tests:**
  - `test_nth_business_day`: `nth_business_day(2026, 2, 1, frozenset()) == date(2026, 2, 2)` (Feb 1 2026 is a Sunday); with holiday `2026-02-02` → `date(2026, 2, 3)`.
  - `test_attempts_business_days`: Saturday → `[]`; Monday with times `07:30,09:00,11:00` → three datetimes in order.
  - `test_attempts_day_n`: `day = 31` in a 30-day month → no attempt that month (no error).
  - `test_next_attempt`: Friday 12:00 with business-days 07:30 → Monday 07:30; `manual` → `None`.
  - `test_period_start`: month period at `2026-03-15 10:00` → `2026-03-01 00:00`.
- [ ] **Step 2:** `python -m pytest tests/test_periods.py -q` — FAIL.
- [ ] **Step 3:** Implement `control_center/periods.py`.
- [ ] **Step 4:** `python -m pytest tests/test_periods.py -q` — PASS.
- [ ] **Step 5:** Commit: `git commit -am "Add business-day and attempt-time rules"` (add the new files first).

---

### Task 3: Checks

**Files:**
- Create: `control_center/checks.py`, `tests/test_checks.py`

**Interfaces:**
- Consumes: `Check` (Task 1).
- Produces:
  - `@dataclass class CheckResult: check: str; target: str; kind: str; ok: bool; detail: str; fingerprints: list[str] = field(default_factory=list)` (+ `to_dict()`)
  - `def fingerprint(p: Path) -> str` — `f"{p.name}|{size}|{int(mtime)}"`
  - `def expand_glob(target: str, cwd: Path) -> list[Path]` — relative targets resolve against `cwd`; uses `glob.glob(..., recursive=False)`; brackets in literal path segments are escaped with `glob.escape` for the non-wildcard part (paths like `Projects (old)` must match).
  - `def evaluate_pre(checks: Sequence[Check], cwd: Path, seen: set[str], *, is_cloud_only: Callable[[Path], bool], http_get: Callable[[str, float], int | None]) -> list[CheckResult]` — evaluates all, never short-circuits. `http_get` returns a status code or `None` on no answer.
  - `def evaluate_post(checks: Sequence[Check], cwd: Path, run_started: datetime) -> list[CheckResult]`
  - `def default_http_get(url: str, timeout: float) -> int | None` — `urllib.request` with the system proxy; an `HTTPError` counts as an answer (returns its code).
  - `def unmet(results, kind: str) -> list[CheckResult]`

Detail texts (shown in the UI): `new_file` unmet → `"no new file for <glob>"`; `files_local` unmet → `"<n> file(s) only in the cloud: <first name>"` or `"no file matches <glob>"`; `exists` → `"missing: <path>"`; `http_reachable` → `"no answer from <url>"`; `modified` unmet → `"not written by this run: <glob>"`.

- [ ] **Step 1: Write the failing tests:**
  - `test_new_file_detects_unseen_even_if_older`: file with mtime 2020 and fingerprint not in `seen` → ok; same fingerprint in `seen` → not ok with detail `no new file for ...`; result carries the fingerprints of matched new files.
  - `test_files_local`: fake `is_cloud_only` flags one of two files → not ok, detail mentions `1 file(s) only in the cloud`.
  - `test_http_reachable`: `http_get` returning `404` → ok; returning `None` → not ok.
  - `test_all_checks_evaluated`: three failing checks → three results.
  - `test_modified_post`: file touched after `run_started` → ok; untouched → `not written by this run`.
  - Review Focus 1 — `test_glob_with_spaces_and_parentheses`: directory `OneDrive - Org (x)/Input/a.csv`, absolute glob `<tmp>/OneDrive - Org (x)/Input/*.csv` → one match.
- [ ] **Step 2:** `python -m pytest tests/test_checks.py -q` — FAIL.
- [ ] **Step 3:** Implement `control_center/checks.py`.
- [ ] **Step 4:** `python -m pytest tests/test_checks.py -q` — PASS.
- [ ] **Step 5:** Commit: `git commit -m "Add precondition and postcondition checks"`.

---

### Task 4: State store — records, logs, locks, seen, retention

**Files:**
- Create: `control_center/state.py`, `tests/test_state.py`

**Interfaces:**
- Produces:
  - `HEARTBEAT_EVERY = timedelta(seconds=30)`, `STALE_AFTER = timedelta(minutes=3)`, `KEEP_RUNS = 50`
  - `def machine_id(computer_name: str) -> str` — first 8 hex chars of SHA-256 of the name.
  - `@dataclass class StepResult: name: str; status: str = "pending"; exit_code: int | None = None; started: str | None = None; ended: str | None = None` — status in `{"pending","running","ok","failed","not_run"}`.
  - `@dataclass class RunRecord: job_id: str; run_id: str; trigger: str; machine: str; pid: int; started: datetime; heartbeat: datetime; outcome: str = "running"; ended: datetime | None = None; reason: str = ""; steps: list[StepResult]; checks: list[dict]` with `to_dict()` / `from_dict()`; datetimes as ISO strings.
  - `class Lock` with `refresh(now: datetime) -> None`, `release() -> None`.
  - `class StateStore(root: Path, machine: str, pid_alive: Callable[[int], bool])`:
    - `new_run(job_id: str, trigger: str, step_names: list[str], pid: int, now: datetime) -> RunRecord` — `run_id = now.strftime("%Y%m%d-%H%M%S")`, suffix `-2`, `-3` if taken.
    - `save(rec: RunRecord) -> None` — atomic write (temp file + `os.replace`); when `rec.outcome == "no_new_data"`, delete older `no_new_data` records of that job; then `prune(job_id)`.
    - `runs(job_id: str, now: datetime) -> list[RunRecord]` — newest first; a `running` record whose heartbeat is stale (older than `STALE_AFTER`, or same machine and `pid_alive(pid)` is false) is returned with `outcome="interrupted"` (not rewritten on disk).
    - `get(job_id: str, run_id: str, now: datetime) -> RunRecord`
    - `log_path(job_id: str, run_id: str) -> Path` — `state/logs/<job>/<run_id>.log`
    - `acquire(name: str, pid: int, now: datetime) -> Lock | None` — lock file `state/locks/<name>.lock` (JSON: machine, pid, heartbeat); create with `open(..., "x")`; an existing stale lock (same rule as records) is replaced; returns `None` if held.
    - `read_seen(job_id) -> set[str]`, `write_seen(job_id, fingerprints: set[str]) -> None` — union with existing.
    - `cancel_requested(job_id, run_id) -> bool`, `request_cancel(job_id, run_id) -> None` — flag file `state/cancel/<job>-<run_id>`.
    - `last_remind() -> datetime | None`, `set_last_remind(at: datetime) -> None`
    - `prune(job_id: str) -> None` — keep newest `KEEP_RUNS` records and their logs.

- [ ] **Step 1: Write the failing tests:**
  - `test_record_roundtrip`, `test_run_id_collision_suffix`.
  - `test_interrupted_when_pid_gone_same_machine` (fake `pid_alive=False`, fresh heartbeat) → `interrupted`.
  - `test_foreign_machine_running_is_trusted_until_heartbeat_stale`: record from machine `"other"` with heartbeat 1 min old → `running`; 4 min old → `interrupted`.
  - `test_lock_exclusive_and_stale_takeover`: second `acquire` → `None`; after `pid_alive=False` → acquired; after release → acquired.
  - `test_no_new_data_keeps_only_latest`, `test_prune_keeps_50_and_deletes_logs`.
  - `test_seen_union`, `test_cancel_flag`.
- [ ] **Step 2:** `python -m pytest tests/test_state.py -q` — FAIL.
- [ ] **Step 3:** Implement `control_center/state.py`.
- [ ] **Step 4:** `python -m pytest tests/test_state.py -q` — PASS.
- [ ] **Step 5:** Commit: `git commit -m "Add file-based state store with locks and heartbeat"`.

---

### Task 5: Step command lines

**Files:**
- Create: `control_center/commands.py`, `tests/test_commands.py`

**Interfaces:**
- Consumes: `Step`, `Settings` (Task 1).
- Produces:
  - `def quote(arg: str) -> str` — wraps in double quotes when it contains a space, `(`, `)`, `&` or `^`; otherwise unchanged.
  - `def inner_command(step: Step) -> str` — first token ends with `.ps1` → `powershell -NoProfile -ExecutionPolicy Bypass -File <quoted script> <rest>`; ends with `.py` → `python <quoted script> <rest>`; otherwise the command unchanged. The rest of the command line is passed through verbatim. Tokenise the first token only: a leading double-quoted token is honoured.
  - `def build_command(step: Step, settings: Settings) -> str` — `cmd /c "call <quoted conda.bat> activate <env> && <inner>"` where `conda.bat = settings.conda_root / "condabin" / "conda.bat"`. The outer `"..."` around the whole `/c` payload is required so `cmd` keeps inner quotes (cmd's quote-stripping rule: with `/c "<payload>"`, cmd strips the first and last quote only).
  - `def step_env(job: Job, base: Mapping[str, str]) -> dict[str, str]` — `base` + `job.vars` + `PYTHONUNBUFFERED=1` + `PYTHONIOENCODING=utf-8`.

- [ ] **Step 1: Write the failing tests:**
  - `test_ps1`: `Step("Refresh","refresh.ps1 -NoStudio")` → inner `powershell -NoProfile -ExecutionPolicy Bypass -File refresh.ps1 -NoStudio`.
  - `test_py`: `Step("x","UnifiedPipeline/scripts/1_cms_metadata.py")` → `python UnifiedPipeline/scripts/1_cms_metadata.py`.
  - `test_build_command_exact`: conda_root `C:\A\Anaconda`, env `Analytics` → `cmd /c "call C:\A\Anaconda\condabin\conda.bat activate Analytics && python s.py"` (build the expected string with the same `Path` → `str` conversion the code uses, so the test passes on POSIX too).
  - Review Focus 1 — `test_spaces_are_quoted`: conda_root `D:\Tools\A B (x)\Anaconda` and script `my dir\run.ps1` given as `"my dir\run.ps1" -X` → both appear quoted exactly once.
  - `test_step_env`: `vars` applied, `PYTHONUNBUFFERED == "1"`.
- [ ] **Step 2:** `python -m pytest tests/test_commands.py -q` — FAIL.
- [ ] **Step 3:** Implement `control_center/commands.py`.
- [ ] **Step 4:** `python -m pytest tests/test_commands.py -q` — PASS.
- [ ] **Step 5:** Commit: `git commit -m "Build step command lines with conda activation"`.

---

### Task 6: Runner

**Files:**
- Create: `control_center/runner.py`, `tests/test_runner.py`, `control_center/platform.py` (only the `Platform` Protocol and the `TaskTrigger`/`TaskSpec` dataclasses exactly as listed in Task 8's Interfaces; Task 8 adds the implementations)
- Modify: `tests/fakes.py` (add `FakePlatform` implementing the full `Platform` Protocol; methods not used yet record their calls in lists)

**Interfaces:**
- Consumes: Tasks 1–5.
- Produces:
  - `def run_job(cfg: Config, job_id: str, trigger: str, store: StateStore, platform: Platform, *, now: Callable[[], datetime] = datetime.now, build: Callable[[Step, Settings], str] = build_command, http_get=default_http_get, poll_seconds: float = 1.0) -> RunRecord | None`
  - Returns `None` (and writes no record) when: `trigger == "scheduled"` and the job already has a `succeeded` run since `period_start(job.period, now())`; or `trigger == "scheduled"` and today is not an attempt day (`is_attempt_day`); or the job lock or its group lock (`group-<group>`) is held — in that case it prints one line to stdout and exits.
  - Flow per spec §6.3, steps 2–9. Precondition outcomes: any unmet `input` → `no_new_data` (reason lists details, no notification); else any unmet `blocking` → `skipped` (notify). Steps: `subprocess.Popen(build(step, settings), cwd=job.cwd, env=step_env(...), stdout=log, stderr=subprocess.STDOUT, shell=(os.name != "nt"), creationflags=CREATE_NO_WINDOW on nt)`; a header line `=== <step name> ===` is written to the log before each step. Poll every `poll_seconds`: refresh heartbeat and locks every 30 s, save record; on `store.cancel_requested` → `platform.kill_tree(pid)` → outcome `cancelled`. `expect_output`: read the log bytes written during this step, decode UTF-8 with `errors="replace"`, require the text. Postconditions after the last step. On success: `store.write_seen(job_id, fingerprints from new_file results)`. Notifications per spec §6.3 step 8: title `"<job name>: <outcome>"`, body = reason or `"<n> steps in <m> min"`. Locks are always released (`finally`).
  - Reasons (exact): failing step → `"step <i>/<n> '<name>' exited with <code>"`; missing expected output → `"step <i>/<n> '<name>': output lacks '<text>'"`; postcondition → `"exited 0 but did not write: <detail>; ..."`; cancelled → `"cancelled by user"`.

Test jobs use real subprocesses with `build=lambda step, s: step.cmd` and commands `f'{sys.executable} -c "..."'`, `cwd=tmp_path`, `poll_seconds=0.05`.

- [ ] **Step 1: Write the failing tests:**
  - `test_success_writes_seen_and_notifies_on_scheduled`.
  - `test_failing_step_marks_rest_not_run`: step 2 of 3 exits 2 → `failed`, steps `ok, failed, not_run`, reason exact.
  - `test_expect_output_missing_fails`, `test_exit0_without_output_fails_postcondition` (anti-goal 1).
  - `test_input_precondition_gives_no_new_data_without_notification`; `test_blocking_precondition_skips_and_notifies`.
  - `test_scheduled_already_done_returns_none`; `test_manual_runs_even_if_done`; `test_business_day_schedule_not_today_returns_none`.
  - `test_lock_held_returns_none`; `test_group_lock_blocks_second_cplan_job`.
  - `test_cancel_kills_and_records_cancelled` (step sleeps 30 s; request cancel from a thread after 0.3 s; `FakePlatform.kill_tree` kills via `os.kill` so the test ends).
  - Review Focus 2 — `test_non_utf8_output_does_not_crash`: step writes `b"Gr\xfc\xdfe RESULT: all files current\n"` to stdout, `expect_output="RESULT: all files current"` → `succeeded`.
- [ ] **Step 2:** `python -m pytest tests/test_runner.py -q` — FAIL.
- [ ] **Step 3:** Implement `control_center/runner.py`.
- [ ] **Step 4:** `python -m pytest tests/test_runner.py -q` — PASS.
- [ ] **Step 5:** Commit: `git commit -m "Add job runner"`.

---

### Task 7: Due state, job status, reminders

**Files:**
- Create: `control_center/status.py`, `control_center/remind.py`, `tests/test_status.py`, `tests/test_remind.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces:
  - `@dataclass class DueState: state: str; detail: str = ""` — state in `{"manual","not_due","due","overdue","done","no_new_data"}`.
  - `def due_state(job: Job, runs: list[RunRecord], now: datetime, holidays) -> DueState` — rules (spec §6.6):
    - `manual` schedule → `manual`.
    - a `succeeded` run with `started >= period_start(job.period, now)` → `done`.
    - a `running` run started in the current period → `due` (detail `"running"`), never `overdue`.
    - `period == "day"`: today not an attempt day, or `now` before the first attempt → `not_due`; before the last attempt → `due`; after it: if every scheduled run started today is `no_new_data` → `no_new_data` (detail `"no export today"`), else `overdue`.
    - `period == "month"` and schedule `business_day`/`day`: before the first attempt on that date this month → `not_due`; on that date before its last attempt → `due`; afterwards → `overdue`.
    - `period == "month"` and schedule `days`: `due` from the 1st; `overdue` from `remind_from_day` if set; detail = unmet input check detail of the latest record if it is `no_new_data`.
  - `def schedule_text(s: Schedule) -> str` — `"manual"`, `"workdays 07:30 (+2)"`, `"daily 06:00"`, `"1st business day 18:00"`, `"day 3, 18:30"`.
  - `@dataclass class JobStatus: job_id: str; name: str; schedule: str; due: DueState; last: RunRecord | None; running: RunRecord | None; next_attempt: datetime | None; unmet: list[CheckResult]; follow_up: str` (+ `to_dict()`)
  - `def job_statuses(cfg: Config, store: StateStore, platform: Platform, now: datetime) -> list[JobStatus]` — `unmet` from a read-only `evaluate_pre` (`http_reachable` skipped in the listing; it reports `ok=True, detail="checked at run time"`).
  - `def reminder_lines(cfg: Config, store: StateStore, now: datetime, since: datetime | None) -> list[str]` — one line each for: overdue jobs (`"<name> is overdue"`); month jobs with `days` schedule past `remind_from_day` and not done (`"<name> not run this month - <detail>"`); scheduled runs since `since` with outcome `failed`/`skipped` (`"<name>: <outcome> - <reason>"`); interrupted runs since `since`; day jobs whose state was `no_new_data` on a business day since `since` (`"<name>: no export arrived on <dd.mm.>"`, once).
  - `def remind(cfg, store, platform, now) -> list[str]` — calls `reminder_lines` with `store.last_remind()`, notifies once (title `"Control Center"`, body lines joined by newline) if non-empty, then `set_last_remind(now)`.

- [ ] **Step 1: Write the failing tests** (`tests/test_status.py`, `tests/test_remind.py`), each building `RunRecord`s directly:
  - CPLAN-like job (day, business, `07:30/09:00/11:00`): Monday 07:00 → `not_due`; 08:00 → `due`; 11:30 with two `no_new_data` → `no_new_data`; 11:30 with one `failed` → `overdue`; with a `succeeded` at 07:31 → `done`; Saturday → `not_due`.
  - Brightcove-like (month, `business_day 1`, `18:00`; first business day of Dec 2026 is Tue 2026-12-01): 2026-12-01 09:00 → `not_due`; 18:30 with no run → `overdue`; 18:30 with a `running` run started 18:00 → `due`; 2026-12-02 10:00 with no success → `overdue`; with a `succeeded` run started 18:00 → `done`.
  - GEDULD-like (month, `days business 18:00`, `remind_from_day 5`): 2026-12-03 → `due`; 2026-12-06 → `overdue`.
  - Review Focus 3 — `test_run_crossing_midnight_counts_for_start_day`: succeeded run started 2026-11-30 23:50 → on 2026-12-01 08:00 the month job is not `done`, the day job is not `done`.
  - `test_schedule_text` for each form.
  - `test_reminder_lines`: overdue + failed-since + GEDULD missing → three lines with the exact texts; `test_remind_notifies_once_and_updates_marker`; empty → no notification.
- [ ] **Step 2:** `python -m pytest tests/test_status.py tests/test_remind.py -q` — FAIL.
- [ ] **Step 3:** Implement `status.py` and `remind.py`.
- [ ] **Step 4:** Run the same command — PASS.
- [ ] **Step 5:** Commit: `git commit -m "Add due state, job status and reminders"`.

---

### Task 8: Platform adapters and schedule sync

**Files:**
- Create: `control_center/platform.py`, `control_center/scheduler.py`, `tests/test_platform.py`, `tests/test_scheduler.py`
- Modify: `tests/fakes.py` (complete `FakePlatform`)

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class TaskTrigger: kind: str; time: str` — kind in `{"daily","weekdays","logon"}`.
  - `@dataclass(frozen=True) class TaskSpec: name: str; execute: str; arguments: str; workdir: str; triggers: tuple[TaskTrigger, ...]`
  - `class Platform(Protocol)`: `notify(title: str, body: str) -> None`; `list_tasks(prefix: str) -> list[str]`; `register_task(spec: TaskSpec) -> None`; `delete_task(name: str) -> None`; `kill_tree(pid: int) -> None`; `pid_alive(pid: int) -> bool`; `is_cloud_only(path: Path) -> bool`; `create_startup_shortcut(name: str, target: str, arguments: str, workdir: str) -> None`; `computer_name() -> str`; `spawn_detached(argv: list[str], cwd: Path) -> int`.
  - `class WindowsPlatform(Platform)` — each Task Scheduler and notification call runs `powershell -NoProfile -ExecutionPolicy Bypass -Command -` with the script on stdin. Script builders are module functions so they are testable on any OS:
    - `register_script(spec: TaskSpec) -> str` — `New-ScheduledTaskAction -Execute ... -Argument ... -WorkingDirectory ...`; triggers: `daily` → `New-ScheduledTaskTrigger -Daily -At HH:MM`, `weekdays` → `-Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At HH:MM`; settings `-StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 6)`; principal `-UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited`; `Register-ScheduledTask -TaskName <name> ... -Force -ErrorAction Stop`. Single-quoted PowerShell literals with `'` doubled.
    - `toast_script(title: str, body: str) -> str` — WinRT `Windows.UI.Notifications.ToastNotificationManager` with app id `{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe`, `ToastText02` template; on any exception falls back to `New-Object -ComObject WScript.Shell` `.Popup(body, 10, title, 64)`.
    - `shortcut_script(path, target, arguments, workdir) -> str` — `WScript.Shell.CreateShortcut` into `[Environment]::GetFolderPath('Startup')`.
    - `kill_tree` → `taskkill /T /F /PID <pid>`; `pid_alive` → `ctypes` `OpenProcess` + `GetExitCodeProcess == STILL_ACTIVE (259)`; `is_cloud_only` → `ctypes` `GetFileAttributesW` with `0x400000 | 0x1000`; `list_tasks` → `schtasks /Query /FO CSV /NH`, names with leading `\` stripped, filtered by prefix; `delete_task` → `schtasks /Delete /TN <name> /F`; `spawn_detached` → `Popen(..., creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW, close_fds=True)`.
  - `class PosixPlatform(Platform)` — for development on macOS: `notify` prints; tasks kept in `state/dev-tasks.json`; `kill_tree` uses `os.killpg`; `is_cloud_only` → `False`; shortcut no-op that prints.
  - `def current_platform(state_root: Path) -> Platform`
  - `scheduler.py`: `TASK_PREFIX = "CC-"`, `REMIND_TASK = "CC-remind"`;
    - `def task_python(python_exe: Path) -> Path` — `pythonw.exe` beside it if present, else itself.
    - `def desired_tasks(cfg: Config, python_exe: Path, app_dir: Path) -> list[TaskSpec]` — per non-manual job `CC-<id>`, arguments `-m control_center run <id> --trigger scheduled`, workdir `app_dir`; triggers: schedule `days/business` → `weekdays` per time; `days/daily`, `business_day`, `day` → `daily` per time; plus `CC-remind` `daily` at `remind_at` with arguments `-m control_center remind`.
    - `@dataclass class SyncResult: registered: list[str]; removed: list[str]`
    - `def sync_schedules(cfg, platform, python_exe: Path, app_dir: Path) -> SyncResult` — register every desired task (idempotent via `-Force`), delete `CC-*` names not desired.

- [ ] **Step 1: Write the failing tests:**
  - `test_register_script_contents`: contains `-Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 07:30`, `-StartWhenAvailable`, `-MultipleInstances IgnoreNew`, `-LogonType Interactive`, `-Force -ErrorAction Stop`, `$ErrorActionPreference = 'Continue'`; a name with `'` is escaped as `''`.
  - `test_script_is_ascii` for all three builders.
  - `test_desired_tasks`: example-like config → names `CC-cplan`, `CC-geduld`, `CC-brightcove`, `CC-remind`; no task for the manual job; `CC-cplan` has three `weekdays` triggers; `CC-brightcove` one `daily` trigger at `18:00`.
  - `test_sync_removes_only_cc_tasks`: fake has `CC-old`, `CC-cplan`, `Other` → removes `CC-old` only, keeps `Other`.
  - `test_task_python_prefers_pythonw` (tmp files).
- [ ] **Step 2:** `python -m pytest tests/test_platform.py tests/test_scheduler.py -q` — FAIL.
- [ ] **Step 3:** Implement `platform.py`, `scheduler.py`, complete `FakePlatform` (in-memory tasks dict, notifications list, `spawned` list).
- [ ] **Step 4:** Run the same command — PASS; then the whole suite `python -m pytest -q` — PASS.
- [ ] **Step 5:** Commit: `git commit -m "Add Windows adapters and schedule sync"`.

---

### Task 9: CLI

**Files:**
- Create: `control_center/__main__.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `def main(argv: list[str] | None = None, *, platform: Platform | None = None, app_dir: Path | None = None) -> int`
  - `app_dir` default: the directory containing the `control_center` package. `jobs.toml` and `state/` live there.
  - `run <job> [--trigger manual|scheduled]` → `run_job`; exit 0 for `succeeded`/`no_new_data`/`None`, 1 otherwise.
  - `remind` → `sync_schedules` then `remind`; exit 0.
  - `sync-schedules` → prints registered/removed; exit 0.
  - `init` → copies `jobs.example.toml` to `jobs.toml` only if absent (prints "kept existing jobs.toml" otherwise); creates the Startup shortcut `Control Center sign-in.lnk` → `task_python(sys.executable)` with arguments `-m control_center remind`, workdir `app_dir`; exit 0.
  - `serve [--no-browser]` → `sync_schedules`, start server (Task 10), open `http://127.0.0.1:<port>/` with `webbrowser` unless `--no-browser`.
  - Review Focus 4: on `ConfigError`, `run`/`remind`/`sync-schedules` call `platform.notify("Control Center: configuration error", str(err))`, print it, exit 2; `serve` still starts and serves the error (Task 10).

- [ ] **Step 1: Write the failing tests:**
  - `test_init_creates_config_and_shortcut_once` (FakePlatform records the shortcut; second `init` keeps an edited `jobs.toml`).
  - `test_run_exit_codes` (job with passing step → 0; failing → 1).
  - `test_config_error_notifies_and_exits_2` for `run` and `remind`.
  - `test_remind_syncs_schedules_first` (FakePlatform task list populated after `remind`).
- [ ] **Step 2:** `python -m pytest tests/test_cli.py -q` — FAIL.
- [ ] **Step 3:** Implement `control_center/__main__.py` with `argparse`.
- [ ] **Step 4:** `python -m pytest tests/test_cli.py -q` — PASS.
- [ ] **Step 5:** Commit: `git commit -m "Add command-line entry points"`.

---

### Task 10: HTTP server and JSON API

**Files:**
- Create: `control_center/server.py`, `tests/test_server.py`

**Interfaces:**
- Consumes: Tasks 1, 4, 7, 8, 9.
- Produces: `def make_server(app_dir: Path, platform: Platform, port: int | None = None, now=datetime.now) -> ThreadingHTTPServer` (bound to `127.0.0.1`; port `0` allowed in tests). Config is re-read on every request so file edits apply without restart.

Routes (JSON unless noted; times ISO strings):

| Method + path | Response |
|---|---|
| `GET /` | `static/index.html` with `/*__DS_CSS__*/` replaced by `static/design-system.css` |
| `GET /api/jobs` | `{"jobs": [JobStatus.to_dict()...], "now": ..., "config_error": null}`; on `ConfigError`: `{"jobs": [], "config_error": "<message>"}` with status 200 |
| `GET /api/jobs/<id>/runs` | `{"runs": [RunRecord.to_dict()...]}` (max 50) |
| `GET /api/runs/<job>/<run_id>?lines=500` | `{"run": ..., "log_tail": "<last N lines>"}` decoded UTF-8 with replacement |
| `GET /api/runs/<job>/<run_id>/log` | `text/plain; charset=utf-8`, whole log |
| `POST /api/jobs/<id>/run` | spawns `[sys.executable, "-m", "control_center", "run", id, "--trigger", "manual"]` via `platform.spawn_detached`, cwd `app_dir`; `202 {"started": true}`; `409` if the job's lock is held |
| `POST /api/runs/<job>/<run_id>/cancel` | `store.request_cancel`; `202` |
| `PUT /api/jobs/<id>/schedule` | body `{"kind","days","n","times"}` → `parse_schedule` → `save_schedule` → `sync_schedules`; `200 {"schedule": "<schedule_text>"}`; `400 {"error": ...}` on invalid input |

Every `POST`/`PUT` without header `X-Control-Center: 1` → `403`. Unknown job/run → `404`. Path segments are validated against `^[A-Za-z0-9_.-]+$` (no traversal).

- [ ] **Step 1: Write the failing tests** (server on port 0 in a thread, `urllib.request`):
  - `test_jobs_listing`, `test_run_starts_detached_process` (FakePlatform `spawned` gets the exact argv), `test_run_conflict_409`.
  - `test_schedule_put_saves_and_syncs`; `test_schedule_put_invalid_400` (`times=["7:30"]`).
  - `test_log_tail_last_lines`; Review Focus 2 — `test_log_tail_non_utf8` (log contains `b"\xfc"` → 200, text contains `\ufffd`).
  - Review Focus 5 — `test_post_without_header_forbidden` (POST run and PUT schedule → 403, nothing spawned).
  - `test_path_traversal_404` (`/api/runs/..%2f/x`).
  - Review Focus 4 — `test_config_error_reported`: broken `jobs.toml` → `GET /api/jobs` returns `config_error` text, server stays up.
- [ ] **Step 2:** `python -m pytest tests/test_server.py -q` — FAIL.
- [ ] **Step 3:** Implement `control_center/server.py` (`http.server.BaseHTTPRequestHandler`, no framework); wire `serve` in `__main__.py` to it.
- [ ] **Step 4:** `python -m pytest tests/test_server.py -q` — PASS.
- [ ] **Step 5:** Commit: `git commit -m "Add local HTTP server and JSON API"`.

---

### Task 11: The page

**Files:**
- Create: `scripts/vendor_design_css.py`, `control_center/static/design-system.css` (generated), `control_center/static/index.html`, `tests/test_static.py`

**Interfaces:**
- Consumes: the API of Task 10.
- `scripts/vendor_design_css.py [source]` — default source `../../../00-design-system/corporate-design-system.css` relative to the repo root; writes `control_center/static/design-system.css`, replacing every non-ASCII character with a CSS escape `\XXXXXX ` (six hex digits plus one space) and prefixing a comment `/* vendored from the design system; regenerate with scripts/vendor_design_css.py */`.
- `index.html`: one file, inline `<style>/*__DS_CSS__*/ ...page styles...</style>` and inline `<script>`; uses only `var(--...)` tokens and `.ds-*` classes from the design system for colours, type and components (`.ds-header`, `.ds-page-title`, `.ds-table`, `.ds-btn`, `.ds-btn-primary`, `.ds-status`, `.ds-badge`, `.ds-muted`, `.ds-empty`, `.ds-spinner`). Sends `X-Control-Center: 1` on every POST/PUT.
- Content per spec §6.9:
  - Header "Control Center", "updated HH:MM", config error banner when `config_error` is set.
  - Job table: Job, Schedule, Last run (`today HH:MM (14m)`, or `step i/n` while running), Outcome (`&#10003; succeeded`, `&#10007; failed`, etc.), State (`done today`, `due`, `overdue`, `no export today`, `manual`, `—` as `&#8212;`), Run button. Unmet preconditions as a sub-row; Run disabled when a *blocking* precondition is unmet, tooltip = detail. Red (`--primary`) only for `failed`/`overdue` markers; bronze for `due`.
  - Run view (click a row): steps with status and duration, log tail (monospace, auto-scroll while running, last 500 lines), "Open full log" link, Cancel while running, follow-up note after success.
  - Schedule editor (per job, inline form): mode select manual / days (business, every day) / Nth business day / day N; times as comma-separated `HH:MM`; Save → `PUT`, shows server error text on 400.
  - History (per job): last 50 runs: start, duration, trigger, outcome, link to the run view.
  - Polling: 2 s while any job has `running`, else 30 s.

- [ ] **Step 1: Write the failing tests** (`tests/test_static.py`): `index.html` and `design-system.css` are pure ASCII; `index.html` contains `/*__DS_CSS__*/` and `X-Control-Center`; it contains neither `http://` nor `https://` (no CDN); the vendored CSS defines `--grey-1` and `.ds-table`.
- [ ] **Step 2:** `python -m pytest tests/test_static.py -q` — FAIL.
- [ ] **Step 3:** Write `scripts/vendor_design_css.py`, run it, write `index.html`.
- [ ] **Step 4:** `python -m pytest tests/test_static.py -q` — PASS. Then `python -m control_center serve` on the Mac with a dev `jobs.toml` (three jobs whose steps are `python -c` sleeps/prints/exits) and check in the browser: table renders, Run starts a job, log tail updates every 2 s, Cancel works, failed run shows red marker, schedule edit saves. Take no screenshots into the repo.
- [ ] **Step 5:** Commit: `git commit -m "Add the Control Center page"`.

---

### Task 12: Installer, launcher and README

**Files:**
- Create: `scripts/installer_lib.py`, `scripts/build_installer.py`, `install_control_center.py` (generated), `tests/test_installer.py`
- Modify: `scripts/build_probe_installer.py` (use `installer_lib`), `README.md`

**Interfaces:**
- `scripts/installer_lib.py`: `def render_installer(files: dict[str, str], header: str, footer: str) -> str` — the embedding logic now in `build_probe_installer.py` (raw triple-quoted strings, refuses `'''` and trailing backslash, ASCII-only); `build_probe_installer.py` keeps its output byte-identical (its drift test proves it).
- `scripts/build_installer.py [--check]` — bundles every file under `control_center/` (`*.py`, `static/*`) and `jobs.example.toml` into `install_control_center.py` at the repo root.
- `install_control_center.py` (generated), when run as `python install_control_center.py [target_dir]`:
  - writes the bundled files under `target_dir` (default: its own directory), never touching `jobs.toml` or `state/`;
  - writes `control-center.cmd` with CRLF: `@echo off`, `cd /d "%~dp0"`, `"<sys.executable>" -m control_center %*`, `if errorlevel 1 pause` — so the launcher always uses the interpreter that ran the installer (the Analytics one);
  - prints the next steps: `control-center.cmd init`, edit `jobs.toml` (`projects`), `control-center.cmd serve`.
- README: what it is, install/update on the work machine, the three commands, where state lives, how to add a job (point at `jobs.example.toml`), and a **manual Windows checklist**: tasks `CC-*` appear in Task Scheduler with the right triggers; a scheduled run with locked session writes a record; a toast appears; Cancel kills the process tree; the Startup shortcut exists and re-registers a deleted `CC-cplan` at next sign-in; CPLAN run sets `CPLAN_PYTHON`.

- [ ] **Step 1: Write the failing tests:** `test_installer_current` (`build_installer.py --check` exits 0); `test_installer_ascii`; `test_installer_roundtrip` (run into `tmp_path`; every bundled file byte-equal to its source; `control-center.cmd` has CRLF and contains `-m control_center`); `test_installer_keeps_jobs_toml` (pre-existing `jobs.toml` unchanged); existing `tests/test_probe_installer.py` still passes.
- [ ] **Step 2:** `python -m pytest tests/test_installer.py tests/test_probe_installer.py -q` — FAIL.
- [ ] **Step 3:** Implement `installer_lib.py`, refactor `build_probe_installer.py`, implement `build_installer.py`, generate `install_control_center.py`, update README.
- [ ] **Step 4:** `python -m pytest -q` — whole suite PASS; `scripts/check_public_safe.sh --tree` — exit 0.
- [ ] **Step 5:** Commit: `git commit -m "Add copy-paste installer and README"`.

---

## Self-review notes

- Spec coverage: §5 jobs → Task 1 (example config), Task 6 (exit code 3 is any non-zero → failed; group exclusion); §6.2 → Task 1; §6.3 → Tasks 4, 6; §6.4 → Task 5; §6.5 → Task 3; §6.6 → Task 7; §6.7 → Task 8; §6.8 → Task 4; §6.9 → Tasks 10–11; §6.10 → Task 12; §6.11 → every task plus the README checklist; §4 Startup-folder healing → Tasks 8–9 (`init` shortcut, `remind` syncs first).
- `run_job` returns `None` for a held lock: the second of two overlapping attempts leaves no record, which is intended (the first attempt's record shows).
