from pathlib import Path

from control_center.commands import build_command, inner_command, quote, step_env
from control_center.config import Job, Schedule, Settings, Step


def make_settings(conda_root):
    return Settings(
        projects="D:\\Projects", conda_root=Path(conda_root), conda_env="Analytics",
        conda_python=Path("python.exe"), remind_at="09:00", port=8790,
        holidays=frozenset(), onedrive="",
    )


def test_quote():
    assert quote("plain") == "plain"
    for ch in " ()&^":
        assert quote(f"a{ch}b") == f'"a{ch}b"'


def test_ps1():
    assert inner_command(Step("Refresh", "refresh.ps1 -NoStudio")) == (
        "powershell -NoProfile -ExecutionPolicy Bypass -File refresh.ps1 -NoStudio")


def test_py():
    step = Step("x", "UnifiedPipeline/scripts/1_cms_metadata.py")
    assert inner_command(step) == "python UnifiedPipeline/scripts/1_cms_metadata.py"


def test_other_unchanged():
    assert inner_command(Step("x", "dir /b")) == "dir /b"


def _condabin_exists(monkeypatch):
    import control_center.commands as commands
    monkeypatch.setattr(commands, "activation_script",
                        lambda s: s.conda_root / "condabin" / "conda.bat")


def test_build_command_exact(monkeypatch):
    _condabin_exists(monkeypatch)
    settings = make_settings("C:\\A\\Anaconda")
    bat = str(settings.conda_root / "condabin" / "conda.bat")
    assert build_command(Step("x", "s.py"), settings) == (
        f'cmd /c "call {bat} activate Analytics && python s.py"')


def test_no_activation_script_runs_command_as_is():
    settings = make_settings("D:\\nowhere\\Anaconda")
    assert build_command(Step("x", "s.py"), settings) == 'cmd /c "python s.py"'


def test_spaces_are_quoted(monkeypatch):
    _condabin_exists(monkeypatch)
    settings = make_settings("D:\\Tools\\A B (x)\\Anaconda")
    bat = str(settings.conda_root / "condabin" / "conda.bat")
    out = build_command(Step("x", '"my dir\\run.ps1" -X'), settings)
    assert out.count(f'"{bat}"') == 1
    assert out.count('"my dir\\run.ps1"') == 1
    assert out == (
        f'cmd /c "call "{bat}" activate Analytics && powershell -NoProfile '
        f'-ExecutionPolicy Bypass -File "my dir\\run.ps1" -X"')


def test_step_env():
    job = Job(id="j", name="J", cwd=Path("."), period="day",
              schedule=Schedule(kind="manual"), steps=(), pre=(), post=(),
              vars={"A": "1"}, group=None, follow_up="", remind_from_day=None)
    env = step_env(job, {"PATH": "p", "A": "0"})
    assert env["A"] == "1" and env["PATH"] == "p"
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_step_env_overrides_win_over_vars():
    job = Job(id="j", name="J", cwd=Path("."), period="day",
              schedule=Schedule(kind="manual"), steps=(), pre=(), post=(),
              vars={"OUT": "vars", "B": "2"}, group=None, follow_up="",
              remind_from_day=None)
    env = step_env(job, {"OUT": "base"}, overrides={"OUT": "target"})
    assert env["OUT"] == "target" and env["B"] == "2"


def _settings_with(tmp_path, *rel):
    root = tmp_path / "Anaconda"
    for r in rel:
        p = root.joinpath(*r.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("@echo off\n")
    return Settings(
        projects="D:\\Projects", conda_root=root, conda_env="Analytics",
        conda_python=root / "envs" / "Analytics" / "python.exe", remind_at="09:00",
        port=8790, holidays=frozenset(), onedrive="",
    )


def test_activation_prefers_condabin(tmp_path):
    s = _settings_with(tmp_path, "condabin/conda.bat", "Scripts/activate.bat")
    bat = str(s.conda_root / "condabin" / "conda.bat")
    assert build_command(Step("x", "s.py"), s) == (
        f'cmd /c "call {quote(bat)} activate Analytics && python s.py"')


def test_activation_falls_back_to_scripts_activate(tmp_path):
    s = _settings_with(tmp_path, "Scripts/activate.bat")
    bat = str(s.conda_root / "Scripts" / "activate.bat")
    env_dir = str(s.conda_python.parent)
    assert build_command(Step("x", "s.py"), s) == (
        f'cmd /c "call {quote(bat)} {quote(env_dir)} && python s.py"')


def test_activation_falls_back_to_library_conda(tmp_path):
    s = _settings_with(tmp_path, "Library/bin/conda.bat")
    bat = str(s.conda_root / "Library" / "bin" / "conda.bat")
    assert build_command(Step("x", "s.py"), s) == (
        f'cmd /c "call {quote(bat)} activate Analytics && python s.py"')


def test_step_env_path_activation_without_script(tmp_path):
    import os
    s = _settings_with(tmp_path)  # no activation script at all
    py = s.conda_python
    py.parent.mkdir(parents=True)
    py.write_text("")
    job = Job(id="j", name="J", cwd=Path("."), period="day",
              schedule=Schedule(kind="manual"), steps=(), pre=(), post=(),
              vars={}, group=None, follow_up="", remind_from_day=None)
    env = step_env(job, {"Path": "orig"}, s)
    parts = env["Path"].split(os.pathsep)
    assert parts[0] == str(py.parent)
    assert str(py.parent / "Library" / "bin") in parts
    assert parts[-1] == "orig"
    assert env["CONDA_PREFIX"] == str(py.parent)
    assert env["CONDA_DEFAULT_ENV"] == "Analytics"


def test_step_env_unchanged_when_script_exists(tmp_path):
    s = _settings_with(tmp_path, "Scripts/activate.bat")
    job = Job(id="j", name="J", cwd=Path("."), period="day",
              schedule=Schedule(kind="manual"), steps=(), pre=(), post=(),
              vars={}, group=None, follow_up="", remind_from_day=None)
    env = step_env(job, {"PATH": "orig"}, s)
    assert env["PATH"] == "orig" and "CONDA_PREFIX" not in env
