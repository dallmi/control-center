# Control Center — design

Date: 2026-11-26 · Status: for owner approval (builder check done)

## 1. Intent

The owner runs a growing set of recurring data jobs on a work machine by hand:
a daily one (CPLAN: data refresh, the read-only standalone studio, and the Agent
Builder knowledge pack) and monthly ones (the GEDULD headcount history with its
standalone dashboard, and the Brightcove video analytics pipeline, scripts 1–5
plus its standalone dashboard).

Two things go wrong today:

1. **Runs get forgotten.** Nothing says a monthly run is due, and a daily run
   that did not happen goes unnoticed.
2. **Success is invisible.** Each job prints to a console window. Once the
   window is closed nobody knows whether the run finished, failed halfway or
   exited cleanly without producing anything.

The Control Center is a local app on the work machine that, for every job,
shows when it last ran and whether it succeeded, checks its preconditions,
reminds of due runs, starts runs by click with live progress, and schedules
runs so they happen unattended — in the evening or before the owner sits down
in the morning.

## 2. Goals, non-goals, anti-goals

**Goals**

- One page listing every job: schedule, last run, outcome, due state, next
  scheduled run, precondition state.
- Start a job by click; watch step-by-step progress and the live log; get
  notified when it ends.
- Schedule jobs; scheduled runs happen without the Control Center being open.
- Check each job's preconditions before it runs, and say exactly what is missing.
- Remind of due and overdue runs, of missing inputs, and of failed scheduled runs.
- Keep a history of runs with their logs.

**Non-goals**

- Running while the owner is signed out or before sign-in (impossible without
  storing a password, which policy forbids — see §4).
- Remote access, several users, a server anywhere but `127.0.0.1`.
- Changing the jobs' own scripts. The Control Center calls them as they are,
  using flags that already exist.
- Interactive jobs. Anything that asks for input (e.g. CPLAN `setup.ps1`, which
  prompts for a password) stays outside the Control Center.
- Replacing genuinely manual steps (downloading the GEDULD export, re-pasting
  `instructions.md` into Agent Builder). It reminds of them; it does not
  automate them.
- Automatic retries after a failure. (Repeated *attempts* while waiting for
  input, §6.3, are not retries.)

**Anti-goals** — it fails even if it technically works when:

- it shows a run as successful that did not do its work (exit code 0 but no
  output written);
- a scheduled run fails silently and nothing tells the owner;
- it needs admin rights, an installer, a download or `git pull` on the work
  machine;
- the organisation's name, a person identifier or an absolute local path ends
  up in this public repository.

## 3. Constraints

The work machine (verified by the scheduling probe on 2026-11-26, see
`spike/schedule-probe/`):

- **Virtual desktop**, Windows 11, Windows PowerShell 5.1. No admin rights.
- **No git, no downloads.** Files arrive by copying text. Established pattern:
  one pure-ASCII Python file that, when run, writes everything else
  (`spike/schedule-probe/install_probe.py`, the parquet-explorer single file).
- **Task Scheduler works without admin**: `Register-ScheduledTask` with
  `LogonType Interactive` succeeds; a task runs while the session is locked.
- **Inside a scheduled task** the environment matches a hand-started one:
  Python is found, the project folders on the network drive are visible (drive
  letter and UNC), OneDrive is running with the CPLAN input files local, and the
  Brightcove API answers through the proxy.
- **Python**: all jobs, CPLAN included, use the Conda environment `Analytics`
  (the only one with pandas, duckdb, requests). Calling its `python.exe` by full
  path works from an Anaconda Prompt; from a bare scheduled task it is not yet
  verified, so the runner activates the environment before each step (§6.4).
- **Win+L is swallowed** by the virtual-desktop client; locking is done with
  `rundll32.exe user32.dll,LockWorkStation`.
- **Input timing** (owner, 2026-11-26): the CPLAN export lands in OneDrive at
  about 07:05; the GEDULD export is downloaded by hand, on no fixed day; the
  Brightcove run is preferred on the first business day of the month.
- **Open — overnight**: whether tasks keep running after the desktop window is
  closed (session disconnected), for how long, whether tasks survive to the next
  morning, and whether the owner may land on a different machine. The night test
  of the probe answers this; §4 describes how the design copes with each outcome.
- The UI follows the organisation's design system in
  `Arbeit/00-design-system/corporate-design-system.{md,css}` (outside this
  repo; white dominates, greys carry layout, red and bronze are small accents).
  The CSS is inlined at build time; it contains no brand name.

## 4. Approaches

**A. The Control Center schedules by itself.** A Python server, started at
sign-in, holds the schedule and starts runs. Simplest — one process. But if the
process is closed or crashes, nothing runs, and that failure is silent: exactly
anti-goal 2.

**B. Windows Task Scheduler runs the schedule; the Control Center is the
cockpit.** Setting a schedule in the UI registers a per-user scheduled task. At
that time Windows starts the Control Center's runner headless; the runner checks
preconditions, runs the steps, writes the run record and notifies. The UI only
reads records and edits schedules. Runs happen whether or not the UI is open.
More to build (task registration, a headless entry point).

**Chosen: B** (owner's decision, 2026-11-26), after the probe confirmed that
Task Scheduler is usable without admin.

How B copes with each outcome of the night test:

| Night test outcome | Effect | Design response |
|---|---|---|
| Tasks run all night with the window closed | Evening and early-morning runs work | none |
| Session ends after N hours disconnected | Runs scheduled after that are missed | Tasks use `StartWhenAvailable`: a missed run starts right after the next sign-in. The UI recommends schedule times within the window that works |
| Tasks vanish overnight (desktop reset) | Schedules are lost | `jobs.toml` is the source of truth, Task Scheduler a projection of it. A shortcut in the per-user **Startup folder** runs `sync-schedules` and `remind` at every sign-in, which re-registers everything. A Task Scheduler sign-in task cannot do this, since it would vanish with the rest |
| Owner lands on a different machine | Locks and running records point at a foreign process | Locks and records carry a machine id and a heartbeat (§6.3) |

All responses are built regardless; they are cheap and make the system robust
to policy changes. Assumption to confirm in the night test: the user profile
(including the Startup folder and `%LOCALAPPDATA%\Anaconda`) survives a reset.

## 5. The jobs

Each job is an ordered list of **steps**; a step is one command run in the job's
working directory. The `.cmd` launchers are never called because they end in
`pause`; the `.ps1` scripts behind them are, with existing unattended flags.

| Job | Schedule (default) | Steps | Preconditions | Postconditions |
|---|---|---|---|---|
| **CPLAN daily** | workdays 07:30, further attempts 09:00 and 11:00 | 1. `check.ps1` (output must contain `RESULT: all files current`) · 2. `refresh.ps1 -NoStudio` · 3. `agentpack.ps1 -NoOpen` | *input*: a CSV in the CPLAN OneDrive input folder not seen by the last succeeded run · *blocking*: no input CSV is a cloud-only placeholder | `pipeline/output/cplan_studio_standalone.html` modified during the run; at least one file in the Agent Builder `upload/` folder modified during the run |
| **GEDULD monthly** | workdays 18:00, runs only when a new export is there; due from the 1st, reminder from the 5th | 1. `profile_geduld_xlsx.py --rename` · 2. `process_hr_history.py` · 3. `build_standalone_dashboard.py` | *input*: a GEDULD `*.xlsx` in `mappings\Geduld\` not seen by the last succeeded run | `output/hr_history.parquet` and `hr_dashboard_standalone.html` modified during the run |
| **Brightcove monthly** | first business day of the month, 18:00 | `1_cms_metadata.py`, `2_dt_last_viewed.py`, `3_daily_analytics_bulk.py`, `4_combine_output.py`, `5_to_parquet.py`, `build_standalone.py` — run from the Brightcove root as `UnifiedPipeline/scripts/<name>` | *blocking*: `secrets.json` in the Brightcove root; the API host answers (any HTTP status) | the standalone dashboard modified during the run |
| **CPLAN stop servers** | manual (optionally workdays 19:00) | `stop.ps1` | — | — |

Notes:

- CPLAN `check.ps1` always exits 0 and reports through its last `RESULT:` line;
  hence the output check. When it fails, the run fails at step 1 with the
  message "files outdated or packages missing — copy the new files, run
  `setup.cmd` by hand, then run again".
- CPLAN's `daily_refresh` treats a failed studio export as non-fatal and still
  exits 0. The owner relies on the studio file, so the postcondition makes that
  case a **failed** run.
- `agentpack.ps1` exit code 3 (pack written, mirror folder missing) is a failure.
- CPLAN jobs are mutually exclusive with each other (they share the embedded
  database); other jobs may run in parallel.
- Exact relative paths, flags and output locations are taken from each
  project's README and confirmed by the builder against the scripts.
- A **follow-up note** per job is free text shown after a successful run. For
  CPLAN: "Re-paste into Agent Builder only if `instructions.md`,
  `description.txt` or `starter-prompts.md` changed."

## 6. Design

### 6.1 Parts

```
  ┌─────────────────────────────── work machine (virtual desktop) ───────────────────────────────┐
  │                                                                                               │
  │  browser ──► UI server (127.0.0.1) ──reads──► state dir: runs/, logs/, locks/, seen/          │
  │                  │ edits                                ▲                                     │
  │                  ▼                                      │ writes                              │
  │  Startup folder ─► jobs.toml ──sync──► Task Scheduler ──starts──► runner (headless)           │
  │  (sync + remind    (source of truth)    CC-<job>, CC-remind        ├─ preconditions           │
  │   at sign-in)                                                       ├─ steps (logged)          │
  │                                                                     ├─ postconditions          │
  │                                                                     └─ Windows notification    │
  └───────────────────────────────────────────────────────────────────────────────────────────────┘
```

One Python program, `control_center.py`, with subcommands:

| Command | Used by | Does |
|---|---|---|
| `serve` | the owner (via `control-center.cmd`) | starts the UI server, syncs schedules, opens the browser |
| `run <job> [--trigger manual\|scheduled]` | UI and Task Scheduler | one run of one job, end to end (§6.3) |
| `remind` | Startup folder at sign-in; `CC-remind` daily | computes what needs attention and shows one notification |
| `sync-schedules` | `serve`, Startup folder, UI on save | makes Task Scheduler match `jobs.toml` |
| `init` | first install | writes `jobs.toml` from the bundled example and the Startup-folder shortcut |

The UI starts runs by spawning `run` as a detached child process, so a run
survives closing the browser or stopping the UI server.

### 6.2 Configuration — `jobs.toml`

Lives next to `control_center.py` on the network drive (survives a desktop
reset), is **not** in the repository; the repository ships `jobs.example.toml`
with placeholders. Paths may use `{projects}`, `{conda_python}`.

```toml
[settings]
projects   = 'X:\path\to\Projects'          # placeholder in the example
conda_root = '%LOCALAPPDATA%\Anaconda'
conda_env  = 'Analytics'                     # {conda_python} = <conda_root>\envs\<conda_env>\python.exe
remind_at  = '08:30'
port       = 8790                            # CPLAN uses 8780
holidays   = []                              # optional, 'YYYY-MM-DD'; business days are Mon-Fri minus these

[[job]]
id      = 'cplan'
name    = 'CPLAN daily'
group   = 'cplan'                            # jobs in one group never run at the same time
cwd     = '{projects}\cplan'
period  = 'day'                              # day | month: one success per period is enough
schedule = { days = 'business', times = ['07:30', '09:00', '11:00'] }
vars    = { CPLAN_PYTHON = '{conda_python}' }
steps = [
  { name = 'Check files', cmd = 'check.ps1', expect_output = 'RESULT: all files current' },
  { name = 'Refresh',     cmd = 'refresh.ps1 -NoStudio' },
  { name = 'Agent pack',  cmd = 'agentpack.ps1 -NoOpen' },
]
pre  = [
  { check = 'new_file',    glob = '{onedrive}\Projekte\CPLAN\Input\*.csv', kind = 'input' },
  { check = 'files_local', glob = '{onedrive}\Projekte\CPLAN\Input\*.csv' },
]
post = [
  { check = 'modified', glob = 'pipeline\output\cplan_studio_standalone.html' },
  { check = 'modified', glob = '{onedrive}\Projekte\CPLAN\Output\agent-builder\upload\*' },
]
follow_up = 'Re-paste into Agent Builder only if instructions.md, description.txt or starter-prompts.md changed.'

[[job]]
id       = 'geduld'
name     = 'GEDULD monthly'
cwd      = '{projects}\search'
period   = 'month'
schedule = { days = 'business', times = ['18:00'] }
remind_from_day = 5
# steps, pre (new_file mappings\Geduld\*.xlsx, kind = 'input'), post ...

[[job]]
id       = 'brightcove'
name     = 'Brightcove monthly'
cwd      = '{projects}\brightcove_ori'
period   = 'month'
schedule = { business_day = 1, times = ['18:00'] }
# steps, pre, post ...
```

The **schedule** says when attempts happen; the **period** says what counts as
done. `schedule` forms: `{ days = 'business' | 'daily', times = [...] }`,
`{ business_day = N, times = [...] }`, `{ day = N, times = [...] }`, or
`'manual'`. The UI edits `schedule`; everything else is edited in the file.
`{onedrive}` resolves from `%OneDriveCommercial%`, then `%OneDrive%`.

### 6.3 A run

1. **Already done?** A scheduled attempt in a period that already has a
   succeeded run ends at once without a record (manual runs always proceed).
   This applies only to jobs without a `new_file` input check: those run
   their preconditions at every attempt, so a replaced export is processed
   promptly, and end as **no new data** when nothing new is there
   (amended 2026-11-26).
2. **Lock.** One run per job, and per `group`. The lock file holds machine id
   (short hash of the computer name), PID and a heartbeat the runner refreshes
   every 30 s. A lock is stale when its heartbeat is older than 3 minutes, or
   when it is from this machine and its PID is gone.
3. **Preconditions.** All are evaluated so the record lists everything missing.
   - An unmet **input** precondition ends the run as **no new data**: neutral,
     no notification, and only the latest such record per job is kept (so daily
     GEDULD attempts don't flood the history).
   - An unmet **blocking** precondition ends the run as **skipped**, with the
     reasons, and notifies.
4. **Steps,** in order. Each runs as a subprocess in the job's `cwd`, stdout and
   stderr merged into the run's log file, line-buffered (`PYTHONUNBUFFERED=1`).
   A non-zero exit code, or a missing `expect_output` text, ends the run as
   **failed** at that step; later steps are marked not run.
5. **Postconditions.** Checked after the last step; a failure ends the run as
   **failed** with the reason "exited 0 but did not write …" (anti-goal 1).
6. **Seen inputs.** Only after success, the content hashes (SHA-256) of the
   files that satisfied `new_file` are stored in `seen/<job>.json`. A file
   counts as new when its hash is not there — so an export copied by Explorer
   with an old timestamp is still detected, an identical copy or a renamed
   input is not. Entries in the earlier `name|size|mtime` form still count as
   seen. Hashes are cached in `hash-cache.json` by path, size and mtime, so a
   large input is read once. With `name_period` on the check, the run also
   records the months (`periods`) read from the names of the inputs it
   processed; a new input not found under a month name after the steps
   fails the run and stays new. Cloud-only and unreadable files are never
   hashed and count by their legacy fingerprint. A succeeded record without
   `periods` (older version) counts by its start time (amended 2026-11-26).
7. **Record.** Written at start and updated after every step with the heartbeat.
   A record still "running" whose heartbeat is stale shows as **interrupted**.
8. **Notify.** A Windows notification for every scheduled run that ends
   failed, skipped or succeeded, and for failed manual runs. Not for
   "no new data".
9. **Cancel.** The UI can cancel a running run: the runner's process tree is
   killed (`taskkill /T /F`), the run ends as **cancelled**.

Outcomes: `succeeded`, `failed`, `skipped`, `no new data`, `cancelled`,
`interrupted`.

### 6.4 Python environments

Every step runs as
`cmd /c call "<conda_root>\condabin\conda.bat" activate <conda_env> && <command>`,
which is what an Anaconda Prompt does, with the job's `vars` added to the
environment. A `.py` step's command is `python <script> <args>`; a `.ps1` step's
is `powershell -NoProfile -ExecutionPolicy Bypass -File <script> <args>` (the
pattern of the CPLAN `.cmd` files). For CPLAN, `vars` sets `CPLAN_PYTHON` to the
Analytics interpreter — the same one the owner uses by hand — so the launchers
find it whether or not the variable is set on the machine. The Control Center
itself needs only the Python standard library (3.11+ for `tomllib`; the
Analytics environment has 3.12) and is started with that interpreter.

### 6.5 Checks

| Check | Meaning |
|---|---|
| `new_file glob` | at least one match whose content hash (or legacy fingerprint) is not in `seen/<job>.json`; optional `name_period` regex with groups `y`, `m`: a month job is done only when a succeeded run processed a file of the current month |
| `files_local glob` | at least one match, none is a cloud-only OneDrive placeholder (file attributes `0x400000` or `0x1000`) |
| `exists path` | path exists |
| `http_reachable url` | any HTTP response within 20 s through the system proxy |
| `modified glob` (post) | at least one match modified after the run's start |
| `expect_output text` (on a step) | the step's output contains the text |

Each precondition is `kind = 'blocking'` unless marked `kind = 'input'`.
Preconditions are also evaluated, read-only, whenever the UI lists the jobs, so
the Run button can be disabled with the reason beside it (an unmet *input*
precondition does not disable it — a manual run then ends as "no new data").

### 6.6 Due and reminders

- A job is **done** for the current period once a run succeeded in it (day =
  calendar day; month = calendar month).
- **CPLAN (day):** on a business day, **overdue** once the last scheduled
  attempt has passed without success. If every attempt that day ended "no new
  data", the state is **no export today** — shown neutral, mentioned once in the
  next reminder (it may mean the export pipeline broke).
- **GEDULD (month):** **due** from the 1st; from `remind_from_day` the reminder
  says "GEDULD not run this month — download the export into `mappings\Geduld`".
- **Brightcove (month):** **due** from its first business day; **overdue** once
  the scheduled attempt has passed without success.

`remind` runs at sign-in (Startup folder) and daily at `remind_at` (`CC-remind`)
and shows one notification summarising: overdue jobs, missing inputs past their
reminder day, scheduled runs that failed or were skipped since the last
reminder, and interrupted runs. Nothing to say → no notification.

### 6.7 Scheduling

`sync-schedules` makes Task Scheduler match `jobs.toml`:

- one task per scheduled job, named `CC-<job id>`, with one trigger per
  scheduled time; for `business_day = N` the task triggers daily and the runner
  decides whether today is the Nth business day (Task Scheduler cannot express
  it); `CC-remind` daily at `remind_at`;
- per user, `LogonType Interactive`, `RunLevel Limited`, `StartWhenAvailable`
  (a missed attempt starts after the next sign-in), `ExecutionTimeLimit` 6 h,
  "do not start a new instance" if one is running;
- action: the Analytics interpreter running
  `control_center.py run <job> --trigger scheduled`, window hidden;
- tasks named `CC-*` that `jobs.toml` no longer mentions are removed; nothing
  else in Task Scheduler is touched.

### 6.8 State

`state/` next to `control_center.py` on the network drive:

- `runs/<job>/<yyyymmdd-hhmmss>.json` — one record per run: trigger, machine
  id, start, end, outcome, per-step name/exit code/duration, precondition and
  postcondition results, PID and heartbeat while running.
- `logs/<job>/<yyyymmdd-hhmmss>.log` — the merged output.
- `locks/<job>.lock`, `locks/group-<group>.lock`; `seen/<job>.json`.
- Retention: the newest 50 runs per job; older records and logs are deleted.

Plain files instead of SQLite because the state lives on a network share, where
SQLite locking is unreliable; volumes are tiny.

### 6.9 UI

A single page served by `serve`; vanilla HTML/JS, design-system CSS inlined, no
CDN (offline-safe). Polls every 2 s while a run is active, every 30 s otherwise.

```
 Control Center                                                         updated 08:31
 ──────────────────────────────────────────────────────────────────────────────────────────
 Job                 Schedule                 Last run            Outcome        State
 CPLAN daily         workdays 07:30 (+2)      today 07:30 (14m)   ✓ succeeded    done today    [Run]
 GEDULD monthly      on new export            03.11. (6m)         ✓ succeeded    ● due         [Run]
   No new GEDULD export in mappings\Geduld — download it
 Brightcove monthly  1st business day 18:00   01.12. step 2/6     ✗ failed       ● overdue     [Run]
 CPLAN stop servers  manual                   yesterday 18:02     ✓ succeeded    —             [Run]
```

- **Job row** as above; a precondition line appears only when one is unmet.
- **Run view** (click a row): steps with state and duration, live log tail
  (last 500 lines, full log openable), Cancel, follow-up note after success.
- **Schedule editor** per job: manual / days (business or every day) + times /
  Nth business day + times / day N + times.
- **History** per job: last 50 runs, outcome, duration, link to log.

### 6.10 Distribution and install

`scripts/build_installer.py` bundles `control_center.py`, the page, the inlined
CSS and `jobs.example.toml` into **one pure-ASCII `install_control_center.py`**
(same pattern and drift test as the probe). On the work machine:

1. Paste it into a file next to the projects, run it with the Analytics
   interpreter → it writes `control_center.py`, `control-center.cmd`,
   `jobs.example.toml`.
2. `control-center.cmd init` → `jobs.toml` and the Startup-folder shortcut; the
   owner fills in `projects`.
3. `control-center.cmd` → serves, syncs schedules, opens the browser.

Updates: paste the new installer, run it; it overwrites the program files and
never touches `jobs.toml` or `state/`.

### 6.11 Testing

- **Core logic on any OS** (pytest): schedule and due rules (business days,
  holidays, periods, attempts), checks on temp files (including fingerprints and
  placeholder attributes faked), the runner with fake steps (success, failing
  step, missing expected output, exit 0 without output, cancel, stale lock from
  this and from another machine, group exclusion), record writing and retention,
  config parsing, installer drift.
- **Windows adapters** (Task Scheduler, notifications, Conda wrapping, process
  tree kill, Startup shortcut) behind small interfaces with fakes in the tests;
  verified by hand on the work machine with a checklist in the README.
- The repository's public-safety check runs as git hooks.

## 7. Decided by the owner

- Approach B: Task Scheduler runs the schedule; the Control Center is the cockpit.
- It must remind of due runs and check preconditions.
- Scheduled runs should happen in the evening and before the owner signs in, as
  far as the virtual desktop allows.
- All jobs, CPLAN included, use the Conda environment `Analytics`.
- CPLAN: the export lands about 07:05; the standalone that matters is the
  studio (`cplan_studio_standalone.html`).
- GEDULD: the export is downloaded by hand, on no fixed day.
- Brightcove: first business day of the month.

## 8. My calls (open to correction)

- Python standard library only; no pip installs on the work machine.
- `jobs.toml` + plain-file state on the network drive, next to the program.
- Outcomes `skipped` (blocking precondition) and `no new data` (input
  precondition) are distinct from `failed`; "no new data" never notifies.
- New input is detected by fingerprint, not by comparing against the last run's
  time.
- CPLAN attempts at 07:30, 09:00, 11:00; GEDULD checked every business day at
  18:00 with a reminder from the 5th; Brightcove at 18:00; reminder at 08:30.
- Business days are Monday to Friday; holidays only if listed in `jobs.toml`.
- CPLAN `setup.ps1` stays outside (it prompts for a password); CPLAN stop is
  offered as a manual job.
- `check.ps1` is judged by its `RESULT:` line, since it always exits 0.
- Postconditions are mandatory for every job that produces a file.
- No always-on server; notifications come from the runner and `remind`.
- Port 8790.

## 9. Left to the builder

- Exact command lines and output paths per job, confirmed against each
  project's scripts and README (§5 is the starting point).
- How Windows notifications are raised without admin and without extra modules
  (WinRT toast via PowerShell is the expected route; a fallback is acceptable).
- Creating the Startup-folder shortcut without extra modules.
- Page layout details within the design system.
- Log tailing mechanics and the polling API shape.
