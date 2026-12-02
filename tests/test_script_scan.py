"""Finding the settings and written-out paths in a job's scripts."""
from control_center.config import Job, Schedule, Step
from control_center.script_scan import scan_job, step_files

DAILY = Schedule("days", "daily", None, ("08:00",))


def job(tmp_path, steps):
    return Job(id="j", name="Job", cwd=tmp_path, period="day",
               schedule=DAILY, steps=tuple(steps), pre=(), post=(), vars={},
               group=None, follow_up="", remind_from_day=None)


def step(name, cmd, cwd=None):
    return Step(name=name, cmd=cmd, cwd=cwd)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_env_name_through_module_constant(tmp_path):
    write(tmp_path / "pkg" / "build.py",
          'import os\nAGENT_DIR_ENV = "TEAM_AGENT_DIR"\n'
          "x = os.environ.get(AGENT_DIR_ENV)\n")
    write(tmp_path / "pack.ps1",
          "param([string]$Out)\n& $python -m pkg.build @args\n")
    res = scan_job(job(tmp_path, [step("Pack", "pack.ps1 -NoOpen")]))
    hows = {s.how: s for s in res.settings}
    assert "env:TEAM_AGENT_DIR" in hows
    assert hows["env:TEAM_AGENT_DIR"].folder_like
    assert hows["env:TEAM_AGENT_DIR"].file == "pkg/build.py"
    assert "option:Pack:-Out" in hows and hows["option:Pack:-Out"].line == 1
    assert hows["option:Pack:-Out"].file == "pack.ps1"


def test_env_default_literal_and_computed(tmp_path):
    write(tmp_path / "run.py",
          "import os\n"
          "a = os.environ.get('A_DIR', 'D:\\\\Out')\n"
          "b = os.getenv('B_DIR', f'{a}\\\\Out')\n"
          "c = os.environ['C_DIR']\n")
    res = scan_job(job(tmp_path, [step("Run", "run.py")]))
    hows = {s.how: s for s in res.settings}
    assert hows["env:A_DIR"].default == "D:\\Out"
    assert hows["env:B_DIR"].default is None
    assert hows["env:C_DIR"].default is None
    assert hows["env:A_DIR"].line == 2 and hows["env:C_DIR"].line == 4


def test_fstring_path_gives_folder(tmp_path):
    write(tmp_path / "run.py",
          'df.to_csv(f"Q:/Data/Reporting/daily_{c}.csv")\n'
          'x = "Q:/Data/Plain/"\n'
          'y = "Q:/Data/File.csv"\n'
          'z = "relative/a.csv"\n')
    res = scan_job(job(tmp_path, [step("Run", "run.py")]))
    got = [(p.folder, p.line, p.step) for p in res.paths]
    assert got == [("Q:\\Data\\Reporting", 1, 0), ("Q:\\Data\\Plain", 2, 0),
                   ("Q:\\Data", 3, 0)]


def test_ps1_quoted_paths(tmp_path):
    write(tmp_path / "go.ps1",
          '$a = "D:\\Tools\\Out\\$name.zip"\n$b = \'\\\\srv\\share\\Dir\'\n')
    res = scan_job(job(tmp_path, [step("Go", "go.ps1")]))
    assert [p.folder for p in res.paths] == ["D:\\Tools\\Out",
                                             "\\\\srv\\share\\Dir"]


def test_non_folder_env_names_are_not_folder_like(tmp_path):
    write(tmp_path / "run.py",
          "import os\nx = os.environ.get('TOOL_PYTHON')\n"
          "y = os.environ.get('NAME', 'D:\\\\Somewhere')\n")
    res = scan_job(job(tmp_path, [step("Run", "run.py")]))
    hows = {s.how: s for s in res.settings}
    assert not hows["env:TOOL_PYTHON"].folder_like
    assert hows["env:NAME"].folder_like  # default looks like a path


def test_argparse_folder_options_of_a_py_step(tmp_path):
    write(tmp_path / "run.py",
          "import argparse\np = argparse.ArgumentParser()\n"
          "p.add_argument('--out-dir', help='where to write')\n"
          "p.add_argument('--mode', default='a')\n"
          "p.add_argument('--where', help='Target folder')\n"
          "p.add_argument('--keep', default='D:\\\\Keep')\n")
    res = scan_job(job(tmp_path, [step("Run Step", 'run.py --mode b')]))
    hows = {s.how: s for s in res.settings}
    assert set(hows) == {"option:Run Step:--out-dir",
                         "option:Run Step:--where", "option:Run Step:--keep"}
    assert hows["option:Run Step:--out-dir"].line == 3
    assert hows["option:Run Step:--keep"].default == "D:\\Keep"
    assert hows["option:Run Step:--out-dir"].folder_like


def test_same_setting_in_several_steps_is_reported_once(tmp_path):
    write(tmp_path / "a.py", "import os\nos.environ.get('X_DIR')\n")
    write(tmp_path / "b.py", "import os\nos.environ.get('X_DIR')\n"
                             "os.environ.get('Y_DIR')\n")
    res = scan_job(job(tmp_path, [step("A", "a.py"), step("B", "b.py")]))
    steps = {s.how: s.step for s in res.settings}
    assert steps == {"env:X_DIR": 0, "env:Y_DIR": 1}
    assert [s.file for s in res.settings if s.how == "env:X_DIR"] == ["a.py"]


def test_missing_or_binary_files_are_skipped(tmp_path):
    (tmp_path / "bin.py").write_bytes(b"\x00\x01\x02 os.environ['A']")
    big = tmp_path / "big.py"
    big.write_text("import os\nos.environ.get('A_DIR')\n" + "#" * 2_000_001)
    syn = tmp_path / "bad.py"
    syn.write_text("def (:\n")
    res = scan_job(job(tmp_path, [step("M", "missing.py"),
                                  step("B", "bin.py"), step("G", "big.py"),
                                  step("S", "bad.py"), step("N", "x.exe")]))
    assert res.settings == () and res.paths == ()


def test_step_files(tmp_path):
    write(tmp_path / "pkg" / "build.py", "")
    write(tmp_path / "sub" / "tool.py", "")
    write(tmp_path / "pack.ps1",
          "& $py -m pkg.build\n& $py \"sub\\tool.py\" --x\n"
          "& $py gone.py\n& $py sub/tool.py\n")
    files = step_files(step("P", '"pack.ps1" -NoOpen'), tmp_path)
    assert [f.relative_to(tmp_path).as_posix() for f in files] == [
        "pack.ps1", "pkg/build.py", "sub/tool.py"]
    other = tmp_path / "other"
    write(other / "r.py", "")
    assert step_files(step("R", "r.py", cwd=other), tmp_path) == [other / "r.py"]
    assert step_files(step("X", "python -V"), tmp_path) == []
