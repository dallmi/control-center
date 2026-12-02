"""Build the Windows command line for one job step."""
from __future__ import annotations

import os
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


def activation_command(settings: Settings) -> str | None:
    """cmd.exe command that activates the configured environment, or None
    when the installation has no activation script (see path_activation)."""
    script = activation_script(settings)
    if script is None:
        return None
    if script.name.lower() == "activate.bat":
        env_dir = str(settings.conda_python.parent)
        return f"call {quote(str(script))} {quote(env_dir)}"
    return f"call {quote(str(script))} activate {settings.conda_env}"


def build_command(step: Step, settings: Settings) -> str:
    """Full cmd.exe command line: activate the conda env, then run the step.

    Without an activation script the environment is activated through the
    process environment instead (step_env), so the command runs as is."""
    activate = activation_command(settings)
    inner = inner_command(step)
    payload = f"{activate} && {inner}" if activate else inner
    return f'cmd /c "{payload}"'


def path_activation(settings: Settings) -> list[str]:
    """The folders `conda activate` puts in front of PATH on Windows."""
    env_dir = settings.conda_python.parent
    return [str(env_dir),
            str(env_dir / "Library" / "mingw-w64" / "bin"),
            str(env_dir / "Library" / "usr" / "bin"),
            str(env_dir / "Library" / "bin"),
            str(env_dir / "Scripts"),
            str(env_dir / "bin")]


def step_env(job: Job, base: Mapping[str, str],
             settings: Settings | None = None,
             overrides: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for a step process; `overrides` (an output rule's
    setting for this run) win over the job's vars.

    When the conda installation has no activation script but the
    environment's python exists (environments stored apart from the conda
    install), activate it the way conda does: env folders first on PATH,
    CONDA_PREFIX and CONDA_DEFAULT_ENV set."""
    env = dict(base)
    if (settings is not None and activation_script(settings) is None
            and settings.conda_python.exists()):
        key = next((k for k in env if k.upper() == "PATH"), "PATH")
        prefix = os.pathsep.join(path_activation(settings))
        env[key] = prefix + (os.pathsep + env[key] if env.get(key) else "")
        env["CONDA_PREFIX"] = str(settings.conda_python.parent)
        env["CONDA_DEFAULT_ENV"] = settings.conda_env
    env.update(job.vars)
    env.update(overrides or {})
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env
