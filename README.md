# Control Center

A local control center for recurring data jobs on a Windows work machine without
admin rights: shows when each job last ran and whether it succeeded, checks a
job's preconditions before it runs, reminds of due runs, and schedules runs
through Windows Task Scheduler so they happen while the user is away.

## Install on the work machine

No git, no downloads: the whole app travels as one pure-ASCII file. It needs
Python 3.11 or newer (standard library only).

1. Copy the content of `install_control_center.py` into a file of that name on
   the work machine (next to the projects, on the network drive).
2. Run it with the interpreter the jobs should use, the Conda `Analytics` one:
   open the Anaconda Prompt, then

   ```bat
   conda activate Analytics
   cd /d X:\path\to\control-center
   python install_control_center.py
   ```

   (or `python install_control_center.py <target_dir>`). It writes the
   `control_center/` package, `jobs.example.toml` and `control-center.cmd`, which
   pins that interpreter.
3. `control-center.cmd init` creates `jobs.toml` from the example and the
   Startup shortcut `Control Center sign-in`.
4. `control-center.cmd serve` (or just `control-center.cmd`, for example by
   double-click) starts the UI at `http://127.0.0.1:8790/`, registers the
   schedules and opens the browser.
5. Configure in the page, not in a file: see [Configuration](#configuration).
   Open **Settings** and set the Projects folder (`projects`) to a drive-letter
   path such as `X:\path\to\Projects`, then check the paths of the jobs and
   their checks.

The installer is generated. After changing the app, run
`python scripts/build_installer.py` (`--check` fails when it is stale).

### Updating

Paste the new `install_control_center.py` over the old one and run it again,
from the same Anaconda Prompt with `Analytics` activated: `control-center.cmd`
is rewritten to pin whichever interpreter ran the installer. It overwrites the
program files and `control-center.cmd`, and never touches `jobs.toml` or
`state/`. Restart `serve` afterwards.

### Test install

To try a new version next to the live one, install it into its own folder with
`--test`:

```bat
conda activate Analytics
cd /d X:\path\to\control-center-test
python install_control_center.py --test
```

Then copy `jobs.toml` and `jobs.ui.toml` (if there is one) from the live folder
into the test folder and start it with `control-center.cmd serve`. The folder
carries a `TEST_INSTALL` marker, and the page says so. It differs from the live
install in four ways:

- It listens on the configured `port` + 1 (8791 when the live one uses 8790),
  so both can run at once.
- It registers no Task Scheduler tasks and creates no sign-in shortcut.
- **Run** asks first: "This runs the real commands against the real project
  folders. Make sure the live install is not running this job."
- It runs the real commands against the real folders, so use it with that in
  mind; it only keeps its own `state/`.

The copied `jobs.toml` is converted when `serve` starts (see below), in the
test folder only; the live files are not touched.

### Going live

1. Merge the branch to `main`.
2. Stop `serve`. A running `serve` reads `index.html` from disk on every page
   load, so once the files are replaced it would hand out the new page against
   its old API.
3. Paste the new `install_control_center.py` over the live one and run it
   without `--test`, as in Updating.
4. Start `serve` again.

If the live `jobs.toml` is still the hand-written one, `serve` converts it
once: it reads `jobs.toml` and `jobs.ui.toml`, checks that every job loads
exactly as before, writes one page-owned `jobs.toml` and moves `jobs.ui.toml`
away. Comments inside a job become that job's notes. The originals are kept in
`state/backup/` as `jobs-before-page-<stamp>.toml` and
`jobs.ui-before-page-<stamp>.toml` and are never pruned. Tasks keep their
`CC-` names, so nothing in Task Scheduler changes. If the conversion fails,
nothing is changed and the page says why.

### Going back to the previous version

1. Stop `serve`.
2. Paste the previous installer over `install_control_center.py` and run it.
3. Copy `state/backup/jobs-before-page-<stamp>.toml` over `jobs.toml` and
   `state/backup/jobs.ui-before-page-<stamp>.toml` to `jobs.ui.toml`.
4. Start `serve` again.

Restore the two files only after the previous version is installed: until
then every scheduled task and the sign-in reminder still start the new
version, which would convert the restored files again.

Jobs added or edited in the page since the conversion are not in those
backups.

## Configuration

All configuration is done in the page. `jobs.toml` next to the app holds it,
but the page owns that file and rewrites it on every change: **Settings**
edits `projects`, `conda_root`, `conda_env`, `remind_at`, `port` and
`holidays`; every job is edited with **Edit job**, new ones are added with
**Add job** or **Add Python job**. A new install starts from
`jobs.example.toml`, which `init` copies. Every job in the example is
`manual`: no Task Scheduler task is registered for it and it never runs on its
own, so a fresh install runs nothing until you schedule a job yourself. Open
the example jobs to see how a job is set up, then edit or delete them.

Paths in a job (`cwd`, a step's `cmd`, a check's `glob`, `path`, or `vars`)
may use:

- `{projects}`, the `projects` setting.
- `{onedrive}`, the OneDrive folder (`OneDriveCommercial`, else `OneDrive`).
- `{conda_python}`, the interpreter `<conda_root>\envs\<conda_env>\python.exe`.
- `%NAME%`, any environment variable.

Rules to follow in a job:

- Use a drive-letter path (`X:\...`) for `projects` and every `cwd`, not a
  UNC path (`\\server\share\...`): steps run through cmd.exe, which cannot
  use a UNC working directory.
- Globs in checks support only `*` and `?` within one folder, no recursive
  `**`.

How a job runs:

- Steps run in order; a step starts only when the one before succeeded.
- `pause_seconds` on a job waits that long before each step after the first (a
  network drive may need a moment to show new files).
- `cwd` on a step runs that step in another folder than the job's.
- Jobs with the same `group` never run at the same time.

Output paths in the checks come from each project's README and must be
confirmed against the project before the first real run.

### Emergency: editing the file by hand

If the page cannot start, `jobs.toml` can be edited in a text editor (save as
UTF-8). The file is validated whenever it is loaded, and an error is reported
instead of guessed. The next save from the page rewrites the whole layout, and
comments are not kept: put remarks into a job's notes in the page instead.

## Commands

| Command | What it does |
|---|---|
| `control-center.cmd init` | creates `jobs.toml` from the example (kept if present) and the Startup shortcut |
| `control-center.cmd serve` | local web UI on `127.0.0.1`, syncs the schedules first (also what a bare `control-center.cmd` does) |
| `control-center.cmd run <job>` | runs one job once (Task Scheduler calls it with `--trigger scheduled`) |
| `control-center.cmd remind` | syncs the schedules, then shows the reminder toast |
| `control-center.cmd sync-schedules` | makes Task Scheduler match `jobs.toml` |

## Where things live

- `jobs.toml` next to the app: the settings and job definitions, owned by
  the page. Not tracked, never overwritten by the installer. Earlier versions
  are in `state/backup/`.
- `state/` next to the app: `runs/` (one JSON record per run), `logs/`,
  `locks/`, `seen/` (content hashes of processed inputs), `hash-cache.json`
  (so large inputs are read once, not on every page refresh). Plain files,
  because SQLite locking is unreliable on a network share. The newest 50 runs
  per job are kept, with their full output in `logs/`.
  `history/<job>.jsonl` keeps one line per finished run for good: trigger,
  start, end, outcome, and each step's start, end, exit code and seconds.
  It is never pruned; the first run after an update starts it with the
  records already there. The detail panel's **Typical duration** shows the
  average, longest and last duration of the successful runs, per job and per
  step. Each line is plain JSON, so Excel (Power Query) or pandas
  (`pd.read_json(path, lines=True)`) reads it directly. A scheduled run or the
  reminder that crashes unexpectedly (no console under `pythonw`) shows a
  notification and appends the traceback to `state/cli-errors.log`.
- Task Scheduler: tasks named `CC-<job id>` plus `CC-remind`. Nothing else in
  Task Scheduler is ever modified or deleted.

## The page

The page answers one question first: does anything need you? The line at the
top says so in a sentence ("2 jobs need attention", "All 8 jobs are on
track") and names the jobs concerned. The browser tab repeats it, with the
count in the title and a red icon, so a tab in the background still tells.

Below it, the board shows one row per job with a lane of time beside it:

- A filled square is a run that happened (dark = succeeded, red = failed or
  interrupted, bronze = skipped because a precondition was not met, grey =
  cancelled). A hollow square is a check that found no new data. Hover for
  the details, click to open that run.
- A thin tick right of the "now" line is a scheduled attempt that will
  actually run as things stand: attempts in a period that is already done
  are left out, the way the scheduler skips them.
- **Day**, **Week** and **Month** set the stretch of time; the arrows move
  to earlier or later ones. Weekends and the `holidays` from the settings are
  shaded.
- The left edge of a row is red when the job needs you (overdue, failed, or
  due but blocked) and bronze when it is due. The buttons above the board
  filter by these states.

Click a job to open it beside the list: status, next run, last success, the
typical duration and how many of the recorded runs succeeded; the steps of
the shown run; the checks it made; its output with error lines marked
(**Jump to the error**, **Follow** while it runs, **Copy**); the typical
duration per step; and the history, as bars and as a table. The address then
carries the job (`#job=cplan`), so a reload or a bookmark returns to it.

**Run N waiting jobs** starts every job that is overdue or failed and can
run, one after another. That queue lives in the page: it stops if the tab is
closed before the last job has started.

**Recent activity** under the board lists the latest runs of all jobs.

Keys: `J`/`K` next/previous job, `R` run, `E` edit schedule, `Esc` close,
`/` find, `D`/`W`/`M` range, `T` back to today, `?` shows this list.

The **Guide** button at the top opens the user guide at `/guide`, a
step-by-step manual with screenshots that the server hands out like the page
(no network needed). The small **?** links next to the editor's **Checks**,
**Period** and **Folder** fields, the schedule dialog's period and
**Settings** open the matching chapter in a new tab. The guide prints to PDF
from the browser (Print, Save as PDF, A4): the cover is its own page and
images are not split across pages.

## Outputs

A job can deliver the files it writes to a folder of your choice, for example
a team share. All of it is set on the job's page, in the **Outputs** section;
`jobs.toml` keeps it as the job's `outputs` list (and `watch` for folders added
by hand).

**Watching and recording.** After a run's steps and checks, the Control Center
lists the files written during the run in the job's watched folders: the job
and step folders, folders of post-checks, folders written out in the scripts,
the folder of an output delivered by a setting and the run's target for it
(never a copy's target, which only grows with each delivery), and any folder
added with **Add folder to watch**. The job's own folders are scanned first.
The **Outputs** section shows the list and where each folder comes from.
Limits: 4 levels below a watched folder, 30 seconds for the whole scan, 1000
entries; an unreachable folder is skipped and named, and `state/` is never
listed.

**Choosing an output.** Unfold **Written by the latest run** and tick a file or
a folder. The dialog asks for the folder (**Deliver to**, an absolute folder
with a drive letter or a `\\server\share` path, which must exist; the Control
Center never creates it) and how:

- **Copy**: the script keeps writing where it always has. After a successful
  run the file is copied to a temporary name in the target folder and
  renamed, so a half-written file never shows. Only a file of the same name is
  replaced; nothing else in the target is touched or deleted.
- A script setting (an environment variable or folder option the scan found,
  listed as `setting: NAME`; settings that do not look like a folder only
  after **Show all settings**): the Control Center sets it, so the script
  writes straight to the target. With a setting the old place is no longer written;
  a consumer that reads it there needs **Copy**. The dialog says so, and
  chooses **Copy** itself when a later step of the job reads the old place.
  One setting serves one output. With a setting the script itself writes into
  the chosen folder, so the promise that nothing in the target is deleted or
  touched covers copies only. The dialog proposes the folder the setting
  currently points to (a relative value is read in the step's folder) and lets you
  choose any folder from the output's own folder up.

**Newest only or Keep history.** **Newest only** replaces the file of the same
name. **Keep history** puts each delivery into its own subfolder: a preset
(`Year_Month` = `{YYYY}_{MM}`, `Date`, `Date and time`, `Year`) or your own
pattern from `{YYYY}` `{MM}` `{DD}` `{hhmm}`. The date comes from the run
(**Run date**, optionally shifted by days, months or years, for example -1
month for a report about the month before) or from the file's path
(**Date from source folder**; the path then holds `<date>`, which matches
`2026-11`, `2026_11-30` and similar, but not numbers like `report_2027_13.csv`).

**When delivery fails.** A target folder that is missing, a file held open in
Excel or an unreachable drive makes that output `failed`; the run stays
`succeeded`, the board adds "Succeeded - N output(s) not delivered" and the
output's row shows the reason. Fix the cause and click **Deliver again**: it
repeats the copy of that run's files without running the job. If a file was
moved or deleted since the run, the row says "source file no longer exists";
run the job again instead. A delivery
result is one of `delivered`, `not_produced`, `failed`, `copied_instead`
(a setting that had no effect, so the file was copied).

**Jobs writing into one folder.** Give jobs that write into the same folder
the same `group`: the recorded list of a run is "files written since it
started", so runs in parallel would claim each other's files. Jobs of one
`group` never run at the same time.

**Going back to `main`.** An older version rejects `outputs` and `watch` as
unknown keys. Remove both from every job in `jobs.toml`, or restore a backup
from `state/backup/`, before installing the previous version.

## Adding a job

### From the page

For a job that runs one Python script, or several one after another, use
**Add Python job** on the page. A file dialog opens on the machine (in front
of the browser, starting in `projects`); the page waits until you have chosen.
Several files can be chosen at once (Ctrl or Shift and click). Then give the
job a name and a schedule, and save: the job is created, its task is
registered in Task Scheduler and the job is selected. A job added this way
carries a small "added in page" label in the list; its detail panel offers
**Edit job** (scripts, order, arguments, name, schedule) and **Delete job**
(removes the job and its task after a confirmation; the run history in
`state/` stays).

**Several scripts in one job.** The scripts run from top to bottom, and a
script starts only when the one before succeeded (exit code 0); if one
fails, the run ends there and the rest is not run. Chosen files are listed
by name, so `01_...`, `02_...` start in the right order. To change the
order, drag a script by the grip on its left, or focus the grip and press
the up or down arrow. **Add scripts** adds more, the cross removes one.
**Wait between scripts** (10 seconds unless changed, 0 to 3600) pauses
before each script after the first, so a network drive can show the files
the next script reads; the waiting script shows as "starts shortly" and the
output notes the wait. Each script runs in its own folder. The whole job
has one schedule, one Run button and one output; every script is a step with
its own status and typical duration.

**Arguments by choice.** For each script the page reads the options it
defines with `argparse` (from the file's text; the script is not run) and
offers them as a form under **Arguments**: a tick box for a switch such as
`--full`, a list for an option with `choices`, a field for a value, with the
script's help text beside it. What you pick is shown as the argument line
and saved with the job, so it applies to every run, scheduled ones too.
**Other arguments** takes anything else as you would type it. Only what is
written out in `add_argument(...)` can be read; choices or defaults computed
at run time, and scripts without `argparse`, get the plain text field.

Every job lives in `jobs.toml`, which the page owns: it is regenerated on
every change, so comments are not kept (use a job's notes). Before each change
the previous version is copied to `state\backup\` (the newest 20 are kept).
If `jobs.toml` cannot be read, the page shows the error and refuses changes
until the file is fixed.

**Edit schedule** in the detail panel works for every job. While you pick,
the dialog shows what the schedule will do: its wording and the next five
runs, or what is still missing. The forms are
manual, every day, business days (Mon-Fri), selected weekdays (tick any of
Mon..Sun), monthly on day N and monthly on the Nth business day, each with one
or more times (add or remove a row per time). A selected-weekdays schedule is
stored as, for example,
`schedule = { weekdays = ['tue', 'thu'], times = ['07:30'] }` and registered as
one weekly trigger per time on those days. Holidays do not apply to
selected-weekdays schedules: they run on every ticked weekday.

Monthly on day N never runs on a weekend or holiday: such a day moves to the
next business day. A month without day N (31 in November) uses its last day.
Should the move leave the month, the job runs on the last business day before
instead, so every month has exactly one attempt day.

Which days count as holidays is only what `holidays` in the settings lists;
business days are Mon-Fri minus those dates.

A job added with **Add Python job** runs in the script's folder, in the
Analytics conda environment; it counts as succeeded when the script exits with
code 0.

### Every job in the page

**Edit job** in the detail panel works for every job: name, group, folder,
period, schedule, steps, the checks before and after, the `follow_up` text and
notes. **Add job** creates a new one; **Delete job** removes it and its task
after a confirmation (the run history in `state/` stays). Saving a job or its
schedule registers, changes or removes its task at once; a test install
registers none and the page says "test install: not scheduled".

A `new_file` check finds inputs by content (SHA-256), not by name or date: an
identical copy does nothing, a changed file runs the job. A job with a
`new_file` input check runs at every attempt that finds a new file, even when
its period is already done. Add `name_period` to such a check when the file
name tells which month it holds, for example
`name_period = 'GEDULD_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})'` (named groups `y` and
`m`; single quotes, so no backslashes are needed). A month job then counts as
done only once a file of the current month was processed, so a corrected
November file processed on 1 December leaves December due. Every new input
must end up under such a month name after the steps; if one does not (for
GEDULD: a file for that month already exists, so step 1 leaves the new export
alone), the run fails with "new input not renamed to a month file name" and
the next attempt tries again. To replace a month's file, overwrite it or move
the old one away first. A cloud-only or unreadable file is never skipped: it
counts as new by its name, size and time, so the run surfaces the cause.

## Nights, sessions and schedules

Tasks are registered per user (interactive logon, no admin) with
`StartWhenAvailable`. They run while the session is locked, and when the
desktop window is closed (session disconnected) as long as the machine is
awake. If an attempt was missed, for example because the machine was off or
the session was gone, Task Scheduler starts it after the next sign-in. So:
lock the session (`rundll32.exe user32.dll,LockWorkStation`; Win+L is swallowed
by the virtual-desktop client) and close the window as usual, but do **not**
sign out: signing out ends the session and nothing runs until the next
sign-in. The Startup shortcut runs `remind` at sign-in, which re-syncs the
schedules and shows what is due.

Night test (2026-11-26/27): after the desktop window was closed, the machine
kept running for about half an hour (the 18:00 tasks ran), then slept until
about 08:44, with a short wake at about 01:15. The missed attempts ran at the
wake, before sign-in, through `StartWhenAvailable`. So evening attempts belong
in the first half hour after leaving; later ones run at the next wake.

While a run lasts, from its checks to its final record, the runner asks
Windows not to put the machine to sleep (`SetThreadExecutionState` with
`ES_SYSTEM_REQUIRED`, no admin). It ends with the run, or with the runner's
process if that dies. The screen may still switch off and the session may
still lock as the organisation's policy says; the run continues behind the
lock. Whether this also holds the virtual desktop awake after a disconnect
depends on who puts it to sleep: Windows itself (then it does) or the
virtual-desktop platform (then it does not). Not yet verified.

Catch-up after sign-in only helps schedules that attempt every (business) day:
a missed attempt runs later the same day. A missed attempt of an Nth-business-day
or day-N schedule is not run on a later day; the job then shows as overdue and
the reminder says so, so start it with Run.

## Troubleshooting paths

A step failing with "The system cannot find the path specified" means a path in
the jobs is wrong (the conda location, a job's `cwd`, or a step's script).
Copy `tools/check_paths.py` next to `control-center.cmd` and run it with the
same interpreter (`python check_paths.py`). It prints OK / MISSING for the conda
activation script, every job folder, every step's script and every folder the
checks look in. Fix each MISSING line in the page.

To see when Task Scheduler last started each job and with what result, copy
`tools/task_status.cmd` anywhere on the work machine and double-click it. It
lists every `CC-*` task with its last run, result code (`0x0` = OK), next run
and state.

To see who puts the machine to sleep after a disconnect, copy
`tools/sleep_check.py` anywhere on the work machine and run
`python sleep_check.py` (read-only; `--days N`, default 7). It prints the
sleep, wake, clock-jump and session events with the power settings and ends
with a verdict: Windows slept by itself (a running job keeps it awake), or the
machine was paused from outside (nothing inside Windows helps).

If scheduled runs, reminders or notifications misbehave while manual runs
work, copy `tools/diagnose.py` next to `control-center.cmd` and run
`python diagnose.py` once. It runs the same checks in the console and inside a
temporary scheduled task and prints one compact comparison table.

## Manual checklist on Windows

The Windows adapters are tested with fakes; verify them by hand on the work
machine once after installing:

- [ ] Task Scheduler shows the `CC-*` tasks with the right triggers (one per
      scheduled time, `CC-remind` daily at `remind_at`).
- [ ] A scheduled run with the session locked writes a run record in
      `state/runs/<job>/`.
- [ ] A toast notification appears (reminder and run result).
- [ ] Cancel in the run view kills the whole process tree, not just the shell.
- [ ] The Startup shortcut `Control Center sign-in` exists, and a deleted
      `CC-cplan` is re-registered at the next sign-in.
- [ ] A CPLAN run sets `CPLAN_PYTHON` (the Analytics interpreter) for its steps.
- [ ] The Brightcove reachability check reports reached: in the run view
      the `http_reachable` check is met with `HTTP <code>` (401 without a
      token is fine), not `no answer from ...`.
- [ ] After a missed attempt (PC off or network disabled over the scheduled
      time; do not sign out to test this), sign in and confirm the job ran
      within a few minutes.
- [ ] In **Add Python job**, choosing several scripts at once lists all of
      them, and a two-script job runs the second one only after the first,
      after the wait.
- [ ] **Add Python job** opens the file dialog in front of the browser, and
      choosing a script in a folder whose name has an umlaut (for example
      `Ablage-Ämter`) saves the job with that path intact.
- [ ] A job with a selected-weekdays schedule (for example Tue and Thu)
      shows in Task Scheduler as a weekly trigger on exactly those days.

## Scheduling probe

Before the Control Center, a throwaway probe checked what Task Scheduler allows
on the target machine, see
[`spike/schedule-probe/`](spike/schedule-probe/README.md). Its installer is
generated by `scripts/build_probe_installer.py`.

## Tests

```bash
python -m pytest -q tests
```

## Working on the page

```bash
python scripts/demo.py            # http://127.0.0.1:8791/
```

serves the page against made-up jobs and four weeks of invented runs in every
outcome, in a temp folder (macOS/Linux; needs `python` on PATH). Nothing real
is touched. The page is read from this checkout on every request, so an edit
to `control_center/static/index.html` shows on reload, and **Run** starts
real, short demo runs. Screenshots for documents are taken from this demo,
never from the work machine. `python scripts/demo.py --old-layout` writes the
former hand-written `jobs.toml` and `jobs.ui.toml` instead, so the one-time
conversion at start-up can be watched.

The guide's screenshots come from a staged, invented Control Center
(`scripts/guide_stage.py`, Windows-style paths, a frozen clock), never from a
real one:

```bash
cd scripts/guide-shots && npm install && npx playwright install chromium && npm run shots
cd ../.. && python3 scripts/guide_reduce.py control_center/static/guide/img
```

`guide_reduce.py` needs Pillow (`pip install pillow`). After new shots, run
`python3 scripts/build_installer.py` so the installer carries them.

`shots.mjs` stages into a temp folder, drives the page in Chromium at
1400x900 and removes the folder afterwards; `guide_reduce.py` shrinks each
PNG to a 256-colour palette and fails above 80 KB.

Screenshots come only from the staged folder. `guide_stage.py` refuses any
folder that is not new, empty or already staged by it, so it cannot be pointed
at a real installation by mistake.

## Repository safety

This repository must stay safe to publish. Activate the checks once per clone:

```bash
git config core.hooksPath .githooks
scripts/check_public_safe.sh --tree && scripts/check_public_safe.sh --history
```

Environment-specific values go into the untracked `.local/denylist.txt`.
