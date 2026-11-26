"""Shared test helpers."""
from pathlib import Path


def write_config(tmp_path: Path, jobs_toml: str, settings_extra: str = "") -> Path:
    """Write a minimal valid jobs.toml with the given job blocks."""
    text = (
        "[settings]\n"
        f"projects = '{tmp_path}'\n"
        "conda_root = 'D:\\Tools\\Anaconda'\n"
        "conda_env = 'Analytics'\n"
        f"{settings_extra}\n"
        "\n"
        f"{jobs_toml}\n"
    )
    path = tmp_path / "jobs.toml"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path
