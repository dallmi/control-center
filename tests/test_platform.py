import json
import subprocess
from pathlib import Path

from control_center.platform import (
    PosixPlatform, TaskSpec, WindowsPlatform, parse_task_names, ps_quote, TaskTrigger, current_platform, register_script,
    shortcut_script, toast_script, http_status_script, parse_http_status,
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
    assert data["CC-a"]["triggers"][0] == {"kind": "weekdays", "time": "07:30"}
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
