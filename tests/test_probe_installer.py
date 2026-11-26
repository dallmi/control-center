"""The copy-paste installer must reproduce the probe sources exactly."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBE_DIR = ROOT / "spike" / "schedule-probe"
INSTALLER = PROBE_DIR / "install_probe.py"


def test_installer_is_current():
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_probe_installer.py"), "--check"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_installer_is_pure_ascii():
    INSTALLER.read_bytes().decode("ascii")


def test_installer_writes_sources_with_crlf(tmp_path):
    subprocess.run([sys.executable, str(INSTALLER), str(tmp_path)], check=True, capture_output=True)
    for name in ("probe.ps1", "probe.cmd"):
        written = (tmp_path / name).read_bytes()
        source = (PROBE_DIR / name).read_bytes().replace(b"\r\n", b"\n")
        assert written == source.replace(b"\n", b"\r\n"), name
        assert b"\n" not in written.replace(b"\r\n", b""), f"{name}: bare LF left"
