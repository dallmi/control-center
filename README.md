# Control Center

A local control center for recurring data jobs on a Windows work machine without
admin rights: shows when each job last ran and whether it succeeded, checks a
job's preconditions before it runs, reminds of due runs, and schedules runs
through Windows Task Scheduler so they happen while the user is away.

Status: design phase. The first artefact is a throwaway probe that checks what
Task Scheduler allows on the target machine — see
[`spike/schedule-probe/`](spike/schedule-probe/README.md).

## Tests

```bash
python -m pytest -q tests
```

## Repository safety

This repository must stay safe to publish. Activate the checks once per clone:

```bash
git config core.hooksPath .githooks
scripts/check_public_safe.sh --tree && scripts/check_public_safe.sh --history
```

Environment-specific values go into the untracked `.local/denylist.txt`.
