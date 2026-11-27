# Jobs and schedules from the page - design

Date: 2026-11-27. Extends `2026-11-26-control-center-design.md`.

## Intent

The owner wants to manage jobs himself in the Control Center page instead of
editing `jobs.toml`:

1. **Pick a schedule** for any job with a form: every day, business days,
   selected weekdays (e.g. Tuesday and Thursday), or monthly - each with one
   or more times of day.
2. **Add a Python script as a job**: choose a `.py` file with the Windows
   file dialog, then keep it as a manual job or schedule it.

Jobs added this way are **single Python scripts that run in the Analytics
conda environment; exit code 0 means success.** No input checks, no
"done for the month" logic.

## Goals

- G1. New schedule form "selected weekdays" (any subset of Mon..Sun), usable
  by every job, including the hand-written ones.
- G2. A schedule picker in the page that covers all forms: manual, every day,
  business days, selected weekdays, day N of the month, Nth business day of
  the month; one or more times. It replaces today's "Edit schedule" form.
- G3. "Add Python job": a button opens the native Windows file dialog
  (filter `*.py`, starting in the `projects` folder). The owner confirms a
  name, optional arguments and a schedule; the job appears in the list and,
  if scheduled, in Task Scheduler.
- G4. Jobs added in the page can be edited (name, arguments, script file,
  schedule) and deleted in the page.

## Non-goals

- Drag and drop of files: a browser never reveals a dropped file's path, so
  the server could not know where the script lives. Decided against.
- Multi-step jobs, pre/post checks, input-file logic or `vars` for page jobs.
- Editing steps or checks of `jobs.toml` jobs in the page (only their
  schedule, as today).
- One-off runs on a specific date ("run once on 5 December"). The "date
  picker" the owner asked for is read as a recurrence picker.
- Scripts in other interpreters or other file types (.ps1, .cmd).

## Anti-goals (failures even if it works)

- The page rewrites anything in `jobs.toml` beyond the one `schedule` line
  it already rewrites today.
- A save from the page leaves a configuration that does not load. Every
  write is validated before it replaces the file.
- Absolute local paths, person ids or the organisation name end up in the
  repository (tests use neutral paths such as `D:\Tools\...`).

## Constraints

Unchanged from the main design: stdlib only, Python 3.11+, every file under
`control_center/` pure ASCII, Windows PowerShell 5.1, no admin rights, the
vendored design-system CSS, installer regenerated with
`scripts/build_installer.py` (drift test), pre-commit hook
`scripts/check_public_safe.sh` must pass.

Work machine facts that bind this feature: PowerShell started from a
background task refuses `.ps1` files in `%TEMP%`; the platform already writes
its scripts to `state\tmp` (keep using `_run_ps`). The server runs in the
owner's interactive session (started from `control-center.cmd`), so a
dialog it opens appears on his screen.

## Approaches

- **A. Everything in `jobs.toml`.** The page appends and removes `[[job]]`
  blocks in the hand-maintained file. One file, but every add or delete
  risks the owner's comments and layout.
- **B. A separate `jobs.ui.toml` for jobs added in the page.** Same format,
  read together with `jobs.toml`; the page owns it completely and never
  touches `jobs.toml` beyond the schedule line. To grow a page job into a
  real pipeline, the owner moves its block into `jobs.toml`.

**Chosen: B** (owner, 2026-11-27).

## Design

### 1. Selected-weekday schedules (G1)

- TOML form: `schedule = { weekdays = ['tue', 'thu'], times = ['09:00'] }`.
  Values are three-letter lowercase names `mon`..`sun`, at least one, no
  duplicates; stored in canonical Monday-first order. Invalid input is a
  `ConfigError` like the other forms.
- `Schedule` gets kind `"weekdays"` with the day set in a new field
  (e.g. `weekdays: tuple[str, ...]`); `parse_schedule`, `format_schedule`,
  `_schedule_table`, `schedule_text` (e.g. `Tue, Thu 09:00 (+1)`),
  `is_attempt_day` and the server's schedule endpoint learn it.
- Holidays from `[settings]` do **not** apply: "every Tuesday" runs on a
  holiday Tuesday too. (Builder's call, flagged for the owner.)
- Task Scheduler: one weekly trigger per time with exactly those days
  (`New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday,Thursday -At ...`).
  `TaskTrigger` needs the day list; the existing trigger kind `"weekdays"`
  (Mon-Fri) keeps its meaning.
- Due state: with `period = 'day'` it behaves like the other day forms
  (not due on other days). With `period = 'month'` it behaves like the
  `days` forms in the month branch of `due_state` (attempts on those
  weekdays until the month is done).

### 2. Schedule picker (G2)

Replaces the current "Edit schedule" form in the job detail panel, for every
job:

- Choice: Manual / Every day / Business days (Mon-Fri) / Selected weekdays
  (seven checkboxes Mon..Sun) / Monthly on day N / Monthly on the Nth
  business day.
- Times: one row per time with a native time input (`<input type="time">`),
  add and remove buttons, at least one time unless manual.
- Save goes through the existing `PUT /api/jobs/<id>/schedule`, then syncs
  Task Scheduler; a sync error is shown as today. For a `jobs.toml` job it
  rewrites the schedule line as today and leaves `period` alone: a monthly
  job with business days or selected weekdays keeps attempting until the
  month is done, which is how GEDULD works - intended, no warning. For a page
  job it goes through the page-job writer, which also sets `period` from the
  new schedule (section 4).
- Validation stays on the server; the page shows its error text.

### 3. `jobs.ui.toml` (G3, G4)

- Lives next to `jobs.toml`. Optional: missing means no page jobs. Contains
  only `[[job]]` tables (a `[settings]` table there is a `ConfigError`).
- `load_config` reads `jobs.toml`, then `jobs.ui.toml`, with the same
  validation and placeholders. Each `Job` records its source file, so the
  page and the writers know where it lives.
- **A broken `jobs.ui.toml` never takes the `jobs.toml` jobs down**
  (builder's call). An error in `jobs.toml` stays fatal as today. An error in
  `jobs.ui.toml` (invalid TOML, invalid job, `[settings]` in it, an id that
  is also used in `jobs.toml`) makes `load_config` return the `jobs.toml`
  jobs only and carry the message in a new `Config` field (e.g.
  `ui_error`). The page shows it like a configuration error, but above a
  working list; runs, reminders and the Task Scheduler sync keep working for
  the `jobs.toml` jobs. Sync must not delete the tasks of page jobs while
  their file is broken (skip deletions of tasks it cannot account for when
  `ui_error` is set). A run of a page job by id then fails with the
  `ui_error` text.
- The page owns this file: every write (add, edit, delete, schedule)
  **regenerates the whole file** from the jobs it holds, in a fixed layout.
  Comments the owner adds by hand there are not kept (the file header says
  so). Every write is atomic and validated: write a temp file, load the whole
  configuration from it, replace only on success.
  Before each write the previous file is copied to
  `state\backup\jobs.ui-<YYYYMMDD-HHMMSS>.toml` (non-destructive; keeping the
  last 20 is enough).
- The installer never creates or overwrites `jobs.ui.toml`.
- `tools/check_paths.py` and `tools/diagnose.py` see page jobs automatically
  through `load_config`.

### 4. Shape of a page job

```toml
[[job]]
id       = 'export_report'
name     = 'Export report'
cwd      = '{projects}\Reports\scripts'
period   = 'day'
schedule = { weekdays = ['tue', 'thu'], times = ['09:00'] }
steps = [
  { name = 'Run export_report.py', cmd = 'python "{projects}\Reports\scripts\export_report.py" --quiet' },
]
```

- `id`: from the file stem, lowercased, characters outside the id rule
  replaced, made unique across both files with a suffix (`_2`, ...). Fixed
  at creation; editing the name or file does not change it (run history is
  keyed by id).
- `name`: editable; default is the file stem.
- `cwd`: the folder of the script. (Builder's call; the owner's scripts
  resolve their paths from `__file__`, so the working folder rarely matters.)
- `period`: `'month'` for the two monthly forms, else `'day'` (also for
  manual).
- One step; `cmd` is exactly `python "<script>"`, followed by one space and
  the arguments when there are any; the existing command builder activates
  the Analytics environment. The writer produces this form only, so edit
  mode splits it back with one pattern and turns `{projects}` back into the
  real folder for display.
- Arguments are raw text appended as typed (the owner quotes values with
  spaces himself). Rejected with a clear message, because the placeholder
  expansion or cmd.exe would change them: newlines and the characters
  `{ } % & | < > ^`.
- A path under `projects` is written with the `{projects}` placeholder,
  otherwise absolute; this is recomputed on every write. The id never
  changes.
- Strings are written so that `tomllib` reads back exactly what was entered
  (paths with spaces, quotes or apostrophes included); a round-trip test
  proves it.
- Success is exit code 0 (no post checks). Scheduled failures notify and
  appear in the reminder as for every job.

### 5. Choosing the file (G3)

- `POST /api/pick-file` opens the Windows "Open" dialog through a new
  platform method (e.g. `pick_file(initial_dir) -> str | None`): filter
  `Python files (*.py)`, start in `projects`, shown in front of the browser.
  It returns the chosen absolute path, or nothing when cancelled. The request
  waits while the dialog is open (timeout 10 minutes); a second request
  while one dialog is open gets 409.
- The page shows the chosen path read-only with "Choose another file".
- Server-side checks on save: absolute path, ends in `.py`, file exists.
- `PosixPlatform` and the test fake return a configurable path so the flow is
  testable off Windows.

### 6. Page flow (G3, G4)

- Jobs card: an "Add Python job" button. It opens the dialog; after a file is
  chosen, a form shows path, name, arguments (optional) and the schedule
  picker (default manual). Save creates the job, syncs Task Scheduler and
  selects the new job.
- Detail panel of a page job: "Edit job" (same form, prefilled) and
  "Delete job" (with confirmation). Deleting removes the block and its task;
  run history in `state` stays.
- Jobs from `jobs.toml` show only the schedule editor; the list marks page
  jobs (e.g. a small "added in page" label).

### 7. API

All new routes use the existing CSRF header and Host guard, and the existing
write lock around configuration rewrites.

- `POST /api/pick-file` -> `{ "path": "..." }` or `{ "cancelled": true }`.
- `POST /api/ui-jobs` with `{ path, name, args, schedule }` -> the new id.
- `PUT /api/ui-jobs/<id>` with the same fields -> updated.
- `DELETE /api/ui-jobs/<id>` (or `POST .../delete` if simpler) -> removed.
- Writes answer 400 on invalid input, 404 for an unknown id, 409 when the id
  belongs to a `jobs.toml` job; they include `sync_error` as the schedule
  endpoint does.

## Tests (at least)

- Weekdays schedule: parse/format round trip, invalid names and duplicates,
  `is_attempt_day`, `schedule_text`, trigger script contains
  `-Weekly -DaysOfWeek Tuesday,Thursday`, due state for period day and month.
- `jobs.ui.toml`: missing file, merged load, duplicate id across files,
  `[settings]` in it rejected, schedule save hits the right file, failed
  validation leaves the file untouched, backup written.
- Page job writer: id slug and uniqueness, `{projects}` placeholder,
  round trip of paths with spaces and apostrophes, period from schedule.
- API: pick-file (fake platform) chosen and cancelled, add/edit/delete,
  409 for a `jobs.toml` job, sync called after each write.
- Static page: ASCII, new controls present (existing static test style).

## Left to the builder

Exact layout and wording in the page, the id slug details, how the time rows
look, error texts, whether delete is `DELETE` or `POST`, and the PowerShell
details of the file dialog (STA, a topmost owner window).
