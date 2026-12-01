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
4. Edit `jobs.toml` and save it as UTF-8 (Notepad: "Save as", encoding UTF-8).
   Set `projects` under `[settings]` to a drive-letter path such as
   `X:\path\to\Projects`, not a UNC path (`\\server\share\...`): steps run
   through cmd.exe, which cannot use a UNC working directory. Check the paths
   in the job checks as well.
5. `control-center.cmd serve` (or just `control-center.cmd`, for example by
   double-click) starts the UI at `http://127.0.0.1:8790/`, registers the
   schedules and opens the browser.

The installer is generated. After changing the app, run
`python scripts/build_installer.py` (`--check` fails when it is stale).

### Updating

Paste the new `install_control_center.py` over the old one and run it again,
from the same Anaconda Prompt with `Analytics` activated: `control-center.cmd`
is rewritten to pin whichever interpreter ran the installer. It overwrites the
program files and `control-center.cmd`, and never touches `jobs.toml` or
`state/`. Restart `serve` afterwards.

Upgrading to content hashes: `jobs.toml` is never touched, so add
`name_period` to the GEDULD check in the live `jobs.toml` by hand:

```toml
  { check = 'new_file', glob = 'mappings\Geduld\*.xlsx', kind = 'input', name_period = 'GEDULD_(?P<y>[0-9]{4})_(?P<m>[0-9]{2})' },
```

## Commands

| Command | What it does |
|---|---|
| `control-center.cmd init` | creates `jobs.toml` (kept if present) and the Startup shortcut |
| `control-center.cmd serve` | local web UI on `127.0.0.1`, syncs the schedules first (also what a bare `control-center.cmd` does) |
| `control-center.cmd run <job>` | runs one job once (Task Scheduler calls it with `--trigger scheduled`) |
| `control-center.cmd remind` | syncs the schedules, then shows the reminder toast |
| `control-center.cmd sync-schedules` | makes Task Scheduler match `jobs.toml` |

## Where things live

- `jobs.toml` next to the app: the job definitions. Not tracked, never
  overwritten by the installer.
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
  to earlier or later ones. Weekends and the `holidays` from `jobs.toml` are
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

These jobs live in `jobs.ui.toml` next to `jobs.toml`. The file is owned by
the page: it is regenerated on every change, so hand edits and comments are
not kept. Before each change the previous version is copied to
`state\backup\`. If `jobs.ui.toml` cannot be read, the page shows the error
above the list, keeps the `jobs.toml` jobs usable and refuses page-job
changes until the file is fixed or removed.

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

Which days count as holidays is only what `holidays` in `jobs.toml` lists;
business days are Mon-Fri minus those dates.

A page job runs in the script's folder, in the Analytics conda environment;
it counts as succeeded when the script exits with code 0.

### In jobs.toml

Copy a `[[job]]` block from `jobs.example.toml` into `jobs.toml` and adjust
id, name, `cwd`, `period`, `schedule`, `steps`, and the `pre`/`post` checks.
Keep `schedule` on one line (the UI rewrites exactly that line). Output paths in
the checks must be confirmed against the project before the first real run.
The next `serve`, `remind` or `sync-schedules` registers the new task.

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
`jobs.toml` is wrong (the conda location, a job's `cwd`, or a step's script).
Copy `tools/check_paths.py` next to `control-center.cmd` and run it with the
same interpreter (`python check_paths.py`). It prints OK / MISSING for the conda
activation script, every job folder, every step's script and every folder the
checks look in. Fix each MISSING line in `jobs.toml`.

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
never from the work machine.

## Repository safety

This repository must stay safe to publish. Activate the checks once per clone:

```bash
git config core.hooksPath .githooks
scripts/check_public_safe.sh --tree && scripts/check_public_safe.sh --history
```

Environment-specific values go into the untracked `.local/denylist.txt`.
