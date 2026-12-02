# Output delivery - design

Date: 2026-12-02. Extends `2026-12-02-page-owned-config-design.md` (the page
owns `jobs.toml`) and `2026-11-26-control-center-design.md` (runs, checks).

## Intent

The owner wants to decide in the page where a job's output ends up, without
touching the job's scripts: pick a folder in the UI, and the output lands
there. The point is that **someone without coding skills** can set the
Control Center up to their needs. Today an output's location is whatever the
script says, and the scripts say it in many ways. Two real projects show the
range:

- CPLAN builds its paths in code: `pipeline/output/...` relative to the
  repository, the agent pack in the OneDrive CPLAN `Output` folder with a
  local fallback, and it already accepts overrides (`-Out` on
  `agentpack.ps1`, which passes `--out` to `build_agent_pack.py`; the
  `CPLAN_AGENT_DIR` environment variable).
- Brightcove mixes five patterns in one project: relative to the working
  folder (`csv/...`), an environment variable with a written-out default
  (`REPORTS_BASE_PATH`) plus a next-month `YYYY_MM` folder, a config dict
  (`OUTPUT_PATH`), a fully written-out drive path (`Q:/Brightcove/Reporting/
  ...`), and next to the script (`parquet/`).

Reading a script's output paths from its code cannot cover this. So the
Control Center **observes** what a run writes, lets the user pick outputs
from that list, and then either **redirects** the output through a setting
the script already offers, or **copies** it after the run.

Decided by the owner (2026-12-02):

- **Approach A plus B** (see Approaches): copy after the run, and use a
  script's own setting where it offers one.
- **The user picks outputs from a list** of what a run wrote; nobody types
  patterns.
- **Newest only is the default; history is chosen per output.** History puts
  each delivery in a subfolder named from a pattern such as `2027_01`.
- **The date for that pattern is the run date by default**, optionally
  shifted (e.g. +1 month), or per output the date found in the source path.
- **Write directly by default where a script offers a setting**; copy only
  where it does not. The owner accepted that a consumer outside the job that
  expects the file at the old place will no longer find it.

## Goals

- G1. Every run records the files it wrote in the job's watched folders.
- G2. The job panel shows those files; the user ticks a file or a folder as
  an output and chooses a folder to deliver it to.
- G3. Per output: newest only (overwrite) or history (dated subfolder from a
  pattern chosen from presets or written with tokens), with the date taken
  from the run date (with an optional shift) or from the source path.
- G4. Where a script offers a setting that controls an output's folder, the
  Control Center sets it, so the script writes there directly. Otherwise it
  copies the output after a successful run.
- G5. The page always says which of the two applies, what the next target
  path will be, and, for direct writing, that the old location stops being
  written.
- G6. A failed delivery is visible, notifies, and can be retried without
  re-running the job.

## Non-goals

- Mirroring: deleting files in a target folder that the source no longer
  has. Nothing in a target is ever deleted (see Anti-goals). Consequence,
  accepted: a folder output whose files get renamed (CPLAN's numbered pack
  files) can leave stale files in the target.
- Cleaning up old history folders.
- Changing a script's code, or redirecting writes while a script runs
  (approach C, rejected).
- Finding every output by reading code. Observation is the source of truth;
  the code scan only finds folders to watch and settings to use.
- Delivering outputs of runs that did not succeed.

## Anti-goals (failures even if it works)

- The Control Center deletes or empties anything in a target folder, or
  overwrites a file there other than one with the same name as a delivered
  file.
- A half-written file appears in a target (a copy is always written under a
  temporary name in the target folder and renamed when complete).
- A delivery problem silently reads as success, or, the other way round,
  re-runs a job (Brightcove's API calls) just to repeat a copy.
- A run is held up indefinitely by scanning a slow network drive.
- The run lock goes stale during a long copy (heartbeat every 30 s, stale
  after 3 minutes): long copies keep beating.
- A redirect that the script ignores goes unnoticed (see "Checking a
  redirect").
- The organisation name, absolute local paths, person ids or real job data
  end up in the repository. Tests use neutral paths such as `D:\Tools\...`.

## Constraints

Unchanged: stdlib only (Python 3.11+), every file under `control_center/`
pure ASCII, Windows PowerShell 5.1, no admin rights, the vendored
design-system CSS, installer regenerated with `scripts/build_installer.py`,
`scripts/check_public_safe.sh` must pass. Paths in `jobs.toml` keep their
placeholders (`{projects}`, `{onedrive}`, `%NAME%`) exactly as written.

`jobs.toml` gains a per-job `outputs` list; a `main` without this feature
rejects it as an unknown key. Going back means removing the `outputs` entries
(or restoring a backup from `state/backup/`).

## Approaches

- **A. Copy after the run (chosen, as the base).** The script keeps writing
  where it always has; after a successful run the Control Center copies the
  chosen outputs to the chosen folder. Works for every job today, including
  written-out paths, and never breaks a step or consumer that reads the old
  place. Costs: duplicate files, and the original location must still exist
  and be writable.
- **B. Use the settings a script already offers (chosen, where available).**
  Environment variables read with `os.environ.get(...)` and folder options
  (`--out`, PowerShell `-Out`) are set by the Control Center, so the script
  writes straight to the chosen folder. Cleanest result, one copy; covers
  only outputs whose script offers such a setting.
- C. Redirect writes while the script runs (path rewriting underneath it).
  Rejected: pandas/pyarrow and DuckDB write past Python's file layer, and
  CPLAN overwrites `PYTHONPATH`; it would fail silently.

**Default when both are possible:** write directly (B), chosen by the owner
over "copy by default". The page states the consequence when the folder is
chosen.

## Design

### 1. Watched folders

A run's written files are looked for in the job's watched folders:

1. the job's `cwd` and every step's own `cwd`;
2. the folders of the job's post-check targets;
3. folders found in the job's scripts (see 3): defaults of discovered
   settings, and absolute paths written in the code (drive letter or UNC;
   for an f-string, the literal part before its first placeholder, then its
   folder - `Q:/Brightcove/Reporting/daily_..._{category}.csv` gives
   `Q:\Brightcove\Reporting`);
4. the current target folders of the job's outputs (so a direct write is
   seen at its new place);
5. folders the user added with **Add folder to watch** (stored on the job).

The page lists the watched folders and where each came from, so a missing
output can be explained ("not in a watched folder - add one").

### 2. Recording what a run wrote

After the steps and post-checks, before the run ends, the runner lists files
under each watched folder whose modification time is at or after the run's
start (truncated to whole seconds, as post-checks do). Limits, so a slow
network drive cannot hold the run up:

- depth: a few levels below each watched folder (builder's call; 4 is a
  reasonable start);
- a time budget for the whole scan (builder's call; ~30 s), after which the
  list is marked incomplete and the panel says so;
- a cap on recorded entries (builder's call; ~1000), marked when hit;
- the Control Center's own `state/` is never listed.

Each entry: path (as found), size, modification time. Stored with the run
(`written`; the builder may keep it beside the run record for size), so the
panel can show it per run and **Deliver again** can use it. Failed runs are
recorded too, so the list helps explain a failure, but they never deliver.

Two jobs that run at the same time and write into the same watched folder
would each record the other's files, because recording goes by
modification time. This is accepted (designer's call). It only matters when
a rule covers that shared folder. The remedy is the existing `group`: jobs
in one group never run at the same time. The README says so.

### 3. Finding the settings a script offers

The scan reads files as text, never imports or runs them (like
`script_args.py`). Which files: every `.py` a step runs; for a `.ps1` step,
the step's script itself and the Python modules or files it calls
(`-m package.module` or a `.py` path, resolved against the step's folder).

What it collects:

- **Environment settings:** `os.environ.get("NAME", default)`,
  `os.environ["NAME"]`, `os.getenv(...)`, where the name is a literal or a
  module-level string constant (`AGENT_DIR_ENV = "CPLAN_AGENT_DIR"`). Default
  kept when it is a literal; otherwise "computed".
- **Folder options:** argparse options of the step's Python script
  (`script_args.py` already reads them), and the `param(...)` block of a
  `.ps1` step (`[string]$Out`).
- **Written-out paths:** absolute path literals, as in 1.3, with file and
  line, so the page can say "written out in `Reporting/4_concat.py`, line 27"
  for outputs that can only be copied.

Many collected names are not output settings (`OneDriveCommercial`,
`CPLAN_PYTHON`, `NETWORK_USER_ID`). A setting is offered for an output only
when it is **linked** to it:

- automatically, when the setting's current value (job `vars`, else the
  literal default) is a folder that contains the output's observed path; or
- by the user: an output's "How" choice lists the folder-like settings the
  scan found (names containing DIR, PATH, OUT, FOLDER, ROOT, DEST, or an
  option whose help/default looks like a path - builder refines) with the
  file and line they come from.

An output with a linked setting is delivered by writing directly (B) unless
the user switches it to copy. Without one, it is copied (A). Neither the
real CPLAN nor the real Brightcove settings link automatically
(`CPLAN_AGENT_DIR` has no default, `REPORTS_BASE_PATH`'s default is
computed), so the user's choice in the "How" list is the normal path for
them; the page offers the likely settings first.

**The folder a setting stands for** (builder-check answer, designer's call).
When a setting is linked, the rule stores the folder the setting points to
today, the **setting folder**. With a literal default or a `vars` value it is
that value. Otherwise the Control Center proposes it: the deepest folder that
contains every file the run wrote in the watched folder the ticked output
was found in. For Brightcove's eleven reports in
`_Reports\<report>\2027_02\` that is `_Reports`, which is right. The dialog
shows it as "`REPORTS_BASE_PATH` points to `<folder>` today", with the
folder's parent levels to choose from if the proposal is wrong. Everything
below the setting folder is "what the script adds", which is kept when
checking a redirect (7) and when copying instead.

**One rule per setting** (builder-check answer, designer's call). A setting
moves everything it controls, not only the ticked file. So a rule that uses
a setting covers every file the run wrote below the setting folder. The
dialog lists them ("these 11 files move too"), and the message about the old
place names that folder, not one file. A second rule can't use a setting that
another rule of the job already uses: the dialog offers to edit the existing
rule instead.

**A later step that reads the old place** (builder-check answer, designer's
call). If the scan finds the setting folder, or a folder inside it, written
out in the code of a step that runs after the step the setting applies to,
the rule defaults to copy. The dialog explains why: "a later step reads from
here". The user can still switch the rule to the setting. A step that reads
through the same setting (an environment variable applies to all steps)
doesn't trigger this. Reads the scan can't see (paths built at run time) are
not detected. For those, the dialog always says: "If a later step of this job
reads these files from the old place, choose Copy."

### 4. An output rule

Ticking a file or folder in the "written" list creates an output rule. A
rule holds:

- **source**: the folder and, for a file, the file name, with placeholders
  kept where the path starts with a known one; date parts in the path
  (`YYYY_MM`, `YYYY-MM`, `YYYY-MM-DD`, `YYYYMMDD`, `YYYYMM`, `YYYY`) are
  generalized to "any date", so next month's `2027_02` folder still matches.
  The page says so ("matches each month's folder"). A folder output covers
  the files the run wrote anywhere below it, keeping their relative paths.
- **deliver_to**: a folder chosen with the folder picker (placeholders
  allowed).
- **versions**: `newest` (default) or `history`.
- **subfolder** (history only): a preset - Year_Month `{YYYY}_{MM}`, Date
  `{YYYY}-{MM}-{DD}`, Date and time `{YYYY}-{MM}-{DD}_{hhmm}`, Year `{YYYY}` -
  or Custom with those tokens. The loader must not expand these tokens as
  path placeholders.
- **date**: `run` (default) with a **shift** (signed whole number of days,
  months or years, default 0; month shifts clamp to the month's last day),
  or `source` (offered only for copy rules whose source path has a date part;
  a setting rule's target is fixed before the run, when the source date is
  not known yet).
- **how**: `copy`, or a linked setting (`env:NAME`, or `option:<step>:<flag>`)
  together with its **setting folder** (see 3).
- **required**: set when the rule took over a post-check (see 6). A required
  rule that matches nothing fails the run, as the post-check did.

Stored in the job in `jobs.toml` as an `outputs` list (layout is the
builder's call, consistent with `config_doc.py`). Edited only in the page,
through the same versioned config write as every other edit.

A run delivers only files **this run wrote** that match a rule. A rule that
matches nothing in a run shows "not produced by this run" - a note, not a
failure (outputs can vary between runs).

### 5. Delivering by copy (A)

After a run succeeds (post-checks passed), for each copy rule and each
matching written file:

1. Target folder = `deliver_to`, plus the dated subfolder for history.
   `deliver_to` itself must exist; the Control Center never creates it (a
   folder made inside an OneDrive that is not set up syncs nowhere). Dated
   subfolders and a folder output's relative subfolders are created.
2. Copy to a temporary name in the target folder, then replace the target
   file by rename. Only a file of the same name is replaced.
3. Keep beating the run's heartbeat during long copies.

### 6. Delivering by setting (B)

Before the steps run, for each rule with a linked setting, the Control
Center computes the target (`deliver_to` plus the dated subfolder for
history, with the run date) and:

- `env:NAME`: sets `NAME` for the run's steps (as `vars` are), overriding a
  value in `vars`;
- `option:<step>:<flag>`: adds or replaces that option on that step's
  command line for this run.

`deliver_to` must exist, as a pre-condition of the run: a missing folder
stops the run before it starts, with a clear message, like the existing
blocking pre-checks. The dated subfolder is created before the run.

History and dates with a setting: the script may add its own subfolders
below the folder it is given (Brightcove adds `<report>\<YYYY_MM>`). The
preview says so: "X:\Team\Brightcove\2027_02\ (the script adds its own
subfolders)".

Post-checks (builder-check answer, designer's call): if a post-check's
target is inside the setting folder, saving the rule shows that check and
**replaces** it with the rule. The check is removed from `post`, and the rule
is marked `required`. With history the target changes every run, so a fixed
post-check target can't follow it. The redirect check in 7 is the stricter
test anyway: it asks whether the output was written at the new place. No
tokens are added to post-check targets.

### 7. Checking a redirect

After the run, for each setting rule:

- **Written under the new target:** the files the run wrote there are
  delivered.
- **Written under the old setting folder instead** (the script ignored the
  setting): the Control Center copies those files to the target as a
  fallback. It keeps their path below the setting folder, so
  `<setting folder>\<report>\2027_02\x.csv` becomes
  `<target>\<report>\2027_02\x.csv`. The rule is marked "setting had no
  effect - copied instead" until a run honours it.
- **Written in neither place:** the rule shows "not produced by this run". If
  the rule is `required`, the run fails ("exited 0 but did not write"), as
  the replaced post-check would have.

Only "written in neither place" can fail a run. Delivery problems never do
(see 8).

### 8. Outcome, notification, retry

- Delivery runs inside the run, after post-checks, under the run's lock.
- A run whose steps succeeded stays **succeeded** even when a delivery
  fails: the period is done and no scheduled attempt re-runs the job. The
  run carries a delivery status per rule (`delivered`, `not produced`,
  `failed` with the reason, `copied instead`), the panel and the board show
  "Succeeded - 1 output not delivered" with a warning cue, and a Windows
  notification is sent (as for failures).
- **Deliver again** on a run with failed deliveries copies again from that
  run's recorded written files (current content at the source). It does not
  re-run the job. Not offered when the source files are gone.

### 9. The page

In the job panel, a section **Outputs** (placement next to Latest run is the
builder's call):

```
Outputs                                       Deliver to
communications.parquet   pipeline\output     X:\Team\CPLAN            copy
agent-pack\              OneDrive\..\Output  X:\Team\CPLAN\pack       setting: -Out
circleone_cms.csv        _Reports\..\{date}  -- not delivered --      [Deliver...]

Written by the latest run (37 files)  [show]       Watched folders (5) [show]
```

- Before any run with a written list: "Run the job once to see what it
  produces."
- The written list is grouped by folder, with a tick per file and per
  folder. Ticking opens the delivery dialog.
- Delivery dialog: Deliver to (folder picker), Versions (Newest only /
  Keep history), Subfolder (presets, Custom), Date (Run date with shift /
  Date from source folder), How (Copy / a setting, with file and line),
  and a live preview of the next target path. For a setting: "From the next
  run, the script writes here directly; the file will no longer appear in
  `<old folder>`."
- Each output row shows its last delivery status; **Deliver again** where
  it failed; "written out in `<file>`, line N" where only copy is possible.
- **Add folder to watch** (folder picker) and the list of watched folders
  with their origin.
- UI labels exactly as above, so the user guide can refer to them; the guide
  gets a short chapter on outputs (screenshots from demo data only).

### 10. Test install

Deliveries happen in a test install too, because its runs are real. The
confirmation before **Run** names the delivery targets in addition to the
existing text.

## Left to the builder

Scan depth, time budget and entry cap; the exact folder-like-name heuristic
for the "How" list; the `outputs` layout in `jobs.toml` and run-record field
names; where in the panel the section sits; how the written list is paged or
collapsed; API shape. Tests with neutral paths and fakes for the file system
and platform, as the existing tests do.
