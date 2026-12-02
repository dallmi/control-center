# The page owns the whole configuration - design

Date: 2026-12-02. Extends `2026-11-26-control-center-design.md` and replaces
the two-file model of `2026-11-27-ui-jobs-design.md` (approach B there).

## Intent

The owner wants to configure every job in the Control Center page: Python
jobs, PowerShell jobs such as CPLAN, and any other command - steps, checks,
schedule and the rest. Today only jobs added in the page (`jobs.ui.toml`,
one or more `python "<script>"` steps) can be edited there; everything in
`jobs.toml` (Brightcove, CPLAN, GEDULD) is edited by hand in a text editor,
except its `schedule` line. Two kinds of jobs with two ways of editing is
the problem; the best experience is one editor for all of them.

Decided by the owner (2026-12-02):

- **The page is the only place to configure jobs.** It owns one file and
  writes it in a fixed layout. Editing the file by hand stays possible in an
  emergency, but the next save from the page rewrites its layout.
- **Comments become a notes field per job.**
- **Built on a separate branch** (`page-owned-config`); `main` is not touched
  until the owner has tested the branch and is satisfied.
- **Tested in a separate test install** next to the live one, so the live
  install, its scheduled tasks and its files stay untouched during testing.

## Goals

- G1. One configuration file, `jobs.toml`, holds the settings and every job.
  `jobs.ui.toml` is retired.
- G2. One job editor for every job: name, folder, period, schedule, steps,
  checks before and after a run, and the further fields (`vars`, `group`,
  `follow_up`, `remind_from_day`, `pause_seconds`, notes).
- G3. Steps: any command (`.py`, `.ps1`, anything cmd.exe runs). Reorder by
  drag and drop, add, remove, rename. Per step optionally its own folder and
  expected output. Adding a `.py` or `.ps1` file uses the Windows file dialog
  that "Add Python job" already uses; the argument helper for Python scripts
  (`/api/script-options`) keeps working for Python steps.
- G4. Add a new job of any kind in the page; delete any job in the page.
- G5. Edit the settings (`projects`, `conda_root`, `conda_env`, `remind_at`,
  `port`, `holidays`) in the page.
- G6. A one-time conversion of the current `jobs.toml` + `jobs.ui.toml` into
  the page-owned file, with both originals kept as backups.
- G7. A test install mode that cannot touch the live install's scheduled
  tasks or start-up shortcut.

## Non-goals

- Keeping the hand-written layout or comments of `jobs.toml` on save
  (comments outside a job, e.g. at the top of the file or in `[settings]`,
  are dropped by the conversion; the backup keeps them).
- An undo button or a page to browse and restore backups. Backups exist on
  disk; restoring is a file copy.
- Several people editing at once beyond the version check in "Saving".
- Changing how runs, checks, periods, reminders or the board work.
- Changing a job's id after it was created.

## Anti-goals (failures even if it works)

- A save leaves a configuration that does not load. Every write is validated
  by loading the whole configuration from the new text before it replaces
  the file (as `jobs.ui.toml` writes do today).
- The conversion changes what any job does. Loading the file before and
  after the conversion must give equal settings and jobs (apart from
  `source`, and notes, which the loader ignores).
- A page save overwrites a change made to the file on disk after the page
  read it.
- Placeholders get expanded in the saved file: `{projects}`, `{onedrive}`,
  `{conda_python}` and `%NAME%` must be saved exactly as the owner typed
  them, or the file breaks on another machine.
- The test install registers, changes or deletes a scheduled task, or
  creates the start-up shortcut.
- The organisation name, absolute local paths, person ids or real job data
  end up in the repository (tests use neutral paths such as `D:\Tools\...`).

## Constraints

Unchanged: stdlib only (Python 3.11+, `tomllib` reads TOML but there is no
writer - the writer is ours), every file under `control_center/` pure ASCII,
Windows PowerShell 5.1, no admin rights, the vendored design-system CSS,
installer regenerated with `scripts/build_installer.py` (drift test),
pre-commit hook `scripts/check_public_safe.sh` must pass.

The live work machine runs `main`. A config file written by this branch
carries `notes`, which `main` rejects as an unknown key: going back to
`main` means restoring the backed-up originals (see "Conversion").

## Approaches

**Where the configuration lives**

- **A. The page owns one file (chosen by the owner).** All jobs and settings
  in `jobs.toml`, regenerated in a fixed layout on every save. Simple and
  robust; costs the hand layout and comments (comments become notes).
- B. The page edits `jobs.toml` in place and keeps comments and layout
  around what it changes. Needs our own layout-preserving TOML editor on the
  stdlib only: a lot of code, and fragile against hand edits. Rejected.
- C. Keep two files and only add a step editor for `jobs.toml` jobs (rewrite
  the `steps` list as the `schedule` line is rewritten today). Smallest
  change, but two kinds of jobs remain and checks stay hand-edited. Offered
  first; the owner asked for the whole configuration instead.

**How the branch is tested**

- **A. Separate test install (chosen by the owner).** The branch is
  installed into its own folder with a copy of the live config; it never
  touches Task Scheduler. Live keeps running `main` until the owner is
  satisfied.
- B. Install the branch over the live install. Faster, but the live
  schedule depends on the test build, and going back needs the backups.
  Rejected.

## Design

### The file

`jobs.toml`, written by the page, starts with a header line saying so
(`# jobs.toml - written by the Control Center page; edit jobs in the page.`).
Layout, fixed (builder may refine spacing):

```toml
# jobs.toml - written by the Control Center page; edit jobs in the page.

[settings]
projects   = 'X:\path\to\Projects'
conda_root = '%LOCALAPPDATA%\Anaconda'
conda_env  = 'Analytics'
remind_at  = '08:30'
port       = 8790
holidays   = ['2026-12-25']

[[job]]
id       = 'brightcove'
name     = 'Brightcove monthly'
cwd      = '{projects}\brightcove'
period   = 'month'
schedule = { business_day = 1, times = ['16:55'] }
steps = [
  { name = 'CMS metadata', cmd = 'python scripts\1_cms_metadata.py' },
  ...
]
pre = [
  { check = 'exists', path = 'secrets.json' },
]
post = [
  { check = 'modified', glob = 'output\parquet\facts\*.parquet' },
]
notes = """
reminder from the 5th if still not done"""
```

- Keys in a fixed order: `id, name, group, cwd, period, schedule,
  remind_from_day, pause_seconds, vars, steps, pre, post, follow_up, notes`;
  optional keys are left out when empty or default.
- `schedule` stays on one line (`format_schedule`), so `main`'s schedule
  rewriter and a reader of the file keep working.
- Strings as TOML literal strings `'...'` where possible (Windows paths),
  else basic strings with escapes (`ui_jobs._toml_str` does this today).
  Notes as a multi-line string.
- `holidays` are written as quoted `'YYYY-MM-DD'` strings (`tomllib` may
  read a hand-written unquoted date as a `date` object).
- New key `notes` (job level, free text, may span lines). The loader accepts
  and ignores it for running; the page shows and edits it.

### The raw model

The page edits the file's values as written, never the expanded values
`load_config` produces. A new module (builder names it, e.g.
`control_center/config_doc.py`) owns:

- `read_doc(path) -> (doc, version)`: the parsed TOML as plain data
  (settings table, list of job tables) plus a version token, the SHA-256 of
  the file bytes.
- `render(doc) -> str`: the whole file in the layout above. Rendering the
  doc read from a rendered file gives the same text (round trip).
- `save(path, doc, expected_version, backup_dir)`: refuses with a conflict
  when the file's current version differs from `expected_version`; renders;
  validates by `load_config` on the new text in a temp file; backs up the
  current file; replaces it atomically (`state._write_atomic`, as today).
- Edits on the doc: add job, replace job (by id), delete job, replace
  settings, set schedule. Each is "read doc, change, save" with the version
  the page sent.

`load_config` stays the one validator and the one source for running jobs;
it is not duplicated in the page.

### Saving

- Every write endpoint takes the version the page last read. A mismatch
  answers 409: "jobs.toml changed on disk since the page read it - reload
  and apply your change again." Nothing is written.
- The answer to a successful write carries the new version.
- Backups go to `state/backup/` (the folder `jobs.ui.toml` backups use
  today) as `jobs-<YYYYMMDD-HHMMSS>[-n].toml`; keep the newest 20. The
  `*-before-page-*` files of the conversion are never pruned.
- After a save, the schedule of the changed job is synced as today
  (`sync_job`); after a settings save that changes `remind_at`, the
  reminder task is synced as well. Not in test mode.
- Config writes are allowed only once the conversion has succeeded (see
  below). Until then the page can run jobs and shows the board, but every
  write - editor, settings and the board's schedule dialog - answers 409
  with the reason the conversion did not happen. No old write path is kept.
- A validation error comes back as 400 with the loader's message, shown in
  the editor next to the field it names when the builder can map it, else
  at the top of the editor.

### Conversion (one time)

On `serve` (and `run`, `remind`, `sync-schedules`), before the config is
loaded, when `jobs.toml` does not start with the page header. (The header,
not the presence of `jobs.ui.toml`, decides, so a converted file is never
converted twice.) Conversions started at the same time by `serve`, `run`
and `remind` must not both run: a cross-process lock in `state/`.

1. Read both files raw. Collect comments into notes, in order, without the
   `#`:
   - whole comment lines and trailing comments inside a `[[job]]` block go
     to that job;
   - a run of comment lines directly above a `[[job]]` header (no blank
     line between them and the header) goes to the job below it, since a
     hand-written comment there describes the job that follows;
   - commented-out config lines (e.g. `# { name = 'Build dashboard', ... }`)
     are kept as notes like any other comment; the owner deletes them in
     the page;
   - all other comments (top of file, `[settings]`) are dropped.
2. Append the jobs of `jobs.ui.toml` after those of `jobs.toml`.
3. Render; validate by `load_config` on the result; check that the loaded
   settings and jobs equal those loaded from the originals (anti-goal).
4. Copy the originals to `state/backup/jobs-before-page-<stamp>.toml` and
   `jobs.ui-before-page-<stamp>.toml`; write the new `jobs.toml`; move
   `jobs.ui.toml` into `state/backup/` (so it is not read again).
5. The page shows a one-time note: converted, and where the originals are.

If any step fails, nothing is changed: the files stay as they are, `serve`
starts with the old two-file loading, and the page shows why the conversion
did not happen. To go back to `main` later: restore the two
`*-before-page-*` files.

After the conversion, `load_config` no longer reads `jobs.ui.toml`; the
`source` field and the "added in page" distinction go away.

### The editor

One dialog, "Edit job" (and "Add job" for a new one), for every job. It
grows the existing job dialog; sections stacked, the rarely used ones
folded:

```
Edit job                                                     [x]
Name      [Brightcove monthly          ]   id: brightcove
Folder    [{projects}\brightcove       ]   [Pick folder]
Schedule  1st business day 16:55           [Change]     Period [month v]

Steps                                    drag = to reorder
 = 1 [CMS metadata   ] [python scripts\1_cms_metadata.py      ] [...] [x]
 = 2 [Last viewed    ] [python scripts\2_dt_last_viewed.py    ] [...] [x]
   ...
 [+ Python script] [+ PowerShell script] [+ Command]
   [...] opens: folder for this step, expected output, script options

> Checks before a run (2)
   [exists v]          [secrets.json                     ] [blocking v] [x]
   [URL reachable v]   [https://...                      ]              [x]
   [+ Check]
> Checks after a run (1)
> More: group, follow-up, remind from day, wait between steps, variables
> Notes
                                                 [Cancel] [Save]
```

- Period is its own field, shown next to the schedule in the editor and in
  the board's schedule dialog. When the schedule changes between a monthly
  form (day N, Nth business day) and any other, the period field is set to
  match (month / day), visibly, and can be changed back before saving.
  Nothing changes the period without it being on screen. (Before, page jobs
  derived the period silently and `jobs.toml` jobs never changed it; GEDULD
  runs every business day with period month, so deriving silently is wrong.)
- Every check before a run shows input/blocking. Check types are named in words (new file, file is local, exists, URL
  reachable; after a run: modified). Each shows only the fields it takes:
  glob or path or URL; for "new file" also, folded, the `name_period`
  pattern with a one-line explanation.
- Fields that take paths accept placeholders; the editor shows a short hint
  listing `{projects}`, `{onedrive}`, `{conda_python}`, `%NAME%`.
- "+ Python script" / "+ PowerShell script" open the file dialog (`*.py` /
  `*.ps1`) and add a step with the path relative to the job folder when it
  lies inside it, else with `{projects}` when it lies there, else absolute.
- "Add Python job" stays as the quick path; "Add job" opens the empty
  editor. A new job's id is proposed from the name (`ui_jobs.make_id`) and
  can be changed until the first save, then never.
- "Delete job" for every job, behind the existing confirm dialog. Its run
  history in `state/` is kept.
- Renaming a step starts a new line in "Typical duration" (durations are
  kept per step name); the editor says so next to a renamed step.
- A "Settings" dialog, opened from the page header, edits `[settings]`.
  Changing `port` takes effect after a restart of `serve`; the dialog says so.

### Test install mode

- The installer takes `--test`: `python install_control_center.py <folder>
  --test`. It writes a marker (builder's choice, e.g. a file `TEST_INSTALL`
  in the app folder) that `control-center.cmd` and the package read.
- In test mode: no Task Scheduler call of any kind (no register, list or
  delete; schedules are saved and shown, the page says "test install: not
  scheduled"); `init` creates no start-up shortcut; the reminder does not
  run; the server listens on `port + 1` (8791 by default) so it can run
  next to the live one; the page header shows "Test install" in place of
  the live marker.
- "Run" by hand works in test mode and runs the real commands of the
  copied jobs (they write to the real project folders). Decided by the
  owner (2026-12-02): every Run in test mode first asks for confirmation in
  the page's confirm dialog: "This runs the real commands against the real
  project folders. Make sure the live install is not running this job."
  "Run waiting jobs" asks once for all. No check of the live install's
  locks: each install sees only its own runs, and the live install (on
  `main`) cannot see the test install, so such a check would protect in one
  direction only.
- Setting up a test install: copy the live `jobs.toml` and `jobs.ui.toml`
  into the test folder, then run the installer with `--test` and
  `control-center.cmd serve`. The conversion runs on the copies.
- The README gets a short "Test install" section.

### Going live (after the owner is satisfied)

Merge the branch into `main`, paste the new installer over the live one and
run it (without `--test`), restart `serve`. The conversion runs once on the
live files, with backups. The live install keeps `CC-` task names, so its
scheduled tasks stay as they are.

### What else changes

- `ui_jobs.py`: its write path is replaced by the doc edits; `make_id`,
  `_toml_str`, `_with_placeholder` and the script validation move or are
  reused. The `/api/ui-jobs` endpoints are replaced by job endpoints on the
  whole config (builder names them, e.g. `GET /api/config`,
  `POST /api/config/jobs`, `PUT/DELETE /api/config/jobs/<id>`,
  `PUT /api/config/settings`); `PUT /api/jobs/<id>/schedule` goes through
  the doc as well.
- The page: the job editor and settings dialog; "Edit job" and "Delete job"
  for every job; the "added in page" badge and the page-job script list
  under the title go away; the "Steps" preview (2026-12-02) shows for every
  job.
- `jobs.example.toml` is written in the page layout.
- `scripts/demo.py` writes the demo in the page layout and supports the
  editor, so the editor can be tried on the development machine.
- README: configuration is done in the page; the hand-editing instructions
  move to an "Emergency: editing the file by hand" note.

## Left to the builder

Module and endpoint names; the exact layout spacing; how loader errors are
mapped to editor fields; the test-mode marker mechanism; how the conversion
note is shown; the order of work. Tests: round trip of render, conversion
equality on a copy of `jobs.example.toml` plus a page-job file, version
conflict, validation refusal leaves the file untouched, placeholders kept
verbatim, test mode never calls the platform's task functions.
