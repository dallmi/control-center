"""Operating-system services the Control Center needs, behind one interface."""
from __future__ import annotations

import csv
import json
import os
import signal
import socket
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class TaskTrigger:
    kind: str  # "daily", "weekdays" or "logon"
    time: str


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


# ------------------------------------------------------------ script builders
# Pure functions, so they can be tested on any OS. Output is ASCII only.

TOAST_APP_ID = (r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}"
                r"\WindowsPowerShell\v1.0\powershell.exe")
WEEKDAYS = "Monday,Tuesday,Wednesday,Thursday,Friday"


def ps_quote(text: str) -> str:
    """Single-quoted PowerShell literal; quotes doubled, non-ASCII escaped."""
    out = []
    for ch in str(text):
        if ch == "'":
            out.append("''")
        elif ord(ch) < 128:
            out.append(ch)
        else:
            for unit in _utf16_units(ch):
                out.append("' + [char]0x%04X + '" % unit)
    literal = "'" + "".join(out) + "'"
    return f"({literal})" if "[char]" in literal else literal


def _utf16_units(ch: str) -> list[int]:
    raw = ch.encode("utf-16-le")
    return [int.from_bytes(raw[i:i + 2], "little")
            for i in range(0, len(raw), 2)]


def register_script(spec: TaskSpec) -> str:
    """PowerShell that (re)registers one task for the current user."""
    lines = ["$ErrorActionPreference = 'Continue'"]
    names = []
    for i, trig in enumerate(spec.triggers):
        var = f"$t{i}"
        names.append(var)
        if trig.kind == "daily":
            lines.append(f"{var} = New-ScheduledTaskTrigger -Daily "
                         f"-At {trig.time}")
        elif trig.kind == "weekdays":
            lines.append(f"{var} = New-ScheduledTaskTrigger -Weekly "
                         f"-DaysOfWeek {WEEKDAYS} -At {trig.time}")
        elif trig.kind == "logon":
            lines.append(f"{var} = New-ScheduledTaskTrigger -AtLogOn")
        else:
            raise ValueError(f"unknown trigger kind '{trig.kind}'")
    lines.append(
        f"$action = New-ScheduledTaskAction -Execute {ps_quote(spec.execute)}"
        f" -Argument {ps_quote(spec.arguments)}"
        f" -WorkingDirectory {ps_quote(spec.workdir)}")
    lines.append(
        "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable "
        "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-MultipleInstances IgnoreNew "
        "-ExecutionTimeLimit (New-TimeSpan -Hours 6)")
    lines.append(
        '$principal = New-ScheduledTaskPrincipal '
        '-UserId "$env:USERDOMAIN\\$env:USERNAME" '
        '-LogonType Interactive -RunLevel Limited')
    trig_arg = f" -Trigger @({', '.join(names)})" if names else ""
    lines.append(
        f"Register-ScheduledTask -TaskName {ps_quote(spec.name)} "
        f"-Action $action{trig_arg} -Settings $settings "
        f"-Principal $principal -Force -ErrorAction Stop | Out-Null")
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
    return "\n".join([
        "$ErrorActionPreference = 'Continue'",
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
        "if (-not (Test-Path -LiteralPath $link)) { exit 1 }",
    ]) + "\n"


# ------------------------------------------------------------------ Windows

class WindowsPlatform:
    """Task Scheduler, toasts, process control and OneDrive state on Windows.

    Windows-only modules are imported lazily, so this file imports on any OS.
    """

    _STILL_ACTIVE = 259
    _CLOUD_ATTRS = 0x400000 | 0x1000  # RECALL_ON_DATA_ACCESS | OFFLINE

    @staticmethod
    def _flags(*names: str) -> int:
        flags = 0
        for n in names:
            flags |= getattr(subprocess, n, 0)
        return flags

    def _run(self, argv: list[str], stdin: str | None = None
             ) -> subprocess.CompletedProcess:
        return subprocess.run(
            argv, input=stdin, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            creationflags=self._flags("CREATE_NO_WINDOW"))

    def _powershell(self, script: str) -> subprocess.CompletedProcess:
        return self._run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-Command", "-"], stdin=script)

    def _powershell_checked(self, script: str, what: str) -> None:
        r = self._powershell(script)
        if r.returncode != 0:
            raise RuntimeError(
                f"{what} failed (exit {r.returncode}): "
                f"{(r.stdout or '') + (r.stderr or '')}".strip())

    def notify(self, title: str, body: str) -> None:
        try:
            self._powershell(toast_script(title, body))
        except Exception as e:  # a notification must never break a run
            print(f"notify failed: {e}")

    def list_tasks(self, prefix: str) -> list[str]:
        r = self._run(["schtasks", "/Query", "/FO", "CSV", "/NH"])
        names: list[str] = []
        for line in (r.stdout or "").splitlines():
            if not line.startswith('"'):
                continue
            try:
                first = next(csv.reader([line]))[0]
            except (StopIteration, csv.Error, IndexError):
                continue
            name = first.lstrip("\\")
            if name == "TaskName" or not name.startswith(prefix):
                continue
            if name not in names:
                names.append(name)
        return names

    def register_task(self, spec: TaskSpec) -> None:
        self._powershell_checked(register_script(spec),
                                 f"registering task {spec.name}")

    def delete_task(self, name: str) -> None:
        r = self._run(["schtasks", "/Delete", "/TN", name, "/F"])
        if r.returncode != 0:
            raise RuntimeError(
                f"deleting task {name} failed (exit {r.returncode}): "
                f"{(r.stdout or '') + (r.stderr or '')}".strip())

    def kill_tree(self, pid: int) -> None:
        self._run(["taskkill", "/T", "/F", "/PID", str(int(pid))])

    def pid_alive(self, pid: int) -> bool:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return kernel32.GetLastError() == 5  # access denied: exists
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == self._STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    def is_cloud_only(self, path: Path) -> bool:
        import ctypes
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs in (0xFFFFFFFF, -1):
            return False
        return bool(attrs & self._CLOUD_ATTRS)

    def create_startup_shortcut(self, name: str, target: str, arguments: str,
                                workdir: str) -> None:
        self._powershell_checked(
            shortcut_script(name, target, arguments, workdir),
            f"creating startup shortcut {name}")

    def computer_name(self) -> str:
        return os.environ.get("COMPUTERNAME") or socket.gethostname()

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

    def create_startup_shortcut(self, name: str, target: str, arguments: str,
                                workdir: str) -> None:
        print(f"[startup shortcut] {name}: {target} {arguments} "
              f"(in {workdir})")

    def computer_name(self) -> str:
        return socket.gethostname()

    def spawn_detached(self, argv: list[str], cwd: Path) -> int:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True)
        return proc.pid


def current_platform(state_root: Path) -> Platform:
    if os.name == "nt":
        return WindowsPlatform()
    return PosixPlatform(state_root)
