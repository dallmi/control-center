import json

from control_center.platform import (
    PosixPlatform, TaskSpec, TaskTrigger, current_platform, register_script,
    shortcut_script, toast_script,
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
