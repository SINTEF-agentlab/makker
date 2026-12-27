"""The project's Python environment: where it lives and how it is made.

A plain virtual environment under ``.makker/``, beside the Julia one, made with
uv the first time the session runs Python. uv brings a Python of the wanted
version if the machine has none, so the environment does not depend on the
Python Makker itself runs on.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

from makker import progress
from makker.workspace import WORKSPACE_DIRNAME, ensure_workspace_dir

PYTHON_ENV_DIRNAME = "python-env"
# The version a new environment gets: one the scientific packages all publish
# wheels for. An existing environment keeps the version it was made with.
DEFAULT_PYTHON_VERSION = "3.12"
# What a new environment starts with: what a computation and its figures nearly
# always need. Anything else is added in the REPL.
BASE_PACKAGES = ("numpy", "scipy", "matplotlib", "pandas")


class PythonEnvError(RuntimeError):
    """The project's Python environment could not be made."""


def python_env_dir(workspace: Path) -> Path:
    return workspace / WORKSPACE_DIRNAME / PYTHON_ENV_DIRNAME


def env_python(env_dir: Path) -> Path:
    """The interpreter of the virtual environment at ``env_dir``."""
    if os.name == "nt":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


def activated(env: dict[str, str], workspace: Path) -> dict[str, str]:
    """``env`` with the project's Python environment active, once it is made:
    `python`, `pip` and the programs installed in it are found first. Any Python then
    reads and writes UTF-8, as the project's session does."""
    env = {"PYTHONUTF8": "1", **env}
    env_dir = python_env_dir(workspace)
    python = env_python(env_dir)
    if not python.exists():
        return env
    path = os.pathsep.join(filter(None, [str(python.parent), env.get("PATH")]))
    return {**env, "PATH": path, "VIRTUAL_ENV": str(env_dir)}


def find_uv() -> str | None:
    return shutil.which("uv")


def _uv(uv: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run uv, each line it prints told to the REPL this is for."""
    session, said = progress.current(), []
    with (
        _quiet_mac() as env,
        subprocess.Popen(
            [uv, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env,
        ) as proc,
    ):
        for line in proc.stdout:
            said.append(line)
            if session is not None:
                session.say(line)
    return subprocess.CompletedProcess(args, proc.returncode, "".join(said), "")


@contextlib.contextmanager
def _quiet_mac() -> Iterator[dict[str, str] | None]:
    """The environment for uv. On a Mac without Apple's developer tools, a call to one
    of them has macOS offer to install them all. uv makes two: it tries ``python3``, and
    it adjusts the Python it unpacks, which can be left out (as in ``docs/install.sh``)."""
    if (
        sys.platform != "darwin"
        or not subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True).returncode
    ):
        yield None
        return
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "install_name_tool").symlink_to("/usr/bin/true")
        path = os.pathsep.join([folder, os.environ.get("PATH", "")])
        yield {**os.environ, "PATH": path, "UV_MANAGED_PYTHON": "1"}


def ensure_python_env(
    workspace: Path,
    *,
    packages: tuple[str, ...] = BASE_PACKAGES,
) -> tuple[Path, str | None]:
    """The project environment's interpreter, making the environment if needed.

    Returns the interpreter and, when this call made the environment, what to
    tell the model about it: where it is and which packages it starts with.
    Seeded with pip, so code that calls ``python -m pip`` itself works too.
    """
    from makker.file_lock import file_lock

    python = env_python(python_env_dir(workspace))
    if python.exists():
        return python, None
    uv = find_uv()
    if uv is None:
        raise PythonEnvError(
            "Python support needs uv to make the project's environment, and `uv` is "
            "not on PATH. Install it from https://docs.astral.sh/uv/ and try again."
        )
    # One maker at a time: two sessions of a project can come here together.
    with file_lock(ensure_workspace_dir(workspace) / "python-env.lock"):
        if python.exists():
            return python, None
        return python, _make(uv, python_env_dir(workspace), packages)


def _make(uv: str, env_dir: Path, packages: tuple[str, ...]) -> str:
    """Make the environment at ``env_dir``; what to tell the model about it."""
    python = env_python(env_dir)
    # A folder without its interpreter (copied from another machine, its Python
    # removed since) is no environment, and uv makes none over it.
    shutil.rmtree(env_dir, ignore_errors=True)
    progress.step("Making the Python environment")
    done = _uv(uv, "venv", "--seed", "--python", DEFAULT_PYTHON_VERSION, str(env_dir))
    if done.returncode != 0 or not python.exists():
        # uv may have left an interpreter without pip (its seed failed offline):
        # the next call would take that for an environment, and make none.
        shutil.rmtree(env_dir, ignore_errors=True)
        raise PythonEnvError(
            f"could not make the Python environment at {env_dir}:\n"
            f"{(done.stderr or done.stdout).strip()[-2000:]}"
        )
    note = f"Made this project's Python environment at {env_dir}"
    if not packages:
        return note + "."
    names = ", ".join(packages)
    progress.step("Installing Python packages")
    done = _uv(uv, "pip", "install", "--python", str(python), *packages)
    if done.returncode == 0:
        return f"{note}, with {names}."
    # The environment is there and works; the session adds what it needs itself.
    why = (done.stderr or done.stdout).strip()[-600:]
    return f"{note}. Installing {names} into it failed, so it has none of them:\n{why}"
