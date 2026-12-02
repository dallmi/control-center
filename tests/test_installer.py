"""The copy-paste installer must reproduce the app sources exactly."""
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "install_control_center.py"


def _builder():
    spec = importlib.util.spec_from_file_location(
        "build_installer", ROOT / "scripts" / "build_installer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _bundled():
    return [ROOT / key for key in _builder().bundled_files()]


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
    assert b'pushd "%~dp0"\r\n' in cmd and b"cd /d" not in cmd
    assert sys.executable.encode("ascii", "replace") in cmd


def test_installer_keeps_jobs_toml_and_state(tmp_path):
    (tmp_path / "jobs.toml").write_text("mine = 1\n")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "x.json").write_text("{}")
    _install(tmp_path)
    assert (tmp_path / "jobs.toml").read_text() == "mine = 1\n"
    assert (tmp_path / "state" / "x.json").read_text() == "{}"


def test_dotfiles_are_not_bundled(tmp_path):
    (tmp_path / "control_center" / "static").mkdir(parents=True)
    (tmp_path / "control_center" / "static" / "index.html").write_text("x")
    (tmp_path / "control_center" / "static" / ".DS_Store").write_bytes(
        b"\x00\xffbinary")
    (tmp_path / "control_center" / "__pycache__").mkdir()
    (tmp_path / "control_center" / "__pycache__" / "a.pyc").write_bytes(b"\xff")
    (tmp_path / "jobs.example.toml").write_text("# example\n")
    builder = _builder()
    builder.ROOT = tmp_path
    assert list(builder.bundled_files()) == [
        "control_center/static/index.html", "jobs.example.toml"]


def _run_installer(*args):
    subprocess.run([sys.executable, str(INSTALLER), *map(str, args)],
                   check=True, capture_output=True)


def test_installer_test_flag_writes_marker(tmp_path):
    _run_installer(tmp_path / "a", "--test")
    assert (tmp_path / "a" / "TEST_INSTALL").read_text().strip()
    _run_installer("--test", tmp_path / "b")  # flag before the folder
    assert (tmp_path / "b" / "TEST_INSTALL").is_file()
    assert (tmp_path / "b" / "control_center" / "__main__.py").is_file()


def test_installer_without_flag_writes_no_marker(tmp_path):
    _install(tmp_path)
    assert not (tmp_path / "TEST_INSTALL").exists()


def test_installer_rerun_keeps_existing_marker(tmp_path):
    _run_installer(tmp_path, "--test")
    _install(tmp_path)
    assert (tmp_path / "TEST_INSTALL").is_file()


def test_binary_files_round_trip(tmp_path):
    blob = (b"\x89PNG\r\n\x1a\n" + b"\x00\r\n'''\\" + bytes(range(256)))[:300]
    src = tmp_path / "src"
    (src / "control_center" / "static" / "guide" / "img").mkdir(parents=True)
    (src / "control_center" / "static" / "index.html").write_text("x")
    png = src / "control_center" / "static" / "guide" / "img" / "shot-01-a.png"
    png.write_bytes(blob)
    (src / "control_center" / "static" / ".hidden.png").write_bytes(b"\xff")
    (src / "jobs.example.toml").write_text("# example\n")
    builder = _builder()
    builder.ROOT = src
    assert list(builder.bundled_files()) == [
        "control_center/static/index.html", "jobs.example.toml"]
    assert builder.bundled_binaries() == {
        "control_center/static/guide/img/shot-01-a.png": blob}
    rendered = builder.render()
    rendered.encode("ascii")
    assert max(len(line) for line in rendered.splitlines()
               if line.startswith('    "')) <= 76 + 6
    script = tmp_path / "install.py"
    script.write_text(rendered, encoding="ascii", newline="\n")
    out = tmp_path / "out"
    subprocess.run([sys.executable, str(script), str(out)],
                   check=True, capture_output=True)
    assert (out / "control_center/static/guide/img/shot-01-a.png"
            ).read_bytes() == blob
    assert not (out / "control_center/static/.hidden.png").exists()


def test_installer_is_ascii_and_within_budget():
    data = INSTALLER.read_bytes()
    data.decode("ascii")
    assert len(data) <= 2_621_440


def test_real_pngs_are_bundled():
    binaries = _builder().bundled_binaries()
    for png in (ROOT / "control_center" / "static").rglob("*.png"):
        assert png.relative_to(ROOT).as_posix() in binaries


def test_embedded_binary_lines_never_spell_the_brand_name():
    import base64
    import re
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    from installer_lib import embed_binary
    # bytes whose Base64 holds the brand, a T-number and a hex-looking run
    brand = "U" + "BS"
    raw = base64.b64decode("AAAA" + "/" + brand + "AAAA" + "+t100200" + "AAAA")
    raw += bytes(80)   # zero bytes are Base64 "AAAA...": a long hex-looking line
    text = embed_binary("x.png", raw)
    brand_rx = r"(^|[^A-Za-z])[Uu][Bb][Ss]|[a-z]U[Bb][Ss]([A-Z_]|$)"
    for line in text.splitlines():
        assert not re.search(brand_rx, line)
        assert not re.search(r'"[0-9a-fA-F]{40,}"', line)
        assert not re.search(r"(^|[^A-Za-z0-9])[tT][0-9]{6}([^0-9]|$)", line)
    joined = "".join(re.findall(r'"([^"]*)"', text.split("(", 1)[1]))
    assert base64.b64decode(joined) == raw
