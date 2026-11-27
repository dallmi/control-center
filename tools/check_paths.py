"""Check every path the Control Center uses, as configured in jobs.toml.

Copy this file next to control-center.cmd (the folder holding jobs.toml and
the control_center package) and run it with the same interpreter:

    python check_paths.py

It prints OK / MISSING for: the conda activation script, each job's working
folder, the script each step starts, and the folders the checks look in.
Nothing is changed.
"""
import glob
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from control_center.config import ConfigError, load_config  # noqa: E402


def mark(ok):
    return "OK      " if ok else "MISSING "


def first_token(cmd):
    cmd = cmd.strip()
    if cmd.startswith('"'):
        end = cmd.find('"', 1)
        return cmd[1:end] if end > 0 else cmd[1:]
    return cmd.split()[0] if cmd else ""


def script_of(cmd):
    """The file a step starts: the .ps1/.py itself, or the script after 'python'."""
    tok = first_token(cmd)
    if tok.lower() in ("python", "python.exe", "py"):
        rest = cmd.strip()[len(tok):].strip()
        return first_token(rest) if rest else None
    if tok.lower().endswith((".ps1", ".py", ".cmd", ".bat")):
        return tok
    return None


def folder_of(target):
    """The fixed (non-wildcard) folder part of a glob or path."""
    parts = target.replace("/", "\\").split("\\")
    fixed = []
    for p in parts[:-1]:
        if any(c in p for c in "*?["):
            break
        fixed.append(p)
    return "\\".join(fixed) if fixed else None


SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
             "data", "output", "pictures", "checkpoints", "logs"}
_found_cache = {}


def find_in_projects(projects, name, max_depth=4, max_hits=5):
    """Where a missing script really is: search the projects folder by file name."""
    key = name.lower()
    if key in _found_cache:
        return _found_cache[key]
    hits = []
    root = Path(projects)
    if root.is_dir():
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            depth = len(Path(dirpath).parts) - base_depth
            dirnames[:] = [d for d in dirnames
                           if d.lower() not in SKIP_DIRS and not d.startswith(".")
                           and depth < max_depth]
            for f in filenames:
                if f.lower() == key:
                    hits.append(Path(dirpath) / f)
                    if len(hits) >= max_hits:
                        break
            if len(hits) >= max_hits:
                break
    _found_cache[key] = hits
    return hits


def main():
    toml = HERE / "jobs.toml"
    print("jobs.toml:", toml)
    try:
        cfg = load_config(toml)
    except ConfigError as e:
        print("CONFIG ERROR:", e)
        return 1
    if cfg.ui_error:
        print("JOBS.UI.TOML ERROR:", cfg.ui_error)
    s = cfg.settings
    try:
        from control_center.commands import activation_script
        act = activation_script(s)
    except ImportError:  # an older installed version without the fallback
        act = Path(s.conda_root) / "condabin" / "conda.bat"
        act = act if act.exists() else None
    print()
    print("Settings")
    if act is not None:
        print(" ", mark(True), "conda activate  ", act)
    elif Path(s.conda_python).exists():
        print(" ", mark(True), "conda activate  ",
              "no activation script - the env is activated via PATH (fine)")
    else:
        print(" ", mark(False), "conda activate  ",
              "no activation script and no env python - check conda_root/conda_env")
    print(" ", mark(Path(s.conda_python).exists()), "conda python    ", s.conda_python)
    print(" ", mark(bool(s.onedrive) and Path(s.onedrive).exists()), "OneDrive        ", s.onedrive or "(not set)")
    for job in cfg.jobs:
        print()
        print("Job", job.id, "-", job.name)
        cwd = Path(job.cwd)
        print(" ", mark(cwd.is_dir()), "folder          ", cwd)
        for i, step in enumerate(job.steps, 1):
            script = script_of(step.cmd)
            if script is None:
                print("  (no file)  step", i, step.name, "-", step.cmd)
                continue
            step_cwd = Path(step.cwd) if getattr(step, "cwd", None) else cwd
            p = Path(script) if os.path.isabs(script) else step_cwd / script
            print(" ", mark(p.exists()), "step %d %-9s" % (i, step.name[:9]), p)
            if not p.exists():
                name = script.replace("/", "\\").split("\\")[-1]
                hits = find_in_projects(s.projects, name)
                if hits:
                    for h in hits:
                        print("           found here:     ", h)
                else:
                    print("           not found anywhere under", s.projects,
                          "(searched 4 folder levels)")
        for chk in list(job.pre) + list(job.post):
            if chk.check == "http_reachable":
                continue
            target = chk.target
            full = target if os.path.isabs(target) else str(cwd / target)
            folder = folder_of(full)
            if folder:
                n = len(glob.glob(full))
                print(" ", mark(Path(folder).is_dir()), "%-16s" % chk.check, folder, "(%d match)" % n)
    print()
    print("Fix every MISSING line in jobs.toml (cwd, steps) or in [settings].")
    print("For a step found elsewhere: set the job's cwd to the folder the step")
    print("paths are relative to (usually the folder above 'scripts' or the one")
    print("holding the .ps1 files).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
