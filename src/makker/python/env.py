"""The project's Python environment: where it lives and how it is made.

A plain virtual environment under ``.makker/``, beside the Julia one, made with
uv the first time the session runs Python. uv brings a Python of the wanted
version if the machine has none, so the environment does not depend on the
Python Makker itself runs on.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from makker.workspace import WORKSPACE_DIRNAME, ensure_workspace_dir

PYTHON_ENV_DIRNAME = "python-env"
# The version a new environment gets: one the scientific packages all publish
# wheels for. An existing environment keeps the version it was made with.
DEFAULT_PYTHON_VERSION = "3.12"


class PythonEnvError(RuntimeError):
    """The project's Python environment could not be made."""


def python_env_dir(workspace: Path) -> Path:
    return workspace / WORKSPACE_DIRNAME / PYTHON_ENV_DIRNAME


def env_python(env_dir: Path) -> Path:
    """The interpreter of the virtual environment at ``env_dir``."""
    if os.name == "nt":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


def find_uv() -> str | None:
    return shutil.which("uv")


def ensure_python_env(
    workspace: Path, *, version: str = DEFAULT_PYTHON_VERSION
) -> tuple[Path, bool]:
    """The project environment's interpreter, making the environment if needed.

    Returns the interpreter and whether the environment was made by this call.
    Seeded with pip, so code that calls ``python -m pip`` itself works too.
    """
    env_dir = python_env_dir(workspace)
    python = env_python(env_dir)
    if python.exists():
        return python, False
    uv = find_uv()
    if uv is None:
        raise PythonEnvError(
            "Python support needs uv to make the project's environment, and `uv` is "
            "not on PATH. Install it from https://docs.astral.sh/uv/ and try again."
        )
    ensure_workspace_dir(workspace)
    done = subprocess.run(
        [uv, "venv", "--seed", "--python", version, str(env_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
    )
    if done.returncode != 0 or not python.exists():
        raise PythonEnvError(
            f"could not make the Python environment at {env_dir}:\n"
            f"{(done.stderr or done.stdout).strip()[-2000:]}"
        )
    return python, True
