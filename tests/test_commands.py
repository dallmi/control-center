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


def test_build_command_exact():
    settings = make_settings("C:\\A\\Anaconda")
    bat = str(settings.conda_root / "condabin" / "conda.bat")
    assert build_command(Step("x", "s.py"), settings) == (
        f'cmd /c "call {bat} activate Analytics && python s.py"')


def test_spaces_are_quoted():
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
