"""The copy-paste installer must reproduce the app sources exactly."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "install_control_center.py"


def _bundled():
    files = [p for p in (ROOT / "control_center").rglob("*")
             if p.is_file() and "__pycache__" not in p.parts]
    files.append(ROOT / "jobs.example.toml")
    return files


def _install(target):
    subprocess.run([sys.executable, str(INSTALLER), str(target)],
                   check=True, capture_output=True)


def test_installer_current():
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_installer.py"), "--check"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_installer_ascii():
    INSTALLER.read_bytes().decode("ascii")


def test_installer_roundtrip(tmp_path):
    _install(tmp_path)
    for src in _bundled():
        rel = src.relative_to(ROOT)
        assert (tmp_path / rel).read_bytes() == src.read_bytes(), rel
    cmd = (tmp_path / "control-center.cmd").read_bytes()
    assert b"-m control_center" in cmd
    assert cmd.count(b"\r\n") == cmd.count(b"\n") == 4
    assert cmd.startswith(b"@echo off\r\n")
    assert sys.executable.encode("ascii", "replace") in cmd


def test_installer_keeps_jobs_toml_and_state(tmp_path):
    (tmp_path / "jobs.toml").write_text("mine = 1\n")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "x.json").write_text("{}")
    _install(tmp_path)
    assert (tmp_path / "jobs.toml").read_text() == "mine = 1\n"
    assert (tmp_path / "state" / "x.json").read_text() == "{}"
