# Scheduling probe (throwaway spike)

Checks on the work machine — a virtual desktop, no admin rights — whether the
Control Center can rely on Windows Task Scheduler.

**Getting it onto the work machine** (no git, no downloads): copy the content of
`install_probe.py` into a new file of that name, then run `python install_probe.py`.
It writes `probe.ps1` and `probe.cmd` next to itself. The installer is generated —
after changing a probe file, run `python scripts/build_probe_installer.py`.

| Step | When | What |
|---|---|---|
| 1 | any time | `probe.cmd -BrightcoveDir "H:\...\brightcove_ori"` — registers a task 2 min ahead and locks the session itself; unlock after ~4 min |
| 2 | after unlocking | `probe.cmd -Mode report` |
| 3 | end of the day | `probe.cmd -Mode night` — a task every 30 min until 09:00; after its first run, close the desktop window as usual (**do not sign out**) |
| 4 | next morning | `probe.cmd -Mode report` → paste `report.txt` into the chat |
| 5 | when done | `probe.cmd -Mode cleanup` |

`-BrightcoveDir` is the folder holding `secrets.json`; it is only needed once
(step 1). Only an HTTP status code is recorded — no secret, URL or proxy address;
the machine name only as a short hash.

Questions answered:

1. May this user create scheduled tasks?
2. Does a task run while the session is locked?
3. Overnight with the window closed (session disconnected): until when do tasks
   run, does the task survive until morning, same machine, rebooted?
4. Inside a task (compared with started by hand): is Python found, is
   `secrets.json` visible via the drive letter and via the UNC path, is OneDrive
   running with the CPLAN input local, does the Brightcove API answer through the proxy?

State lives in `%LOCALAPPDATA%\ControlCenterProbe\`, with a copy of every run in
`probe-results\` next to the probe (survives a reset of the virtual desktop).
Cleanup removes both and the tasks.
