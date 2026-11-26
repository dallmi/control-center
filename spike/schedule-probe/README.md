# Scheduling probe (throwaway spike)

Checks on the work machine, without admin rights, whether the Control Center can
rely on Windows Task Scheduler.

**Getting it onto the work machine** (no git, no downloads): copy the content of
`install_probe.py` into a new file of that name, then run `python install_probe.py`.
It writes `probe.ps1` and `probe.cmd` next to itself. The installer is generated —
after changing a probe file, run `python scripts/build_probe_installer.py`.

| Step | When | What |
|---|---|---|
| 1 | any time | `probe.cmd -BrightcoveDir "C:\...\Brightcove"` → press **Win+L** right away, unlock after ~4 min |
| 2 | after unlocking | `probe.cmd -Mode report` |
| 3 | end of the day | `probe.cmd -Mode wake` → **Sleep** the PC (not shut down, not sign out) |
| 4 | next morning | `probe.cmd -Mode report` → paste `report.txt` into the chat |
| 5 | when done | `probe.cmd -Mode cleanup` |

`-BrightcoveDir` points at the folder holding `secrets.json`; it is only needed
once (step 1) and enables the proxy test with the pipeline's real proxy settings.
Only an HTTP status code is recorded — no secret, URL or proxy address.

Questions answered:

1. May this user create scheduled tasks?
2. Does a task run while the screen is locked?
3. May a task wake the PC from sleep?
4. Inside a task (compared with double-clicked): is Python found, is OneDrive
   running with the CPLAN input local, does the Brightcove API answer through
   the proxy?

State lives in `%LOCALAPPDATA%\ControlCenterProbe\`; cleanup removes it and the tasks.
