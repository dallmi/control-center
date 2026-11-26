"""Build the Windows command line for one job step."""
from __future__ import annotations

from pathlib import Path
from typing import Mapping

from control_center.config import Job, Settings, Step

_SPECIAL = (" ", "(", ")", "&", "^")


def quote(arg: str) -> str:
    """Wrap in double quotes when cmd would otherwise misread the text."""
    if any(ch in arg for ch in _SPECIAL):
        return f'"{arg}"'
    return arg


def _split_first(cmd: str) -> tuple[str, str]:
    """Return (first token, rest verbatim). A leading quoted token is honoured."""
    cmd = cmd.strip()
    if cmd.startswith('"'):
        end = cmd.find('"', 1)
        if end != -1:
            return cmd[1:end], cmd[end + 1:]
    parts = cmd.split(None, 1)
    if not parts:
        return "", ""
    return parts[0], cmd[len(parts[0]):]


def inner_command(step: Step) -> str:
    """Map a step command to the command run inside the activated env."""
    first, rest = _split_first(step.cmd)
    lowered = first.lower()
    if lowered.endswith(".ps1"):
        return ("powershell -NoProfile -ExecutionPolicy Bypass -File "
                f"{quote(first)}{rest}")
    if lowered.endswith(".py"):
        return f"python {quote(first)}{rest}"
    return step.cmd


def activation_script(settings: Settings) -> Path | None:
    """The conda activation script this installation has, or None.

    Newer installs ship condabin\\conda.bat; older and some managed installs
    only have Scripts\\activate.bat (what the Anaconda Prompt itself calls)
    or Library\\bin\\conda.bat. The first that exists wins."""
    root = settings.conda_root
    for candidate in (root / "condabin" / "conda.bat",
                      root / "Scripts" / "activate.bat",
                      root / "Library" / "bin" / "conda.bat"):
        if candidate.exists():
            return candidate
    return None


def activation_command(settings: Settings) -> str:
    """cmd.exe command that activates the configured environment."""
    script = activation_script(settings)
    if script is not None and script.name.lower() == "activate.bat":
        env_dir = str(settings.conda_python.parent)
        return f"call {quote(str(script))} {quote(env_dir)}"
    # conda.bat (condabin or Library\bin); when nothing exists, keep the
    # condabin path so the failure names the expected location.
    bat = script if script is not None else settings.conda_root / "condabin" / "conda.bat"
    return f"call {quote(str(bat))} activate {settings.conda_env}"


def build_command(step: Step, settings: Settings) -> str:
    """Full cmd.exe command line: activate the conda env, then run the step."""
    payload = f"{activation_command(settings)} && {inner_command(step)}"
    return f'cmd /c "{payload}"'


def step_env(job: Job, base: Mapping[str, str]) -> dict[str, str]:
    """Environment for a step process."""
    env = dict(base)
    env.update(job.vars)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env
