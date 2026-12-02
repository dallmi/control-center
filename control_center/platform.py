"""Operating-system services the Control Center needs, behind one interface."""
from __future__ import annotations

import base64
import csv
import json
import os
import re
import signal
import socket
import subprocess
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class TaskTrigger:
    kind: str  # "daily", "weekdays" (Mon-Fri), "weekly" or "logon"
    time: str
    days: tuple[str, ...] = ()  # full day names, for "weekly"


@dataclass(frozen=True)
class TaskSpec:
    name: str
    execute: str
    arguments: str
    workdir: str
    triggers: tuple[TaskTrigger, ...]


class Platform(Protocol):
    def notify(self, title: str, body: str) -> None: ...

    def list_tasks(self, prefix: str) -> list[str]: ...

    def register_task(self, spec: TaskSpec) -> None: ...

    def delete_task(self, name: str) -> None: ...

    def kill_tree(self, pid: int) -> None: ...

    def pid_alive(self, pid: int) -> bool: ...

    def is_cloud_only(self, path: Path) -> bool: ...

    def create_startup_shortcut(self, name: str, target: str, arguments: str,
                                workdir: str) -> None: ...

    def computer_name(self) -> str: ...

    def spawn_detached(self, argv: list[str], cwd: Path) -> int: ...

    def keep_awake(self, on: bool) -> None: ...

    def http_status(self, url: str, timeout: float) -> int | None: ...

    def pick_file(self, initial_dir: str, kind: str = "py") -> str | None: ...

    def pick_files(self, initial_dir: str, kind: str = "py") -> list[str]: ...

    def pick_folder(self, initial_dir: str) -> str | None: ...


# ------------------------------------------------------------ script builders
# Pure functions, so they can be tested on any OS. Output is ASCII only.

TOAST_APP_ID = (r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}"
                r"\WindowsPowerShell\v1.0\powershell.exe")
WEEKDAYS = "Monday,Tuesday,Wednesday,Thursday,Friday"


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def execution_state(on: bool) -> int:
    """Flags for SetThreadExecutionState: on keeps the machine from going
    to sleep while a run lasts. Deliberately never ES_DISPLAY_REQUIRED: the
    screen may switch off and the session may lock as the organisation's
    policy says; a locked session keeps running."""
    return ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)


def ps_quote(text: str) -> str:
    """Single-quoted PowerShell literal; quotes doubled, control and
    non-ASCII characters escaped as [char] codes (one line, ASCII)."""
    out = []
    for ch in str(text):
        if ch == "'":
            out.append("''")
        elif 0x20 <= ord(ch) < 128:
            out.append(ch)
        else:  # control characters and non-ASCII
            for unit in _utf16_units(ch):
                out.append("' + [char]0x%04X + '" % unit)
    literal = "'" + "".join(out) + "'"
    return f"({literal})" if "[char]" in literal else literal


def _utf16_units(ch: str) -> list[int]:
    raw = ch.encode("utf-16-le")
    return [int.from_bytes(raw[i:i + 2], "little")
            for i in range(0, len(raw), 2)]


def register_script(spec: TaskSpec) -> str:
    """PowerShell that (re)registers one task for the current user.

    Any failure prints the error and exits 1; success exits 0.
    """
    body = []
    names = []
    for i, trig in enumerate(spec.triggers):
        var = f"$t{i}"
        names.append(var)
        if trig.kind == "daily":
            body.append(f"{var} = New-ScheduledTaskTrigger -Daily "
                        f"-At {trig.time} -ErrorAction Stop")
        elif trig.kind == "weekdays":
            body.append(f"{var} = New-ScheduledTaskTrigger -Weekly "
                        f"-DaysOfWeek {WEEKDAYS} -At {trig.time} "
                        f"-ErrorAction Stop")
        elif trig.kind == "weekly":
            body.append(f"{var} = New-ScheduledTaskTrigger -Weekly "
                        f"-DaysOfWeek {','.join(trig.days)} -At {trig.time} "
                        f"-ErrorAction Stop")
        elif trig.kind == "logon":
            body.append(f'{var} = New-ScheduledTaskTrigger -AtLogOn -User '
                        f'"$env:USERDOMAIN\\$env:USERNAME" '
                        f'-ErrorAction Stop')
        else:
            raise ValueError(f"unknown trigger kind '{trig.kind}'")
    body.append(
        f"$action = New-ScheduledTaskAction -Execute {ps_quote(spec.execute)}"
        f" -Argument {ps_quote(spec.arguments)}"
        f" -WorkingDirectory {ps_quote(spec.workdir)} -ErrorAction Stop")
    body.append(
        "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable "
        "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-MultipleInstances IgnoreNew "
        "-ExecutionTimeLimit (New-TimeSpan -Hours 6) -ErrorAction Stop")
    body.append(
        '$principal = New-ScheduledTaskPrincipal '
        '-UserId "$env:USERDOMAIN\\$env:USERNAME" '
        '-LogonType Interactive -RunLevel Limited -ErrorAction Stop')
    trig_arg = f" -Trigger @({', '.join(names)})" if names else ""
    body.append(
        f"Register-ScheduledTask -TaskName {ps_quote(spec.name)} "
        f"-Action $action{trig_arg} -Settings $settings "
        f"-Principal $principal -Force -ErrorAction Stop | Out-Null")
    return _guarded(body)


def _guarded(body: list[str]) -> str:
    """Wrap statements so any error prints and exits 1; success exits 0."""
    lines = ["$ErrorActionPreference = 'Continue'", "try {"]
    lines += ["    " + ln for ln in body]
    lines += ["} catch {", "    Write-Output ($_ | Out-String)",
              "    exit 1", "}", "exit 0"]
    return "\n".join(lines) + "\n"


def toast_script(title: str, body: str) -> str:
    """PowerShell that shows a toast, or a Popup if toasts are unavailable."""
    t, b = ps_quote(title), ps_quote(body)
    return "\n".join([
        "$ErrorActionPreference = 'Continue'",
        f"$title = {t}",
        f"$body = {b}",
        "try {",
        "    [void][Windows.UI.Notifications.ToastNotificationManager, "
        "Windows.UI.Notifications, ContentType = WindowsRuntime]",
        "    [void][Windows.Data.Xml.Dom.XmlDocument, "
        "Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]",
        "    $template = [Windows.UI.Notifications.ToastNotificationManager]"
        "::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02)",
        "    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument",
        "    $xml.LoadXml($template.GetXml())",
        "    $nodes = $xml.GetElementsByTagName('text')",
        "    $nodes.Item(0).InnerText = $title",
        "    $nodes.Item(1).InnerText = $body",
        "    $toast = New-Object "
        "Windows.UI.Notifications.ToastNotification $xml",
        f"    $notifier = [Windows.UI.Notifications.ToastNotificationManager]"
        f"::CreateToastNotifier({ps_quote(TOAST_APP_ID)})",
        "    $notifier.Show($toast)",
        "} catch {",
        "    $shell = New-Object -ComObject WScript.Shell",
        "    [void]$shell.Popup($body, 10, $title, 64)",
        "}",
    ]) + "\n"


def shortcut_script(path: str, target: str, arguments: str,
                    workdir: str) -> str:
    """PowerShell that writes a .lnk into the user's Startup folder."""
    return _guarded([
        f"$name = {ps_quote(path)}",
        "if (-not $name.EndsWith('.lnk')) { $name = $name + '.lnk' }",
        "$startup = [Environment]::GetFolderPath('Startup')",
        "$link = Join-Path $startup $name",
        "$shell = New-Object -ComObject WScript.Shell",
        "$sc = $shell.CreateShortcut($link)",
        f"$sc.TargetPath = {ps_quote(target)}",
        f"$sc.Arguments = {ps_quote(arguments)}",
        f"$sc.WorkingDirectory = {ps_quote(workdir)}",
        "$sc.Save()",
        "if (-not (Test-Path -LiteralPath $link)) "
        "{ throw 'shortcut was not created' }",
    ])


def http_status_script(url: str, timeout: float) -> str:
    """PowerShell that requests `url` through the system proxy with the
    signed-in user's credentials (what the probe verified on the target
    machine). Prints `STATUS <code>` for any HTTP answer, else `NONE`."""
    seconds = max(1, int(round(timeout)))
    return "\n".join([
        "$ErrorActionPreference = 'Continue'",
        f"$url = {ps_quote(url)}",
        "try {",
        "    $proxy = [System.Net.WebRequest]::GetSystemWebProxy()",
        "    $proxy.Credentials = "
        "[System.Net.CredentialCache]::DefaultNetworkCredentials",
        "    [System.Net.WebRequest]::DefaultWebProxy = $proxy",
        "    $resp = Invoke-WebRequest -Uri $url -UseBasicParsing "
        f"-UseDefaultCredentials -TimeoutSec {seconds} -ErrorAction Stop",
        "    Write-Output ('STATUS ' + [int]$resp.StatusCode)",
        "} catch [System.Net.WebException] {",
        "    $resp = $_.Exception.Response",
        "    if ($resp) { Write-Output ('STATUS ' + [int]$resp.StatusCode) }",
        "    else { Write-Output 'NONE' }",
        "} catch {",
        "    # PowerShell 7 raises HttpResponseException instead.",
        "    $resp = $_.Exception.Response",
        "    if ($resp -and $resp.StatusCode) "
        "{ Write-Output ('STATUS ' + [int]$resp.StatusCode) }",
        "    else { Write-Output 'NONE' }",
        "}",
    ]) + "\n"


PICK_FILTERS = {
    "py": "Python files (*.py)|*.py",
    "ps1": "PowerShell scripts (*.ps1)|*.ps1",
    "any": "All files (*.*)|*.*",
}


def _owner_lines(initial_dir: str) -> list[str]:
    """The script head shared by both dialogs: an invisible TopMost owner
    brings the dialog in front of the browser; it stays on screen (the
    dialog centres on its owner)."""
    return [
        "$ErrorActionPreference = 'Stop'",
        "Add-Type -AssemblyName System.Windows.Forms",
        "Add-Type -AssemblyName System.Drawing",
        f"$dir = {ps_quote(initial_dir)}",
        "# An invisible TopMost owner brings the dialog in front of the "
        "browser;",
        "# it stays on screen (the dialog centres on its owner).",
        "$owner = New-Object System.Windows.Forms.Form",
        "$owner.TopMost = $true",
        "$owner.Opacity = 0",
        "$owner.ShowInTaskbar = $false",
        "$owner.FormBorderStyle = 'None'",
        "$owner.StartPosition = 'CenterScreen'",
        "$owner.Size = New-Object System.Drawing.Size(1, 1)",
        "$owner.Show()",
        "$owner.Activate()",
    ]


def pick_folder_script(initial_dir: str) -> str:
    """PowerShell that shows a folder dialog in front of every window and
    prints `PICKED:` plus the Base64 of the UTF-8 path; cancelled prints
    nothing."""
    return "\n".join(_owner_lines(initial_dir) + [
        "try {",
        "    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog",
        "    $dlg.Description = 'Choose a folder'",
        "    if ($dir -and (Test-Path -LiteralPath $dir -PathType Container))"
        " { $dlg.SelectedPath = $dir }",
        "    if ($dlg.ShowDialog($owner) -eq "
        "[System.Windows.Forms.DialogResult]::OK) {",
        "        $bytes = [System.Text.Encoding]::UTF8.GetBytes("
        "$dlg.SelectedPath)",
        "        Write-Output ('PICKED:' + "
        "[System.Convert]::ToBase64String($bytes))",
        "    }",
        "} finally {",
        "    $owner.Dispose()",
        "}",
    ]) + "\n"


def pick_file_script(initial_dir: str, multiple: bool = False,
                     kind: str = "py") -> str:
    """PowerShell that shows an open-file dialog (filter by `kind`: py,
    ps1 or any) in front of every window and prints `PICKED:` plus the
    Base64 of the UTF-8 path (the script itself stays ASCII; a cancelled
    dialog prints nothing). With `multiple` several files can be chosen:
    one line each."""
    return "\n".join(_owner_lines(initial_dir) + [
        "try {",
        "    $dlg = New-Object System.Windows.Forms.OpenFileDialog",
        f"    $dlg.Filter = '{PICK_FILTERS[kind]}'",
        "    $dlg.Title = 'Choose files'" if multiple
        else "    $dlg.Title = 'Choose a file'",
        "    $dlg.Multiselect = $true" if multiple
        else "    $dlg.Multiselect = $false",
        "    if ($dir -and (Test-Path -LiteralPath $dir -PathType Container))"
        " { $dlg.InitialDirectory = $dir }",
        "    if ($dlg.ShowDialog($owner) -eq "
        "[System.Windows.Forms.DialogResult]::OK) {",
        "        foreach ($name in $dlg.FileNames) {",
        "            $bytes = [System.Text.Encoding]::UTF8.GetBytes($name)",
        "            Write-Output ('PICKED:' + "
        "[System.Convert]::ToBase64String($bytes))",
        "        }",
        "    }",
        "} finally {",
        "    $owner.Dispose()",
        "}",
    ]) + "\n"


_PICKED_RE = re.compile(r"^PICKED:([A-Za-z0-9+/=]+)\s*$", re.MULTILINE)


def parse_pick_outputs(stdout: str | None) -> list[str]:
    """Every path printed by pick_file_script, in its order."""
    paths = []
    for m in _PICKED_RE.finditer(stdout or ""):
        try:
            paths.append(base64.b64decode(m.group(1), validate=True)
                         .decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
    return paths


def parse_pick_output(stdout: str | None) -> str | None:
    """The (first) path printed by pick_file_script, else None."""
    paths = parse_pick_outputs(stdout)
    return paths[0] if paths else None


_STATUS_RE = re.compile(r"^STATUS ([0-9]{3})\s*$", re.MULTILINE)


def parse_http_status(stdout: str | None) -> int | None:
    """The status code printed by http_status_script, else None."""
    m = _STATUS_RE.search(stdout or "")
    return int(m.group(1)) if m else None


def parse_task_names(stdout: str, prefix: str) -> list[str]:
    """Task names from `schtasks /Query /FO CSV /NH` output, filtered by
    prefix (case-insensitive), leading backslash stripped, no duplicates."""
    names: list[str] = []
    seen: set[str] = set()
    for line in (stdout or "").splitlines():
        if not line.startswith('"'):
            continue
        try:
            first = next(csv.reader([line]))[0]
        except (StopIteration, csv.Error, IndexError):
            continue
        name = first.lstrip("\\")
        if name == "TaskName" or not name.lower().startswith(prefix.lower()):
            continue
        if name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
    return names


def log_error(state_root: Path, what: str, text: str) -> None:
    """Append an entry to <state>/cli-errors.log (may raise OSError)."""
    from datetime import datetime
    Path(state_root).mkdir(parents=True, exist_ok=True)
    with open(Path(state_root) / "cli-errors.log", "a", encoding="utf-8") as f:
        f.write(f"=== {datetime.now().isoformat(timespec='seconds')} "
                f"{what}\n{text}\n\n")


# ------------------------------------------------------------------ Windows

class WindowsPlatform:
    """Task Scheduler, toasts, process control and OneDrive state on Windows.

    Windows-only modules are imported lazily, so this file imports on any OS.
    """

    _STILL_ACTIVE = 259
    _CLOUD_ATTRS = 0x400000 | 0x1000  # RECALL_ON_DATA_ACCESS | OFFLINE

    def __init__(self, state_root: Path | None = None):
        # PowerShell script files go to <state>/tmp: started by Task
        # Scheduler, PowerShell refused .ps1 files in the user's temp folder
        # while scripts in the app folder ran. Errors nobody would see
        # (a failed notification) go to <state>/cli-errors.log.
        self.state_root = (state_root if state_root is None
                           or isinstance(state_root, Path) else Path(state_root))

    def _script_dir(self) -> Path:
        if self.state_root is not None:
            folder = self.state_root / "tmp"
            try:
                folder.mkdir(parents=True, exist_ok=True)
                return folder
            except OSError:
                pass
        return Path(tempfile.gettempdir())

    def _log_error(self, what: str, text: str) -> None:
        if self.state_root is None:
            return
        try:
            log_error(self.state_root, what, text)
        except Exception:
            pass

    @staticmethod
    def _flags(*names: str) -> int:
        flags = 0
        for n in names:
            flags |= getattr(subprocess, n, 0)
        return flags

    def _run(self, argv: list[str], timeout: float | None = None
             ) -> subprocess.CompletedProcess:
        return subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
            creationflags=self._flags("CREATE_NO_WINDOW"))

    def _run_ps(self, script: str, timeout: float = 60
                ) -> subprocess.CompletedProcess:
        """Run a script from a temp .ps1 file (no stdin console mode)."""
        path = self._script_dir() / f"cc-{uuid.uuid4().hex}.ps1"
        try:
            path.write_text(script, encoding="utf-8-sig", newline="\r\n")
            return self._run(
                ["powershell", "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-File", str(path)],
                timeout=timeout)
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    def _ps_checked(self, script: str, what: str) -> None:
        try:
            r = self._run_ps(script)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{what} failed: timed out after 60 s")
        if r.returncode != 0:
            raise RuntimeError(
                f"{what} failed (exit {r.returncode}): "
                f"{(r.stdout or '') + (r.stderr or '')}".strip())

    def http_status(self, url: str, timeout: float) -> int | None:
        try:
            r = self._run_ps(http_status_script(url, timeout))
        except Exception:  # timeout, PowerShell missing: no answer
            return None
        return parse_http_status(r.stdout)

    def pick_file(self, initial_dir: str, kind: str = "py") -> str | None:
        """Show the file dialog on the user's screen; None when cancelled,
        timed out or failed."""
        try:
            r = self._run_ps(pick_file_script(initial_dir, kind=kind),
                             timeout=600)
        except Exception:  # timeout, PowerShell missing: no choice made
            return None
        return parse_pick_output(r.stdout)

    def pick_files(self, initial_dir: str, kind: str = "py") -> list[str]:
        """Like pick_file, but several files may be chosen; [] when
        cancelled, timed out or failed."""
        try:
            r = self._run_ps(
                pick_file_script(initial_dir, multiple=True, kind=kind),
                timeout=600)
        except Exception:
            return []
        return parse_pick_outputs(r.stdout)

    def pick_folder(self, initial_dir: str) -> str | None:
        """Show the folder dialog; None when cancelled, timed out or
        failed."""
        try:
            r = self._run_ps(pick_folder_script(initial_dir), timeout=600)
        except Exception:
            return None
        return parse_pick_output(r.stdout)

    def notify(self, title: str, body: str) -> None:
        try:
            r = self._run_ps(toast_script(title, body))
        except Exception as e:  # a notification must never break a run
            print(f"notify failed: {e}")
            self._log_error("notify", f"{title}: {body}\n"
                                      f"{type(e).__name__}: {e}")
            return
        if r.returncode != 0:
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            print(f"notify failed (exit {r.returncode}): {out}")
            self._log_error("notify", f"{title}: {body}\n"
                                      f"exit {r.returncode}: {out}")

    def list_tasks(self, prefix: str) -> list[str]:
        r = self._run(["schtasks", "/Query", "/FO", "CSV", "/NH"])
        return parse_task_names(r.stdout, prefix)

    def register_task(self, spec: TaskSpec) -> None:
        self._ps_checked(register_script(spec),
                         f"registering task {spec.name}")

    def delete_task(self, name: str) -> None:
        r = self._run(["schtasks", "/Delete", "/TN", name, "/F"])
        if r.returncode != 0:
            raise RuntimeError(
                f"deleting task {name} failed (exit {r.returncode}): "
                f"{(r.stdout or '') + (r.stderr or '')}".strip())

    def kill_tree(self, pid: int) -> None:
        self._run(["taskkill", "/T", "/F", "/PID", str(int(pid))])

    @staticmethod
    def _kernel32():
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                  wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                         ctypes.POINTER(wintypes.DWORD)]
        k.GetExitCodeProcess.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        k.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
        k.GetFileAttributesW.restype = wintypes.DWORD
        return k

    def pid_alive(self, pid: int) -> bool:
        import ctypes
        from ctypes import wintypes
        k = self._kernel32()
        handle = k.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: exists
        try:
            code = wintypes.DWORD()
            if not k.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == self._STILL_ACTIVE
        finally:
            k.CloseHandle(handle)

    def is_cloud_only(self, path: Path) -> bool:
        attrs = self._kernel32().GetFileAttributesW(str(path))
        if attrs == 0xFFFFFFFF:
            return False
        return bool(attrs & self._CLOUD_ATTRS)

    def create_startup_shortcut(self, name: str, target: str, arguments: str,
                                workdir: str) -> None:
        self._ps_checked(
            shortcut_script(name, target, arguments, workdir),
            f"creating startup shortcut {name}")

    def computer_name(self) -> str:
        return os.environ.get("COMPUTERNAME") or socket.gethostname()

    @staticmethod
    def _set_thread_execution_state(flags: int) -> int:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.SetThreadExecutionState.argtypes = [wintypes.DWORD]
        k.SetThreadExecutionState.restype = wintypes.DWORD
        return k.SetThreadExecutionState(flags)

    def keep_awake(self, on: bool) -> None:
        """Keep the machine from sleeping (on) or let it again (off).

        The request belongs to the calling thread and ends with the process,
        so a runner that dies never leaves the machine held awake.
        """
        if not self._set_thread_execution_state(execution_state(on)):
            raise OSError("SetThreadExecutionState was refused")

    def spawn_detached(self, argv: list[str], cwd: Path) -> int:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=self._flags(
                "DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP",
                "CREATE_NO_WINDOW"),
            close_fds=True)
        return proc.pid


# -------------------------------------------------------------------- POSIX

class PosixPlatform:
    """Development stand-in (macOS/Linux): tasks live in a JSON file."""

    def __init__(self, state_root: Path):
        self.tasks_file = Path(state_root) / "dev-tasks.json"

    def _load(self) -> dict:
        try:
            return json.loads(self.tasks_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, tasks: dict) -> None:
        self.tasks_file.parent.mkdir(parents=True, exist_ok=True)
        self.tasks_file.write_text(json.dumps(tasks, indent=2),
                                   encoding="utf-8")

    def notify(self, title: str, body: str) -> None:
        print(f"[notify] {title}: {body}")

    def list_tasks(self, prefix: str) -> list[str]:
        return sorted(n for n in self._load() if n.startswith(prefix))

    def register_task(self, spec: TaskSpec) -> None:
        tasks = self._load()
        tasks[spec.name] = asdict(spec)
        self._save(tasks)

    def delete_task(self, name: str) -> None:
        tasks = self._load()
        if tasks.pop(name, None) is not None:
            self._save(tasks)

    def kill_tree(self, pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            # macOS answers EPERM for a group whose only member is a dead,
            # not yet reaped process. Signal the leader itself: a zombie
            # takes that without error, a real permission problem raises.
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def pid_alive(self, pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def is_cloud_only(self, path: Path) -> bool:
        return False

    def http_status(self, url: str, timeout: float) -> int | None:
        from control_center.checks import default_http_get
        return default_http_get(url, timeout)

    def pick_file(self, initial_dir: str, kind: str = "py") -> str | None:
        paths = self.pick_files(initial_dir, kind)
        return paths[0] if paths else None

    def pick_files(self, initial_dir: str, kind: str = "py") -> list[str]:
        """Development: the paths in CONTROL_CENTER_PICK (os.pathsep apart)."""
        picked = os.environ.get("CONTROL_CENTER_PICK") or ""
        return [p for p in picked.split(os.pathsep) if p]

    def pick_folder(self, initial_dir: str) -> str | None:
        """Development: the folder in CONTROL_CENTER_PICK_DIR."""
        return os.environ.get("CONTROL_CENTER_PICK_DIR") or None

    def create_startup_shortcut(self, name: str, target: str, arguments: str,
                                workdir: str) -> None:
        print(f"[startup shortcut] {name}: {target} {arguments} "
              f"(in {workdir})")

    def computer_name(self) -> str:
        return socket.gethostname()

    def keep_awake(self, on: bool) -> None:
        """Development: nothing to hold; the work machine is Windows."""

    def spawn_detached(self, argv: list[str], cwd: Path) -> int:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True)
        return proc.pid


def current_platform(state_root: Path) -> Platform:
    if os.name == "nt":
        return WindowsPlatform(state_root)
    return PosixPlatform(state_root)
