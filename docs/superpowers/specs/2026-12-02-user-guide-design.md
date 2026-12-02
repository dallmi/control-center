# User guide in the Control Center - design

Date: 2026-12-02. Builds on `2026-12-02-page-owned-config-design.md` (the
page-owned configuration and the job editor the guide documents).

## Intent

The owner and his colleagues need a user guide inside the Control Center that
explains how to set it up and how to configure jobs: what a job, step, check
and schedule are, how to lay out project folders, how to add and maintain jobs
in the editor, how runs and the board work, what to do when something fails,
and - because colleagues will run **their own** Control Center on their own
machine - a complete setup guide. The guide should have real screenshots.

Decided by the owner (2026-12-02):

- Readers: the owner and colleagues who install and run their own Control
  Center.
- Real screenshots, taken from the demo and shipped inside the installer
  (option 1 of: screenshots in the app / drawn figures / guide outside the app).
- A guide page of its own plus context links from the page (approach C).
- Chapter "Setup" is a full setup guide a colleague can follow without help.
- **Secrets are left out completely.** The guide does not suggest how or where
  secrets are kept, and does not use a secrets file as an example anywhere.

## Goals

- G1. A **Guide** button in the page header (next to "?") opens the guide at
  `/guide` in a new tab.
- G2. One long, printable guide page in the `html-guide` pattern (cover,
  numbered steps with bolded UI labels, screenshots with captions, tip boxes),
  with a table of contents and anchors per chapter, that prints to a clean PDF
  from the browser.
- G3. Real screenshots of the page, taken from the demo with demo data.
- G4. Small "?" context links in the page that open the matching guide chapter:
  next to Checks, Period and Folder in the job editor, the period in the
  schedule dialog, and the Settings dialog.
- G5. The screenshots reach the work machine inside the single installer and
  are written as image files.
- G6. A development script retakes every screenshot from the demo, so the
  guide follows UI changes with one command.

## Chapters

1. **What it does** - jobs, steps, checks, schedules, periods, the board; what
   runs where (Task Scheduler at the set times, the page to watch and edit).
2. **Your folders** - the recommended project layout `<project>\scripts`,
   `input`, `output`, `data`, `docs` (and `dashboard` where there is one); how
   it maps onto the Control Center: `{projects}` is the parent folder, a job's
   folder is the project folder, steps call `python scripts\...`; a step's own
   folder; where checks typically look (`input\...` before, `output\...`
   after); the placeholders `{projects}`, `{onedrive}`, `{conda_python}`,
   `%NAME%`; drive-letter paths, not UNC.
3. **Add a job** - Add Python job and Add job; steps for `.py`, `.ps1` and any
   command; step folder, expected output, script arguments; order, remove,
   rename (and what a rename does to Typical duration); notes; group, follow-up,
   wait between steps, variables.
4. **Checks** - before a run (new file, file is local, exists, URL reachable),
   input versus blocking, the month pattern ("done for the month"); after a run
   (modified).
5. **Schedules and periods** - the schedule forms and times, day or month
   period and how it follows a monthly schedule, reminders (remind from day,
   the daily reminder), holidays.
6. **Running and the board** - Run, the queue, the board ranges, history, the
   log view, typical duration, the steps preview of the next run.
7. **When something fails** - reading the log and the failed step, unmet
   checks, common causes (wrong folder, missing input, cloud-only file, no
   network), the "changed on disk - Reload" message, configuration errors.
8. **Setup** - full setup for a colleague: what is needed (Python 3.11+ in the
   conda `Analytics` environment, no admin rights), getting the installer,
   running it, `init` and the sign-in shortcut, first start and the Settings
   (`projects` and the rest), how schedules reach Task Scheduler, updating, the
   test install, going back to a previous version.

Screenshot list (about 10-14, final set left to the builder): the board with a
job open; the job editor (top: name, folder, schedule, period); steps with the
"..." details open; checks before a run; the More section; the schedule
dialog; the Settings dialog; a running job with its log; a failed run with
the error; the conversion/test-install header cues if useful.

## Non-goals

- Anything about secrets.
- Translations (the guide is English, like the page).
- Search, interactive tours, videos.
- Screenshots of native Windows dialogs (file and folder pickers, Task
  Scheduler); the guide describes them in words.
- Changing how the page works, beyond the Guide button and the context links.

## Anti-goals (failures even if it works)

- A screenshot shows real data, a real job of the owner beyond the demo's
  invented ones, a local absolute path or a user name (the repo is public).
  Screenshots show Windows-style example paths (e.g. `D:\Projects`), not the
  development machine's paths.
- The guide recommends a way to keep secrets, or a screenshot shows a
  secrets-like file as an example (the demo today has an "exists" check on
  `token.json` for one job; the screenshot demo must not show such a file).
- The installer stops being pure ASCII, or becomes too large to paste
  comfortably (budget: the whole installer at most 2.5 MB, enforced by a test).
- The guide prints to a blank or broken PDF (the `html-guide` pitfalls).
- An image is committed that no guide page references, or a referenced image
  is missing.
- The guide silently describes UI that no longer exists (mitigated by G6 and
  a test that every `id` or label the guide names in the page still exists,
  where cheap).

## Constraints

As for the app: stdlib only at runtime, Python 3.11+, every text file under
`control_center/` pure ASCII, the vendored design-system CSS and the
corporate design rules (white dominates, greys carry layout, red and bronze
are small accents; no webfonts, no emojis, no network loads), installer
regenerated with `scripts/build_installer.py` (drift test), pre-commit hook
`scripts/check_public_safe.sh`. Repository image rule: images are committed
only when a document references them and only from demo data.

The guide page follows the `html-guide` skill (`OS/Arbeit/.claude/skills/
html-guide/`: `SKILL.md` and `template.html`): structure, print CSS and the
listed pitfalls (no inline base64 images in the page, steps not atomic,
left-aligned column, cover as its own printed page, `print-color-adjust` only
on `html`, no sticky in print, no grid with break-inside in print). Where the
template's colours differ from the vendored design system, the design system
wins.

The development script may use development-only tools (e.g. Playwright); the
app itself may not.

## Approaches

**Screenshots** (chosen by the owner: 1)

1. Real screenshots from the demo, shipped in the installer as encoded text
   and written as image files. Real images; installer grows by roughly 1 MB.
2. Drawn figures from the page's own CSS. Small, but not real screenshots.
3. Guide outside the app (PDF / SharePoint) with a link. Not integrated.

**Where the guide lives** (chosen by the owner: C)

- A. A separate printable guide page at `/guide`.
- B. A panel inside the page. Prints badly, cramped, grows the page.
- **C. A plus context links from the page to the matching chapter.**

## Design

### Files

- `control_center/static/guide.html` - the guide, ASCII, references images as
  `guide/img/shot-NN-slug.png` and the design-system CSS the way the page does
  (served with the CSS injected, or linked - builder's call, no network).
- `control_center/static/guide/img/shot-NN-slug.png` - the screenshots, at
  most 1400 px wide (this wins over the skill's 1500 px capture size) and at
  most 80 KB each after palette reduction; 10 to 14 of them. **The installer
  budget is hard** (controller's call, 2026-12-02): the whole installer stays
  at or below 2.5 MB (raised from 1.6 MB by the owner on approval,
  2026-12-02), enforced by a test that fails the build. If the shots
  do not fit, the set shrinks or the crops get tighter; the budget does not
  move. (Fallback, only if the owner later wants more shots: a second
  installer for the guide alone.)
- `scripts/guide_shots.*` - the development script. **The screenshots are
  staged, not real runs** (controller's call, 2026-12-02): the script writes
  its own screenshot folder with a page-owned `jobs.toml` whose raw paths are
  Windows-style (`projects = 'D:\Projects'`, job folders under
  `{projects}\...`), and seeds run records and log files by hand with
  Windows-looking paths and plausible output, including one run in state
  "running" (a record whose pid is the script's own live process, so the page
  shows it as running) and one failed run with an error in its log. Nothing
  in it is ever executed. The jobs are invented and do not include any
  secrets-like file. The script serves that folder, drives the page to each
  state, saves and palette-reduces the PNGs, stops the server. Development
  machine only; its setup (e.g. Playwright) is documented in the README
  ("Working on the page").

### Serving

- `GET /guide` answers `guide.html`; `GET /guide/img/<name>.png` answers the
  image with `image/png`. Names are checked against a safe pattern (no path
  traversal). Same Host checks as the page.

### Installer

- `build_installer.py` bundles the PNGs as Base64 text (the installer stays
  pure ASCII) and the installer writes them back as binary files. The drift
  check covers them. A test asserts the installer is ASCII and below the size
  budget.

### Page

- Header: a **Guide** link/button next to "?" (opens `/guide` in a new tab).
- Context links: a small "?" (link with a title such as "Guide: Checks")
  next to the Checks, Period and Folder labels in the job editor, the period
  in the schedule dialog and the Settings dialog title; each opens
  `/guide#<chapter-anchor>` in a new tab.
- The keyboard help dialog mentions the guide.

### Tests

- Every image the guide references exists, and every image in
  `static/guide/img/` is referenced.
- Every anchor a context link uses exists in the guide.
- The guide is ASCII, loads nothing from the network, and contains no
  secrets-related wording (a simple deny-list: "secret", "password",
  "credential", "api key", "token").
- `/guide` and an image are served; a bad image name is refused.
- The installer stays ASCII and within the size budget; the drift check passes.

## Left to the builder

The exact screenshot set and crops; the guide's wording within the chapter
plan; the screenshot script's tool and structure; whether the guide links or
embeds the design-system CSS; anchor names.
