"""Build the Windows command line for one job step."""
from __future__ import annotations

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


def build_command(step: Step, settings: Settings) -> str:
    """Full cmd.exe command line: activate the conda env, then run the step."""
    conda_bat = str(settings.conda_root / "condabin" / "conda.bat")
    payload = (f"call {quote(conda_bat)} activate {settings.conda_env}"
               f" && {inner_command(step)}")
    return f'cmd /c "{payload}"'


def step_env(job: Job, base: Mapping[str, str]) -> dict[str, str]:
    """Environment for a step process."""
    env = dict(base)
    env.update(job.vars)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env
