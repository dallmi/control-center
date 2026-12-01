"""Who puts this machine to sleep: Windows itself, or the virtual-desktop
platform from outside? Read-only; nothing is changed.

Copy this file anywhere on the work machine and run it with any Python 3:

    python sleep_check.py            (the last 7 days)
    python sleep_check.py --days 3

It reads the Windows System event log (sleep, wake, wake source, clock
jumps, starts), the session log (sign-in, disconnect, reconnect) and the
power settings, and prints one timeline small enough for a single photo,
ending with a verdict:

- Windows put the machine to sleep itself: a running job keeps it awake
  (the runner asks Windows to), so a long evening job finishes.
- Windows never slept, but the clock jumped: the machine was paused from
  outside, and nothing inside Windows can keep it awake.

The full text is also written to sleep_check.txt next to this file.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
JUMP_MINUTES = 10  # a clock jump at least this long counts as a pause
SCREEN_LINES = 30  # timeline lines shown; the file keeps all of them

PS_SCRIPT = r"""
# Continue: under 'Stop', PowerShell 5.1 aborts on the first stderr line of
# powercfg or quser. Cmdlets that must fail loudly say -ErrorAction Stop.
$ErrorActionPreference = 'Continue'
$since = (Get-Date).AddDays(-__DAYS__)
$out = [ordered]@{}
$errors = New-Object System.Collections.ArrayList
function LastLine($text) {
  $lines = @(("$text" -split "`r?`n") | Where-Object { $_.Trim() })
  if ($lines.Count) { $lines[-1].Trim() } else { '' }
}
function EventData($e) {
  $h = [ordered]@{}
  try {
    foreach ($d in ([xml]$e.ToXml()).Event.EventData.Data) {
      if ($d.Name) { $h[$d.Name] = [string]$d.'#text' }
    }
  } catch {}
  $h
}
function Read-Log($filter, $what) {
  try { @(Get-WinEvent -FilterHashtable $filter -ErrorAction Stop) }
  catch {
    if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') {
      [void]$errors.Add("${what}: $($_.Exception.Message)")
    }
    @()
  }
}
$keep = 'Microsoft-Windows-Kernel-Power', 'Microsoft-Windows-Kernel-General',
        'Microsoft-Windows-Power-Troubleshooter', 'EventLog'
$events = New-Object System.Collections.ArrayList
foreach ($e in (Read-Log @{ LogName = 'System'; StartTime = $since;
    Id = 1, 12, 13, 41, 42, 107, 506, 507, 6008 } 'system log')) {
  if ($keep -notcontains $e.ProviderName) { continue }
  [void]$events.Add([ordered]@{
    time = $e.TimeCreated.ToString('s'); id = $e.Id
    provider = $e.ProviderName; data = (EventData $e)
    message = (LastLine $e.Message) })
}
$out.events = $events
$sessions = New-Object System.Collections.ArrayList
foreach ($e in (Read-Log @{
    LogName = 'Microsoft-Windows-TerminalServices-LocalSessionManager/Operational'
    StartTime = $since; Id = 21, 23, 24, 25 } 'session log')) {
  [void]$sessions.Add([ordered]@{ time = $e.TimeCreated.ToString('s'); id = $e.Id })
}
$out.sessions = $sessions
$power = [ordered]@{}
foreach ($p in @(@('sleep', 'STANDBYIDLE'), @('unattended', 'UNATTENDSLEEP'),
                 @('hibernate', 'HIBERNATEIDLE'))) {
  try {
    $txt = (& powercfg /query SCHEME_CURRENT SUB_SLEEP $p[1] 2>&1) | Out-String
    $power[$p[0]] = @([regex]::Matches($txt, '0x[0-9a-fA-F]{8}') | ForEach-Object { $_.Value })
  } catch { [void]$errors.Add("powercfg $($p[1]): $($_.Exception.Message)") }
}
try { $power.states = @(& powercfg /a 2>&1 | ForEach-Object { "$_" }) }
catch { [void]$errors.Add("powercfg /a: $($_.Exception.Message)") }
$out.power = $power
$machine = [ordered]@{ now = (Get-Date).ToString('s') }
try {
  $cs = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop
  $machine.model = "$($cs.Manufacturer) $($cs.Model)"
  $machine.boot = (Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).LastBootUpTime.ToString('s')
} catch { [void]$errors.Add("machine: $($_.Exception.Message)") }
try { $machine.quser = @(& quser 2>&1 | ForEach-Object { "$_" }) }
catch { [void]$errors.Add("quser: $($_.Exception.Message)") }
$out.machine = $machine
$out.errors = $errors
$json = $out | ConvertTo-Json -Depth 6 -Compress
[regex]::Replace($json, '[^\x00-\x7F]', { param($m) '\u{0:x4}' -f [int][char]$m.Value })
"""


# ------------------------------------------------------------ pure helpers

def _parse(text: str) -> datetime | None:
    """Local 's' times and the event log's UTC times (with fractions, Z)."""
    try:
        return datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def _stamp(text: str) -> str:
    t = _parse(text)
    return t.strftime("%a %d.%m. %H:%M") if t else str(text)[:16]


def clock_jump_minutes(event: dict) -> float | None:
    """Minutes the clock moved for a Kernel-General 1 (time changed) event."""
    data = event.get("data") or {}
    new, old = _parse(data.get("NewTime", "")), _parse(data.get("OldTime", ""))
    if new is None or old is None:
        return None
    return (new - old).total_seconds() / 60


def _label(event: dict) -> tuple[str, str] | None:
    """(kind, text) for one System log event; None to leave it out."""
    pid, eid = event.get("provider", ""), event.get("id")
    msg = event.get("message", "")
    if pid.endswith("Kernel-Power"):
        return {42: ("SLEEP", f"Windows goes to sleep. {msg}"),
                107: ("WAKE", "resumed from sleep"),
                506: ("SLEEP", "modern standby on"),
                507: ("WAKE", "modern standby off"),
                41: ("CRASH", "restart without a clean shutdown"),
                }.get(eid)
    if pid.endswith("Power-Troubleshooter") and eid == 1:
        return "WAKE", msg or "returned from sleep"
    if pid.endswith("Kernel-General"):
        if eid == 1:
            jump = clock_jump_minutes(event)
            if jump is None or abs(jump) < JUMP_MINUTES:
                return None
            return ("JUMP", f"clock jumped {jump:+.0f} min "
                            "(machine was paused)")
        return {12: ("START", "Windows started"),
                13: ("STOP", "Windows shut down")}.get(eid)
    if pid == "EventLog" and eid == 6008:
        return "CRASH", "unexpected shutdown"
    return None


SESSION_LABELS = {21: ("LOGON", "sign-in"), 23: ("LOGOFF", "sign-out"),
                  24: ("DISC", "session disconnected"),
                  25: ("RECON", "session reconnected")}


def timeline(data: dict) -> list[str]:
    rows = []
    for e in data.get("events") or []:
        lab = _label(e)
        if lab:
            rows.append((e.get("time", ""), *lab))
    for s in data.get("sessions") or []:
        lab = SESSION_LABELS.get(s.get("id"))
        if lab:
            rows.append((s.get("time", ""), *lab))
    rows.sort(key=lambda r: r[0])
    return [f"{_stamp(t)}  {kind:<6} {text}"[:100] for t, kind, text in rows]


def _minutes(hex_value: str) -> str:
    try:
        secs = int(hex_value, 16)
    except (TypeError, ValueError):
        return "?"
    if secs == 0:
        return "never"
    if secs >= 0xFFFFFFFF:
        return "?"
    return f"{secs // 60} min" if secs >= 60 else f"{secs} s"


def power_lines(data: dict) -> list[str]:
    """Sleep timeouts as 'AC / battery' (the last two values powercfg
    prints are the current AC and DC settings), then the sleep states."""
    power = data.get("power") or {}
    parts = []
    for key, name in (("sleep", "sleep after"), ("unattended", "unattended"),
                      ("hibernate", "hibernate after")):
        vals = power.get(key) or []
        if len(vals) >= 2:
            parts.append(f"{name} {_minutes(vals[-2])} / {_minutes(vals[-1])}")
        else:
            parts.append(f"{name} n/a")
    lines = ["Power (AC / battery): " + ", ".join(parts)]
    states = []
    for line in power.get("states") or []:
        if not line.strip():
            if states:
                break  # the first block lists the available states
            continue
        states.append(line.strip())
    if states:
        lines.append("Sleep states: " + " | ".join(states[:5])[:150])
    return lines


def verdict(data: dict, days: int) -> list[str]:
    events = data.get("events") or []
    sleeps = sum(1 for e in events
                 if e.get("provider", "").endswith("Kernel-Power")
                 and e.get("id") in (42, 506))
    jumps = sum(1 for e in events
                if e.get("provider", "").endswith("Kernel-General")
                and e.get("id") == 1
                and abs(clock_jump_minutes(e) or 0) >= JUMP_MINUTES)
    if sleeps:
        return [f"VERDICT: Windows itself put the machine to sleep "
                f"({sleeps} times in {days} days).",
                "A running job keeps it awake: start long evening jobs "
                "before it falls asleep."]
    if jumps:
        return [f"VERDICT: Windows never slept, but the clock jumped "
                f"{jumps} times: the machine was paused from outside.",
                "Nothing inside Windows keeps it awake; run long jobs "
                "while connected, or in the morning."]
    return [f"VERDICT: no sleep and no pause in the last {days} days.",
            "Run again the morning after a night with Disconnect."]


def render(data: dict, days: int, limit: int | None = SCREEN_LINES) -> str:
    m = data.get("machine") or {}
    out = [f"Sleep check, last {days} days - now {_stamp(m.get('now', ''))}",
           f"Machine: {m.get('model', '?')}, started "
           f"{_stamp(m.get('boot', '?'))}"]
    for line in (m.get("quser") or [])[1:3]:
        out.append("Session: " + " ".join(line.split())[:90])
    out += power_lines(data)
    out.append("")
    rows = timeline(data)
    if limit is not None and len(rows) > limit:
        out.append(f"... {len(rows) - limit} older lines in sleep_check.txt")
        rows = rows[-limit:]
    out += rows or ["(no sleep, wake, pause or session events found)"]
    out.append("")
    out += [f"Could not read: {e}"[:120] for e in data.get("errors") or []]
    out += verdict(data, days)
    return "\n".join(out)


# ------------------------------------------------------------ Windows side

def collect(days: int) -> dict:
    script = PS_SCRIPT.replace("__DAYS__", str(int(days)))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
         "Bypass", "-EncodedCommand", encoded],
        capture_output=True, text=True, encoding="ascii", errors="replace",
        timeout=180)
    text = (r.stdout or "").strip()
    start = text.find("{")
    if r.returncode != 0 or start < 0:
        raise RuntimeError(f"PowerShell failed (exit {r.returncode}): "
                           f"{(r.stderr or text).strip()[:600]}")
    return json.loads(text[start:])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=7,
                    help="how many days back to read (default 7)")
    args = ap.parse_args(argv)
    try:
        data = collect(args.days)
    except Exception as e:  # noqa: BLE001 - one readable line for a photo
        print(f"Sleep check failed: {type(e).__name__}: {e}")
        return 1
    print(render(data, args.days))
    try:
        (HERE / "sleep_check.txt").write_text(
            render(data, args.days, limit=None) + "\n", encoding="utf-8")
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
