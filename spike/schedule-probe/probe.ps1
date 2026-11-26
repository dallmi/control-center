<#
Control Center - scheduling probe (throwaway spike).

Answers, on the work machine (a virtual desktop) and without admin rights:
  1. May this user create scheduled tasks at all?
  2. Does a task run while the session is locked?
  3. Overnight, with the desktop window closed (session disconnected):
     until when do tasks keep running, does the task survive until the next
     morning, is it the same machine, was it rebooted?
  4. From inside a task: is Python found, is the Brightcove folder (network
     drive) visible, is OneDrive reachable, does the API answer through the proxy?

Usage (or double-click probe.cmd, which runs "start"):
  probe.cmd -BrightcoveDir "H:\...\brightcove_ori"
                          baseline check, a task 2 min from now, then the session
                          locks itself. Unlock after ~4 min.
  probe.cmd -Mode report  print the verdict, write report.txt
  probe.cmd -Mode night   end of the day: a task every 30 min until 09:00 tomorrow.
                          Then close the desktop window as usual - do NOT sign out.
  probe.cmd -Mode report  next morning
  probe.cmd -Mode cleanup remove all probe tasks and the probe folders

Optional:
  -BrightcoveDir "..."    folder holding secrets.json; enables the proxy test with
                          the pipeline's real proxy settings
  -Python "...\python.exe"  interpreter to test (default: CPLAN_PYTHON, then py, then python)
  -DelayMinutes 2         start mode: minutes until the task fires
  -NoLock                 start mode: do not lock the session automatically
  -Until 09:00            night mode: last run tomorrow

Nothing secret is printed or stored: the proxy test records only an HTTP status
code, and the machine name only as a short hash.
#>
param(
    [ValidateSet('start', 'night', 'report', 'cleanup', 'worker')]
    [string]$Mode = 'start',
    [int]$DelayMinutes = 2,
    [switch]$NoLock,
    [string]$Until = '09:00',
    [string]$BrightcoveDir = '',
    [string]$Python = '',
    [string]$Label = ''
)

# Continue, not Stop: under Stop, Windows PowerShell 5.1 turns any stderr line of a
# native command (schtasks, qwinsta) into a terminating error. Cmdlets that must
# throw get -ErrorAction Stop explicitly.
$ErrorActionPreference = 'Continue'
$ProbeHome = Join-Path $env:LOCALAPPDATA 'ControlCenterProbe'
$Worker = Join-Path $ProbeHome 'probe.ps1'
$ConfigFile = Join-Path $ProbeHome 'config.json'
$RegisterFile = Join-Path $ProbeHome 'register.json'
$TaskPrefix = 'CC-Probe-'
$ApiUrl = 'https://cms.api.brightcove.com/v1/accounts'

function Write-Json($obj, $path) {
    $obj | ConvertTo-Json -Depth 6 | Set-Content -Path $path -Encoding UTF8
}

function Read-Json($path) {
    if ($path -and (Test-Path $path)) { return (Get-Content -Raw -Path $path | ConvertFrom-Json) }
    return $null
}

function Get-MachineHash {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($env:COMPUTERNAME))
    return (($bytes[0..3] | ForEach-Object { $_.ToString('x2') }) -join '')
}

function Get-BootTime {
    try { return (Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).LastBootUpTime.ToString('s') } catch { return $null }
}

function To-Unc([string]$path) {
    # A scheduled task may not see mapped drive letters (H:), so keep the UNC form too.
    if ($path -match '^([A-Za-z]):') {
        try {
            $d = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($Matches[1]):'" -ErrorAction Stop
            if ($d.ProviderName) { return $d.ProviderName + $path.Substring(2) }
        } catch { }
    }
    return $path
}

function Ensure-Home {
    if (-not (Test-Path $ProbeHome)) { New-Item -ItemType Directory -Path $ProbeHome | Out-Null }
    # The task runs a copy, so it does not depend on where this file was saved.
    if ($PSCommandPath -ne $Worker) { Copy-Item -Path $PSCommandPath -Destination $Worker -Force }
    $cfg = Read-Json $ConfigFile
    if (-not $cfg -or -not $cfg.MirrorDir) {
        $here = Split-Path -Parent $PSCommandPath
        $cfg = [pscustomobject]@{
            BrightcoveDir = ''; Python = ''
            # Second copy of every result, next to where the probe was started (usually
            # the network home drive), so it survives a reset of the virtual desktop.
            MirrorDir = (To-Unc (Join-Path $here 'probe-results'))
            MachineHash = (Get-MachineHash)
            BootTime = (Get-BootTime)
            Started = (Get-Date).ToString('s')
        }
    }
    if ($BrightcoveDir) { $cfg.BrightcoveDir = $BrightcoveDir }
    if ($Python) { $cfg.Python = $Python }
    Write-Json $cfg $ConfigFile
    if (-not (Test-Path $cfg.MirrorDir)) { New-Item -ItemType Directory -Path $cfg.MirrorDir -Force | Out-Null }
    return $cfg
}

function Add-Registration($entry) {
    $list = @()
    $old = Read-Json $RegisterFile
    if ($old) { $list = @($old) }
    $list += $entry
    Write-Json $list $RegisterFile
}

# ---------------------------------------------------------------- registering

function Register-Probe([string]$name, [datetime]$at, [int]$repeatMinutes, [datetime]$lastRun) {
    $ps = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arg = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Worker`" -Mode worker -Label $name"
    $entry = [ordered]@{
        name = $name; scheduled_for = $at.ToString('s'); repeat_minutes = $repeatMinutes
        until = $(if ($repeatMinutes) { $lastRun.ToString('s') } else { $null })
        method = $null; ok = $false; errors = @()
    }
    try {
        $action = New-ScheduledTaskAction -Execute $ps -Argument $arg -ErrorAction Stop
        if ($repeatMinutes) {
            $trigger = New-ScheduledTaskTrigger -Once -At $at -RepetitionInterval (New-TimeSpan -Minutes $repeatMinutes) `
                -RepetitionDuration ($lastRun - $at) -ErrorAction Stop
        } else {
            $trigger = New-ScheduledTaskTrigger -Once -At $at -ErrorAction Stop
        }
        $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
        $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
            -LogonType Interactive -RunLevel Limited -ErrorAction Stop
        Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger `
            -Settings $settings -Principal $principal -Force -ErrorAction Stop | Out-Null
        $entry.method = 'Register-ScheduledTask'
        $entry.ok = $true
    } catch {
        $entry.errors += "Register-ScheduledTask: $($_.Exception.Message)"
        # Fallback: plain schtasks. The action is a one-line .cmd, because Windows
        # PowerShell 5.1 mangles quotes nested inside a native-command argument.
        $runner = Join-Path $ProbeHome "run-$name.cmd"
        "@powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"%~dp0probe.ps1`" -Mode worker -Label $name" |
            Set-Content -Path $runner -Encoding ASCII
        $st = $at.ToString('HH:mm')
        if ($repeatMinutes) {
            # Repeats until cleanup; the report reads the timeline, not the end time.
            $out = & schtasks.exe /Create /TN $name /TR $runner /SC MINUTE /MO $repeatMinutes /ST $st /IT /F 2>&1
        } else {
            $out = & schtasks.exe /Create /TN $name /TR $runner /SC ONCE /ST $st /IT /F 2>&1
        }
        if ($LASTEXITCODE -eq 0) {
            $entry.method = 'schtasks'
            $entry.ok = $true
        } else {
            $entry.errors += "schtasks: $($out -join ' ')"
        }
    }
    Add-Registration ([pscustomobject]$entry)
    return [pscustomobject]$entry
}

function Test-TaskExists([string]$name) {
    & schtasks.exe /Query /TN $name 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
}

# ---------------------------------------------------------------- the checks

function Resolve-Python($cfg) {
    $candidates = @()
    if ($cfg -and $cfg.Python) { $candidates += $cfg.Python }
    if ($env:CPLAN_PYTHON) { $candidates += $env:CPLAN_PYTHON }
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    foreach ($n in @('py', 'python')) {
        $cmd = Get-Command $n -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    return $null
}

function Test-Python($py) {
    if (-not $py) { return [ordered]@{ found = $false } }
    try {
        $v = & $py --version 2>&1
        return [ordered]@{ found = $true; version = ($v -join ' ').Trim() }
    } catch {
        return [ordered]@{ found = $true; error = $_.Exception.Message }
    }
}

function Get-SessionState {
    # Active = someone is connected, Disc = window closed but session alive.
    try {
        $sid = (Get-Process -Id $PID).SessionId
        foreach ($line in (& qwinsta.exe 2>&1)) {
            $cols = @(($line.ToString().TrimStart('>', ' ') -split '\s+') | Where-Object { $_ })
            for ($i = 0; $i -lt $cols.Count - 1; $i++) {
                if ($cols[$i] -eq "$sid") { return $cols[$i + 1] }
            }
        }
    } catch { }
    return 'unknown'
}

function Test-BrightcoveDir($cfg) {
    if (-not $cfg -or -not $cfg.BrightcoveDir) { return [ordered]@{ given = $false } }
    $unc = To-Unc $cfg.BrightcoveDir
    return [ordered]@{
        given = $true
        drive_path_visible = (Test-Path (Join-Path $cfg.BrightcoveDir 'secrets.json'))
        unc_path_visible = $(if ($unc -ne $cfg.BrightcoveDir) { Test-Path (Join-Path $unc 'secrets.json') } else { $null })
    }
}

function Test-OneDrive {
    $r = [ordered]@{
        env_set = [bool]($env:OneDriveCommercial -or $env:OneDrive)
        client_running = [bool](Get-Process -Name OneDrive -ErrorAction SilentlyContinue)
        cplan_input_found = $false; csv_local = 0; csv_cloud_only = 0
    }
    $roots = @($env:OneDriveCommercial, $env:OneDrive) | Where-Object { $_ }
    foreach ($root in $roots) {
        $dir = Join-Path $root 'Projekte\CPLAN\Input'
        if (Test-Path $dir) {
            $r.cplan_input_found = $true
            foreach ($f in Get-ChildItem -Path $dir -Filter *.csv -File -ErrorAction SilentlyContinue) {
                # 0x400000 RECALL_ON_DATA_ACCESS / 0x1000 OFFLINE = cloud-only placeholder
                $a = [int]$f.Attributes
                if (($a -band 0x400000) -or ($a -band 0x1000)) { $r.csv_cloud_only++ } else { $r.csv_local++ }
            }
            break
        }
    }
    return $r
}

function Test-SystemProxy {
    # Any HTTP answer (401 without a token) proves the API was reached.
    try {
        $proxy = [System.Net.WebRequest]::GetSystemWebProxy()
        $proxy.Credentials = [System.Net.CredentialCache]::DefaultNetworkCredentials
        [System.Net.WebRequest]::DefaultWebProxy = $proxy
        $resp = Invoke-WebRequest -Uri $ApiUrl -UseBasicParsing -UseDefaultCredentials -TimeoutSec 20 -ErrorAction Stop
        return [ordered]@{ reached = $true; status = [int]$resp.StatusCode }
    } catch [System.Net.WebException] {
        $resp = $_.Exception.Response
        if ($resp) { return [ordered]@{ reached = $true; status = [int]$resp.StatusCode } }
        return [ordered]@{ reached = $false; error = $_.Exception.Status.ToString() }
    } catch {
        # PowerShell 7 raises HttpResponseException instead of WebException.
        $resp = $_.Exception.Response
        if ($resp -and $resp.StatusCode) { return [ordered]@{ reached = $true; status = [int]$resp.StatusCode } }
        return [ordered]@{ reached = $false; error = $_.Exception.GetType().Name }
    }
}

function Test-PipelineProxy($py, $cfg) {
    if (-not $cfg -or -not $cfg.BrightcoveDir) { return [ordered]@{ skipped = 'no -BrightcoveDir given' } }
    if (-not $py) { return [ordered]@{ skipped = 'no python' } }
    $secrets = Join-Path $cfg.BrightcoveDir 'secrets.json'
    if (-not (Test-Path $secrets)) { $secrets = Join-Path (To-Unc $cfg.BrightcoveDir) 'secrets.json' }
    if (-not (Test-Path $secrets)) { return [ordered]@{ skipped = 'secrets.json not visible' } }
    $script = Join-Path $ProbeHome 'proxy_check.py'
    @'
import json, sys
try:
    import requests
except ImportError:
    print("NO_REQUESTS"); sys.exit(0)
with open(sys.argv[1], encoding="utf-8") as f:
    proxies = json.load(f).get("proxies") or None
try:
    r = requests.get(sys.argv[2], proxies=proxies, timeout=20)
    print("STATUS %d" % r.status_code)
except Exception as e:
    print("ERROR %s" % type(e).__name__)
'@ | Set-Content -Path $script -Encoding ASCII
    $out = (& $py -I $script $secrets $ApiUrl 2>&1) -join ' '
    if ($out -match 'STATUS (\d+)') { return [ordered]@{ reached = $true; status = [int]$Matches[1] } }
    return [ordered]@{ reached = $false; detail = $out.Trim() }
}

function Run-Checks([string]$runLabel) {
    $cfg = Read-Json $ConfigFile
    $py = Resolve-Python $cfg
    $result = [ordered]@{
        label = $runLabel
        ran_at = (Get-Date).ToString('s')
        screen_locked = [bool](Get-Process -Name LogonUI -ErrorAction SilentlyContinue)
        session_state = Get-SessionState
        same_machine = $(if ($cfg) { (Get-MachineHash) -eq $cfg.MachineHash } else { $null })
        rebooted = $(if ($cfg -and $cfg.BootTime) { (Get-BootTime) -ne $cfg.BootTime } else { $null })
        python = Test-Python $py
        brightcove_dir = Test-BrightcoveDir $cfg
        onedrive = Test-OneDrive
        system_proxy = Test-SystemProxy
        pipeline_proxy = Test-PipelineProxy $py $cfg
    }
    Write-Json $result (Join-Path $ProbeHome "result-$runLabel.json")
    # One line per run, in both places, so the overnight timeline survives a reset.
    # ASCII, because Windows PowerShell 5.1 starts a UTF8 file with a byte-order mark.
    $line = ($result | ConvertTo-Json -Depth 6 -Compress)
    Add-Content -Path (Join-Path $ProbeHome 'runs.jsonl') -Value $line -Encoding ASCII
    if ($cfg -and $cfg.MirrorDir) {
        try { Add-Content -Path (Join-Path $cfg.MirrorDir 'runs.jsonl') -Value $line -Encoding ASCII -ErrorAction Stop } catch { }
    }
    return $result
}

# ---------------------------------------------------------------- report

function Verdict([string]$q, [string]$state, [string]$note) {
    $line = '{0,-6} {1}' -f $state, $q
    if ($note) { $line += "`r`n       $note" }
    return $line
}

function Read-Runs {
    # Prefer the mirror on the network drive: it survives a desktop reset.
    $files = @()
    $cfg = Read-Json $ConfigFile
    if ($cfg -and $cfg.MirrorDir) { $files += (Join-Path $cfg.MirrorDir 'runs.jsonl') }
    $here = Split-Path -Parent $PSCommandPath
    $files += (Join-Path $here 'probe-results\runs.jsonl')
    $files += (Join-Path $ProbeHome 'runs.jsonl')
    foreach ($f in $files) {
        if (Test-Path $f) {
            return @(Get-Content -Path $f | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json })
        }
    }
    return @()
}

function Format-Env($r) {
    $py = if ($r.python.found) { $r.python.version } else { 'NOT FOUND' }
    $bd = if (-not $r.brightcove_dir.given) { 'not given' } else {
        "secrets.json via drive letter={0}, via UNC={1}" -f $r.brightcove_dir.drive_path_visible, $r.brightcove_dir.unc_path_visible }
    $od = "client={0} cplan_input={1} csv local/cloud-only={2}/{3}" -f $r.onedrive.client_running, $r.onedrive.cplan_input_found, $r.onedrive.csv_local, $r.onedrive.csv_cloud_only
    $sp = if ($r.system_proxy.reached) { "reached (HTTP $($r.system_proxy.status))" } else { "NOT reached ($($r.system_proxy.error))" }
    $pp = if ($r.pipeline_proxy.skipped) { "skipped ($($r.pipeline_proxy.skipped))" } elseif ($r.pipeline_proxy.reached) { "reached (HTTP $($r.pipeline_proxy.status))" } else { "NOT reached ($($r.pipeline_proxy.detail))" }
    return @(
        "   [$($r.label)] at $($r.ran_at)  session=$($r.session_state) locked=$($r.screen_locked)",
        "       python:          $py",
        "       brightcove dir:  $bd",
        "       onedrive:        $od",
        "       api, sys proxy:  $sp",
        "       api, pipeline:   $pp"
    )
}

function Make-Report {
    $lines = @()
    $lines += "Control Center scheduling probe - $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    $lines += "PowerShell $($PSVersionTable.PSVersion)  |  Windows $([Environment]::OSVersion.Version)"
    $lines += ''
    $regs = @(Read-Json $RegisterFile) | Where-Object { $_ }
    $runs = Read-Runs
    $cfg = Read-Json $ConfigFile
    if (-not $cfg) {
        $lines += 'NOTE   The probe folder in %LOCALAPPDATA% is gone - the desktop was reset or'
        $lines += '       this is a different machine. Results below come from the network copy.'
        $lines += ''
    }

    # 1. may create tasks
    $okReg = @($regs | Where-Object { $_.ok })
    if ($okReg.Count -gt 0) {
        $lines += Verdict '1. Create scheduled tasks without admin' 'PASS' ("via " + (($okReg | ForEach-Object { $_.method } | Sort-Object -Unique) -join ', '))
    } elseif ($regs.Count -gt 0) {
        $lines += Verdict '1. Create scheduled tasks without admin' 'FAIL' (($regs | ForEach-Object { $_.errors }) -join ' | ')
    } else {
        $lines += Verdict '1. Create scheduled tasks without admin' 'OPEN' 'no registration on record (run probe.cmd first)'
    }

    # 2. runs while locked
    $lockedRuns = @($runs | Where-Object { $_.label -like "${TaskPrefix}locked-*" })
    if ($lockedRuns.Count -eq 0) {
        $reg = @($regs | Where-Object { $_.name -like "${TaskPrefix}locked-*" -and $_.ok })
        if ($reg.Count) { $lines += Verdict '2. Task runs while session is locked' 'FAIL' 'task was registered but never ran' }
        else { $lines += Verdict '2. Task runs while session is locked' 'OPEN' 'no start-mode task registered' }
    } else {
        $r = $lockedRuns[-1]
        if ($r.screen_locked) { $lines += Verdict '2. Task runs while session is locked' 'PASS' "ran $($r.ran_at), session locked" }
        else { $lines += Verdict '2. Task runs while session is locked' 'OPEN' "ran $($r.ran_at), but the session was not locked - repeat with -DelayMinutes 3" }
    }

    # 3. overnight
    $nightRuns = @($runs | Where-Object { $_.label -like "${TaskPrefix}night-*" })
    $nightReg = @($regs | Where-Object { $_.name -like "${TaskPrefix}night-*" }) | Select-Object -Last 1
    if (-not $nightReg -and $nightRuns.Count -eq 0) {
        $lines += Verdict '3. Overnight with the window closed' 'OPEN' 'run "probe.cmd -Mode night" at the end of the day'
    } elseif ($nightRuns.Count -eq 0) {
        $lines += Verdict '3. Overnight with the window closed' 'FAIL' 'night task registered, but not a single run was recorded'
    } else {
        $first = $nightRuns[0]; $last = $nightRuns[-1]
        $disc = @($nightRuns | Where-Object { $_.session_state -match '^Disc' }).Count
        $note = "{0} runs, first {1}, last {2}; {3} of them with the window closed (Disc)" -f $nightRuns.Count, $first.ran_at, $last.ran_at, $disc
        $state = if ($disc -gt 0) { 'PASS' } else { 'OPEN' }
        $lines += Verdict '3. Overnight with the window closed' $state $note
        # Gaps clearly longer than the 30-minute interval show when tasks stopped running.
        $prev = $null
        foreach ($r in $nightRuns) {
            if ($prev) {
                $gap = ([datetime]$r.ran_at - [datetime]$prev.ran_at).TotalMinutes
                if ($gap -gt 45) { $lines += ("       gap: {0} -> {1} ({2:N0} min without a run)" -f $prev.ran_at, $r.ran_at, $gap) }
            }
            $prev = $r
        }
        $lines += "       timeline (time  session  locked):"
        foreach ($r in $nightRuns) { $lines += ("         {0}  {1,-8} {2}" -f $r.ran_at, $r.session_state, $r.screen_locked) }
    }
    if ($nightReg) {
        $lines += ("       task still registered now: {0}" -f (Test-TaskExists $nightReg.name))
    }
    if ($cfg) {
        $lines += ("       same machine as at start: {0}   rebooted since start: {1}" -f ((Get-MachineHash) -eq $cfg.MachineHash), ((Get-BootTime) -ne $cfg.BootTime))
    }

    # 4. environment
    $lines += ''
    $lines += '4. Environment (interactive = started by hand, others = run by the scheduler)'
    $shown = @()
    $pick = @($runs | Where-Object { $_.label -eq 'interactive' } | Select-Object -Last 1)
    $pick += @($lockedRuns | Select-Object -Last 1)
    $pick += @($nightRuns | Select-Object -First 1)
    $pick += @($nightRuns | Where-Object { $_.session_state -match '^Disc' } | Select-Object -Last 1)
    foreach ($r in $pick) {
        if ($r -and ($shown -notcontains $r.ran_at)) { $lines += Format-Env $r; $shown += $r.ran_at }
    }
    if ($shown.Count -eq 0) { $lines += '   no results yet' }

    $text = $lines -join "`r`n"
    $out = Join-Path (Split-Path -Parent $PSCommandPath) 'report.txt'
    Set-Content -Path $out -Value $text -Encoding UTF8
    Write-Host $text
    Write-Host ''
    Write-Host "Saved to $out - paste its content back into the chat." -ForegroundColor Cyan
}

# ---------------------------------------------------------------- main

switch ($Mode) {
    'worker' {
        Run-Checks $Label | Out-Null
    }
    'start' {
        Ensure-Home | Out-Null
        Write-Host 'Baseline check (interactive)...' -ForegroundColor Cyan
        Run-Checks 'interactive' | Out-Null
        $at = (Get-Date).AddMinutes($DelayMinutes)
        $at = $at.AddSeconds(-$at.Second)
        $name = $TaskPrefix + 'locked-' + $at.ToString('HHmm')
        $e = Register-Probe $name $at 0 $at
        if (-not $e.ok) {
            Write-Host 'Could not create a scheduled task:' -ForegroundColor Red
            $e.errors | ForEach-Object { Write-Host "  $_" }
            Make-Report
            break
        }
        Write-Host ''
        Write-Host ("Task '{0}' fires at {1:HH:mm} (via {2})." -f $name, $at, $e.method) -ForegroundColor Green
        Write-Host ("Unlock after {0} minutes, then run:  probe.cmd -Mode report" -f ($DelayMinutes + 2)) -ForegroundColor Yellow
        if (-not $NoLock) {
            Write-Host 'Locking the session in 10 seconds...'
            Start-Sleep -Seconds 10
            & rundll32.exe user32.dll,LockWorkStation
        }
    }
    'night' {
        Ensure-Home | Out-Null
        $t = [datetime]::ParseExact($Until, 'HH:mm', $null)
        $lastRun = (Get-Date).Date.AddDays(1).Add($t.TimeOfDay)
        $at = (Get-Date).AddMinutes(5)
        $at = $at.AddSeconds(-$at.Second)
        $name = $TaskPrefix + 'night-' + $at.ToString('MMdd')
        $e = Register-Probe $name $at 30 $lastRun
        if (-not $e.ok) {
            Write-Host 'Could not create the night task:' -ForegroundColor Red
            $e.errors | ForEach-Object { Write-Host "  $_" }
            break
        }
        Write-Host ("Night task '{0}': every 30 min from {1:HH:mm} until {2:ddd HH:mm} (via {3})." -f $name, $at, $lastRun, $e.method) -ForegroundColor Green
        Write-Host 'NOW: wait for the first run at the time above, then close the desktop window' -ForegroundColor Yellow
        Write-Host '     as you usually do at the end of the day. Do NOT sign out.' -ForegroundColor Yellow
        Write-Host 'Tomorrow, from the same folder:  probe.cmd -Mode report'
    }
    'report' {
        Make-Report
    }
    'cleanup' {
        $regs = @(Read-Json $RegisterFile) | Where-Object { $_ }
        foreach ($r in $regs) { & schtasks.exe /Delete /TN $r.name /F 2>&1 | Out-Null }
        # Tasks left on a machine whose probe folder is gone: delete by prefix.
        foreach ($line in (& schtasks.exe /Query /FO CSV /NH 2>&1)) {
            if ($line -match ('^"\\?(' + [regex]::Escape($TaskPrefix) + '[^"]*)"')) {
                & schtasks.exe /Delete /TN $Matches[1] /F 2>&1 | Out-Null
            }
        }
        $cfg = Read-Json $ConfigFile
        if ($cfg -and $cfg.MirrorDir -and (Test-Path $cfg.MirrorDir)) { Remove-Item -Path $cfg.MirrorDir -Recurse -Force }
        $here = Join-Path (Split-Path -Parent $PSCommandPath) 'probe-results'
        if (Test-Path $here) { Remove-Item -Path $here -Recurse -Force }
        if (Test-Path $ProbeHome) { Remove-Item -Path $ProbeHome -Recurse -Force }
        Write-Host 'Removed the probe tasks and folders.'
    }
}
