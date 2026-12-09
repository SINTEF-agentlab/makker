"""Launch configuration for the kernels."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class LaunchConfig:
    """What every kernel process needs, whatever language it runs."""

    cwd: Path | None = None
    # Extra environment for the kernel process, merged over the inherited env.
    # Prefer setting variables here (e.g. ``DISPLAY``) over wrapping the launch in
    # a helper process, which would merge the stdout/stderr the protocol keeps on
    # separate pipes.
    env: Mapping[str, str] | None = None
    # Inherited variables to leave out, such as secrets the code has no business
    # seeing.
    env_remove: tuple[str, ...] = ()
    # Capture the process's own stderr to a file so a startup crash (a
    # package-load failure, a bad project) can be replayed in the error message.
    stderr_file: Path | None = None
    # Seconds to wait for the control handshake before declaring a startup failure.
    startup_timeout: float = 180.0


@dataclass(frozen=True)
class KernelConfig(LaunchConfig):
    """How to launch the Julia kernel process: the executable and the standard
    launch options (``julia_project``, ``sysimage``, ``threads``, ``extra_args``)."""

    julia_executable: str = "julia"
    julia_project: Path | None = None
    sysimage: Path | None = None
    threads: str | None = None  # value for `--threads` (e.g. "auto", "4")
    extra_args: tuple[str, ...] = field(default_factory=lambda: ("--startup-file=no",))
    # Julia files the session starts with: included before the first eval, and
    # again in the fresh process after a reset.
    load: tuple[Path, ...] = ()


@dataclass(frozen=True)
class PythonKernelConfig(LaunchConfig):
    """How to launch the Python kernel process.

    ``python_executable`` is the interpreter of the environment the session runs
    against. The server needs nothing installed there, so any Python works: one
    Makker made, or one the user already has.
    """

    python_executable: str = sys.executable
    extra_args: tuple[str, ...] = ()
    startup_timeout: float = 60.0
    # Python files the session starts with: run before the first eval, and again
    # in the fresh process after a restart, as Julia's `load`.
    load: tuple[Path, ...] = ()
