import json
import subprocess
from pathlib import Path

from control_center.platform import (
    PosixPlatform, TaskSpec, WindowsPlatform, parse_task_names, ps_quote, TaskTrigger, current_platform, register_script,
    shortcut_script, toast_script, http_status_script, parse_http_status,
    pick_file_script, parse_pick_output, execution_state,
)


def _spec(name="CC-cplan", triggers=None):
    return TaskSpec(
        name, r"D:\Tools\py\pythonw.exe",
        "-m control_center run cplan --trigger scheduled",
        r"D:\Tools\control-center",
        tuple(triggers if triggers is not None
              else [TaskTrigger("weekdays", "07:30"),
                    TaskTrigger("daily", "18:00")]))


def test_register_script_contents():
    s = register_script(_spec())
    for part in (
        "-Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday "
        "-At 07:30",
        "-Daily -At 18:00",
        "-StartWhenAvailable",
        "-MultipleInstances IgnoreNew",
        "-ExecutionTimeLimit (New-TimeSpan -Hours 6)",
        "-LogonType Interactive",
        "-RunLevel Limited",
        "-Force -ErrorAction Stop",
        "-TaskName 'CC-cplan'",
    ):
        assert part in s
    assert s.startswith("$ErrorActionPreference = 'Continue'")


def test_register_script_weekly_trigger():
    spec = _spec(triggers=[TaskTrigger("weekly", "09:00",
                                       ("Tuesday", "Thursday"))])
    script = register_script(spec)
    assert ("New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday,Thursday "
            "-At 09:00") in script


def test_register_script_escapes_quotes():
    s = register_script(_spec(name="CC-it's"))
    assert "-TaskName 'CC-it''s'" in s


def test_register_script_non_ascii_is_escaped():
    s = register_script(TaskSpec("CC-x", "p.exe", "a", "D:\\Ma\u00dfe",
                                 (TaskTrigger("daily", "08:00"),)))
    assert "[char]0x00DF" in s
    assert "-WorkingDirectory ('D:\\Ma' + [char]0x00DF + 'e')" in s


def test_script_is_ascii():
    for s in (register_script(_spec(name="CC-\u00e4")),
              toast_script("Titel \u2713", "it's done"),
              shortcut_script("Control Center", r"D:\x\pythonw.exe", "-m a",
                              "D:\\W\u00f6rk")):
        s.encode("ascii")


def test_toast_script_shape():
    s = toast_script("T", "B")
    assert "ToastText02" in s
    assert "GetXml()" in s
    assert "WScript.Shell" in s and ".Popup($body, 10, $title, 64)" in s
    assert "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}" in s


def test_shortcut_script_shape():
    s = shortcut_script("CC", "t.exe", "-m x", "W")
    assert "GetFolderPath('Startup')" in s
    assert "CreateShortcut" in s


def test_posix_tasks_roundtrip(tmp_path):
    p = PosixPlatform(tmp_path)
    assert p.list_tasks("CC-") == []
    p.register_task(_spec("CC-b"))
    p.register_task(_spec("CC-a"))
    p.register_task(_spec("Other"))
    assert p.list_tasks("CC-") == ["CC-a", "CC-b"]
    data = json.loads((tmp_path / "dev-tasks.json").read_text())
    assert data["CC-a"]["triggers"][0] == {"kind": "weekdays", "time": "07:30",
                                         "days": []}
    p.delete_task("CC-a")
    p.delete_task("CC-missing")
    assert p.list_tasks("CC-") == ["CC-b"]


def test_posix_misc(tmp_path, capsys):
    p = PosixPlatform(tmp_path)
    p.notify("T", "B")
    assert "T" in capsys.readouterr().out
    assert p.is_cloud_only(tmp_path) is False
    assert p.pid_alive(2 ** 22 + 12345) is False
    p.create_startup_shortcut("n", "t", "a", "w")
    assert p.computer_name()
    pid = p.spawn_detached(["sleep", "30"], tmp_path)
    assert p.pid_alive(pid)
    p.kill_tree(pid)
    p.kill_tree(pid)  # already gone: no error


def test_kill_tree_of_a_dead_unreaped_process_is_no_error(tmp_path):
    # macOS answers killpg on a group that holds only a zombie with EPERM,
    # not ESRCH; that is "already gone", not a failure (was flaky above).
    import os
    import signal
    import time
    if os.name == "nt":
        return
    p = PosixPlatform(tmp_path)
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    os.killpg(proc.pid, signal.SIGKILL)
    deadline = time.time() + 5
    while time.time() < deadline:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(proc.pid)],
                               capture_output=True, text=True).stdout.strip()
        if state.startswith("Z"):
            break
        time.sleep(0.01)
    try:
        p.kill_tree(proc.pid)
    finally:
        proc.wait()


def test_kill_tree_still_reports_a_real_permission_error(tmp_path,
                                                         monkeypatch):
    import os
    if os.name == "nt":
        return

    def denied(*a):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "killpg", denied)
    monkeypatch.setattr(os, "kill", denied)
    import pytest
    with pytest.raises(PermissionError):
        PosixPlatform(tmp_path).kill_tree(4242)


def test_current_platform_is_posix_here(tmp_path):
    import os
    if os.name != "nt":
        assert isinstance(current_platform(tmp_path), PosixPlatform)


def test_register_script_fails_loudly():
    s = register_script(_spec(triggers=[TaskTrigger("daily", "08:00"),
                                        TaskTrigger("logon", "")]))
    assert "exit 1" in s and s.rstrip().endswith("exit 0")
    assert "} catch {" in s
    for line in s.splitlines():
        if "New-ScheduledTask" in line or "Register-ScheduledTask" in line:
            assert "-ErrorAction Stop" in line, line
    assert '-AtLogOn -User "$env:USERDOMAIN\\$env:USERNAME"' in s


def test_shortcut_script_fails_loudly():
    s = shortcut_script("n", "t", "a", "w")
    assert "exit 1" in s and "throw" in s


def test_ps_quote_has_no_raw_control_chars():
    q = ps_quote("a\nb\r\tc")
    assert "\n" not in q and "\r" not in q and "\t" not in q
    assert "[char]0x000A" in q and "[char]0x000D" in q


def test_parse_task_names():
    out = "\n".join([
        '"\\CC-a","N/A","Ready"',
        '"\\cc-b","N/A","Ready"',
        '"\\CC-A","N/A","Ready"',
        '"\\Microsoft\\Windows\\X","N/A","Ready"',
        '"\\Other","N/A","Ready"',
        'INFO: There are no scheduled tasks presently available.',
        '"TaskName","Next Run Time","Status"',
        '',
    ])
    assert parse_task_names(out, "CC-") == ["CC-a", "cc-b"]
    assert parse_task_names("", "CC-") == []


def test_windows_runs_script_from_file(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"] = argv
        seen["kw"] = kw
        path = Path(argv[argv.index("-File") + 1])
        seen["path"] = path
        seen["text"] = path.read_bytes()
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    WindowsPlatform().register_task(_spec())
    argv = seen["argv"]
    assert "-File" in argv and "-Command" not in argv
    assert "-NonInteractive" in argv
    assert seen["path"].suffix == ".ps1"
    assert seen["text"].startswith(b"\xef\xbb\xbf")
    assert seen["kw"]["timeout"] == 60
    assert not seen["path"].exists()


def test_windows_register_failure_raises(monkeypatch):
    monkeypatch.setattr(
        subprocess, "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "boom", ""))
    try:
        WindowsPlatform().register_task(_spec())
    except RuntimeError as e:
        assert "boom" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_windows_notify_never_raises(monkeypatch, capsys):
    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 60)

    monkeypatch.setattr(subprocess, "run", boom)
    WindowsPlatform().notify("t", "b")
    assert "notify failed" in capsys.readouterr().out


def test_http_status_script_uses_system_proxy():
    script = http_status_script("https://api.example.org/v1?a='b'", 20.0)
    script.encode("ascii")
    assert script.startswith("$ErrorActionPreference = 'Continue'\n")
    assert "[System.Net.WebRequest]::GetSystemWebProxy()" in script
    assert "[System.Net.CredentialCache]::DefaultNetworkCredentials" in script
    assert ("Invoke-WebRequest -Uri $url -UseBasicParsing "
            "-UseDefaultCredentials -TimeoutSec 20 -ErrorAction Stop") in script
    assert "catch [System.Net.WebException]" in script
    assert "$_.Exception.Response" in script
    assert "$url = 'https://api.example.org/v1?a=''b'''" in script
    assert "'NONE'" in script


def test_parse_http_status():
    assert parse_http_status("STATUS 401\r\n") == 401
    assert parse_http_status("warning text\nSTATUS 200\n") == 200
    assert parse_http_status("NONE\n") is None
    assert parse_http_status("") is None
    assert parse_http_status(None) is None
    assert parse_http_status("STATUS abc\n") is None


def test_windows_http_status(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        path = Path(argv[argv.index("-File") + 1])
        seen["text"] = path.read_text(encoding="utf-8-sig")
        return subprocess.CompletedProcess(argv, 0, "STATUS 401\r\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert WindowsPlatform().http_status("https://x.example/", 20.0) == 401
    assert "GetSystemWebProxy" in seen["text"]

    monkeypatch.setattr(
        subprocess, "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "NONE\r\n", ""))
    assert WindowsPlatform().http_status("https://x.example/", 20.0) is None

    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 60)
    monkeypatch.setattr(subprocess, "run", boom)
    assert WindowsPlatform().http_status("https://x.example/", 20.0) is None


def test_posix_http_status_uses_urllib(monkeypatch, tmp_path):
    from control_center import checks
    monkeypatch.setattr(checks, "default_http_get", lambda u, t: 204)
    assert PosixPlatform(tmp_path).http_status("http://x/", 20.0) == 204


def _capture_script_path(monkeypatch, rc=0, out=""):
    seen = {}

    def fake_run(argv, **kw):
        path = Path(argv[argv.index("-File") + 1])
        seen["path"] = path
        seen["existed"] = path.exists()
        return subprocess.CompletedProcess(argv, rc, out, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def test_windows_scripts_are_written_to_the_state_folder(tmp_path, monkeypatch):
    # Under Task Scheduler PowerShell refused script files in the user's
    # temp folder, while scripts in the app folder run; so write them there.
    seen = _capture_script_path(monkeypatch)
    WindowsPlatform(state_root=tmp_path).register_task(_spec())
    assert seen["existed"]
    assert seen["path"].parent == tmp_path / "tmp"
    assert not seen["path"].exists()


def test_windows_script_folder_falls_back_to_temp(tmp_path, monkeypatch):
    import tempfile
    blocker = tmp_path / "state"
    blocker.write_text("not a folder")
    seen = _capture_script_path(monkeypatch)
    WindowsPlatform(state_root=blocker).register_task(_spec())
    assert seen["path"].parent == Path(tempfile.gettempdir())


def test_windows_notify_failure_is_logged(tmp_path, monkeypatch):
    _capture_script_path(monkeypatch, rc=1, out="File x.ps1 cannot be loaded")
    WindowsPlatform(state_root=tmp_path).notify("Title", "Body")
    log = (tmp_path / "cli-errors.log").read_text(encoding="utf-8")
    assert "notify" in log and "cannot be loaded" in log and "Title" in log


def test_windows_notify_exception_is_logged(tmp_path, monkeypatch):
    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 60)

    monkeypatch.setattr(subprocess, "run", boom)
    WindowsPlatform(state_root=tmp_path).notify("t", "b")
    assert "TimeoutExpired" in (tmp_path / "cli-errors.log").read_text(
        encoding="utf-8")


def test_current_platform_passes_state_root(tmp_path, monkeypatch):
    import control_center.platform as plat_mod
    monkeypatch.setattr(plat_mod.os, "name", "nt")
    p = plat_mod.current_platform(tmp_path)
    monkeypatch.undo()
    assert isinstance(p, WindowsPlatform) and p.state_root is tmp_path


def test_pick_file_script_is_ascii_and_safe():
    s = pick_file_script("D:\\Tools\\\u00dcbersicht")
    s.encode("ascii")
    assert "OpenFileDialog" in s and "TopMost" in s
    assert "ToBase64String" in s
    assert "Python files (*.py)|*.py" in s
    # hidden but not parked off-screen (the dialog centres on its owner)
    for part in ("$owner.Opacity = 0", "$owner.ShowInTaskbar = $false",
                 "$owner.StartPosition = 'CenterScreen'",
                 "$owner.TopMost = $true"):
        assert part in s
    assert "-32000" not in s and "Location" not in s


def test_parse_pick_output():
    import base64
    p = "D:\\Tools\\\u00dcbersicht\\x.py"
    out = "noise\nPICKED:" + base64.b64encode(p.encode("utf-8")).decode() \
        + "\n"
    assert parse_pick_output(out) == p
    assert parse_pick_output("") is None
    assert parse_pick_output(None) is None
    assert parse_pick_output("PICKED:!!notbase64!!") is None


def test_windows_pick_file_runs_with_long_timeout(monkeypatch):
    import base64
    seen = {}

    def fake_run(argv, **kw):
        seen["timeout"] = kw["timeout"]
        out = "PICKED:" + base64.b64encode(b"D:\\a\\b.py").decode() + "\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert WindowsPlatform().pick_file("D:\\a") == "D:\\a\\b.py"
    assert seen["timeout"] == 600


def test_windows_pick_file_timeout_returns_none(monkeypatch):
    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 600)

    monkeypatch.setattr(subprocess, "run", boom)
    assert WindowsPlatform().pick_file("D:\\a") is None


def test_windows_pick_file_cancel_returns_none(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw:
                        subprocess.CompletedProcess(argv, 0, "", ""))
    assert WindowsPlatform().pick_file("D:\\a") is None


def test_posix_pick_file_reads_environment(tmp_path, monkeypatch):
    plat = PosixPlatform(tmp_path)
    monkeypatch.delenv("CONTROL_CENTER_PICK", raising=False)
    assert plat.pick_file(str(tmp_path)) is None
    monkeypatch.setenv("CONTROL_CENTER_PICK", "/x/y.py")
    assert plat.pick_file(str(tmp_path)) == "/x/y.py"


# ------------------------------------------------ choosing several files

def test_pick_file_script_single_or_multiple():
    from control_center.platform import parse_pick_outputs
    one = pick_file_script("D:\\Tools")
    many = pick_file_script("D:\\Tools", multiple=True)
    many.encode("ascii")
    assert "$dlg.Multiselect = $false" in one
    assert "$dlg.Multiselect = $true" in many
    assert "foreach ($name in $dlg.FileNames)" in one
    assert "foreach ($name in $dlg.FileNames)" in many
    import base64
    paths = ["D:\\a\\1.py", "D:\\\u00dc\\2.py"]
    out = "".join("PICKED:" + base64.b64encode(p.encode("utf-8")).decode()
                  + "\r\n" for p in paths) + "PICKED:!!bad!!\n"
    assert parse_pick_outputs(out) == paths
    assert parse_pick_output(out) == paths[0]
    assert parse_pick_outputs(None) == []


def test_windows_pick_files(monkeypatch):
    import base64
    import types
    seen = {}

    def fake_run_ps(self, script, timeout=60):
        seen["multi"] = "$dlg.Multiselect = $true" in script
        seen["timeout"] = timeout
        lines = ["PICKED:" + base64.b64encode(p.encode()).decode()
                 for p in ("D:\\a\\b.py", "D:\\a\\c.py")]
        return types.SimpleNamespace(stdout="\n".join(lines) + "\n")

    monkeypatch.setattr(WindowsPlatform, "_run_ps", fake_run_ps)
    assert WindowsPlatform().pick_files("D:\\a") == ["D:\\a\\b.py",
                                                    "D:\\a\\c.py"]
    assert seen == {"multi": True, "timeout": 600}

    def boom(self, script, timeout=60):
        raise RuntimeError("no powershell")

    monkeypatch.setattr(WindowsPlatform, "_run_ps", boom)
    assert WindowsPlatform().pick_files("D:\\a") == []


def test_posix_pick_files_reads_environment(tmp_path, monkeypatch):
    import os as _os
    plat = PosixPlatform(tmp_path)
    monkeypatch.delenv("CONTROL_CENTER_PICK", raising=False)
    assert plat.pick_files(str(tmp_path)) == []
    monkeypatch.setenv("CONTROL_CENTER_PICK", _os.pathsep.join(["/x/a.py",
                                                               "/x/b.py"]))
    assert plat.pick_files(str(tmp_path)) == ["/x/a.py", "/x/b.py"]
    assert plat.pick_file(str(tmp_path)) == "/x/a.py"


def test_execution_state_keeps_system_not_display_awake():
    es_continuous, es_system, es_display = 0x80000000, 0x1, 0x2
    assert execution_state(True) == es_continuous | es_system
    assert execution_state(False) == es_continuous
    # The screen lock stays the organisation's: never hold the display.
    assert not execution_state(True) & es_display


def test_windows_keep_awake_sets_thread_execution_state(monkeypatch):
    calls = []

    def fake_set(flags):
        calls.append(flags)
        return 0x80000000  # previous state: non-zero means it worked

    monkeypatch.setattr(WindowsPlatform, "_set_thread_execution_state",
                        staticmethod(fake_set))
    plat = WindowsPlatform()
    plat.keep_awake(True)
    plat.keep_awake(False)
    assert calls == [execution_state(True), execution_state(False)]


def test_windows_keep_awake_refused_raises(monkeypatch):
    monkeypatch.setattr(WindowsPlatform, "_set_thread_execution_state",
                        staticmethod(lambda flags: 0))
    try:
        WindowsPlatform().keep_awake(True)
    except OSError as e:
        assert "SetThreadExecutionState" in str(e)
    else:
        raise AssertionError("expected OSError")


def test_posix_keep_awake_is_a_no_op(tmp_path):
    p = PosixPlatform(tmp_path)
    p.keep_awake(True)
    p.keep_awake(False)


# ------------------------------------------------ file kinds and folders

def test_pick_file_script_filters_by_kind():
    ps1 = pick_file_script("D:\\Tools", kind="ps1")
    assert "PowerShell scripts (*.ps1)|*.ps1" in ps1
    assert "*.py" not in ps1
    assert "All files (*.*)|*.*" in pick_file_script("D:\\Tools", kind="any")
    assert "Python files (*.py)|*.py" in pick_file_script("D:\\Tools")


def test_pick_folder_script_uses_folder_dialog():
    from control_center.platform import pick_folder_script
    s = pick_folder_script("D:\\Tools\\\u00dcbersicht")
    s.encode("ascii")
    assert "FolderBrowserDialog" in s and "OpenFileDialog" not in s
    assert "$owner.TopMost = $true" in s and "ToBase64String" in s
    assert "$dlg.SelectedPath" in s


def test_windows_pick_folder(monkeypatch):
    import base64
    import types
    out = ["PICKED:" + base64.b64encode(b"D:\\a").decode() + "\r\n"]

    def fake_run_ps(self, script, timeout=60):
        assert "FolderBrowserDialog" in script and timeout == 600
        return types.SimpleNamespace(stdout=out[0])

    monkeypatch.setattr(WindowsPlatform, "_run_ps", fake_run_ps)
    assert WindowsPlatform().pick_folder("D:\\x") == "D:\\a"
    out[0] = ""
    assert WindowsPlatform().pick_folder("D:\\x") is None
