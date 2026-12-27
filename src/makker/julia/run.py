"""Every ``julia`` we run to completion: the version probe, ``Pkg`` steps, the env
probe and the system-image build. Each is on a list while it runs, so a process
that is told to leave can end them (:func:`stop_running`) instead of staying
until a build step is through.

The live session has a supervised launch of its own (:mod:`makker.kernel`).
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from makker.display import should_wrap_xvfb
from makker.julia.fetch import use_own
from makker.julia.precompile import julia_environment
from makker.procgroup import Tree, spawn_kwargs

# A GL context for headless Linux, where the precompile and image-build workloads
# save real GLMakie figures. The session starts its Xvfb directly instead.
_XVFB_RUN = ("xvfb-run", "-a", "-s", "-screen 0 1280x1024x24")


class JuliaRunError(RuntimeError):
    """Julia could not be started, or did not finish in time."""


_running: set[Tree] = set()


def _run(
    argv: list[str],
    *,
    capture_output: bool,
    timeout: float | None,
    heard: Callable[[str], None] | None = None,
    **popen: Any,
) -> subprocess.CompletedProcess[str]:
    """``subprocess.run``, with the process where :func:`stop_running` finds it."""
    pipe = subprocess.PIPE if capture_output else None
    errors = pipe if heard is None else subprocess.STDOUT
    # In a tree of its own, so that ending the run ends what it started: Julia
    # behind a display wrapper, the processes Julia compiles in. One of those
    # left running keeps the captured output open, and with it the thread that
    # waits here. On Windows what is left of it ends with the run.
    with subprocess.Popen(argv, stdout=pipe, stderr=errors, **spawn_kwargs(), **popen) as proc:
        tree = Tree(proc.pid)
        _running.add(tree)
        try:
            if heard is None:
                out, err = proc.communicate(timeout=timeout)
            else:
                lines = []
                for line in proc.stdout:
                    lines.append(line)
                    heard(line)
                out, err = "".join(lines), ""
                proc.wait()
        except BaseException:  # the time is up, or Ctrl-C: nobody waits for it now
            _end(tree, kill=True)
            raise
        finally:
            _running.discard(tree)
            tree.close()
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _end(tree: Tree, *, kill: bool = False) -> None:
    """End a run and what it started. Windows has no gentler end for a process
    nobody waits on than the kill it always was."""
    with contextlib.suppress(OSError):
        if kill or os.name == "nt":
            tree.kill()
        else:
            tree.ask_to_end()


def stop_running() -> None:
    """End every Julia that is being run to completion.

    For a process that was told to leave. Such a run is waited for on a thread,
    which the process cannot leave behind: without this it stays until the step
    (a build of some minutes) is through.
    """
    for tree in list(_running):
        _end(tree)


def run_julia(
    *args: str,
    project: Path | None = None,
    capture: bool = True,
    timeout: float | None = None,
    display: bool = False,
    heard: Callable[[str], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``julia [--project] --startup-file=no *args`` and wait for it.

    Never interactive (stdin is closed) and under the precompile ceiling, which
    any Julia it spawns inherits. ``capture=False`` streams the output instead, for
    steps long enough to need it. ``display`` wraps a GL workload in ``xvfb-run``
    on headless Linux. ``heard`` gets each line of the captured output as it comes,
    errors among it; such a run has no ``timeout``. A nonzero exit is returned;
    :func:`failure` words it.
    """

    executable = use_own() or shutil.which("julia")
    if executable is None:
        raise JuliaRunError("`julia` is not on PATH")
    project_flag = [f"--project={project}"] if project is not None else []
    # Captured output is read as text: no colour codes in it.
    color = ["--color=no"] if capture else []
    argv = [executable, *project_flag, "--startup-file=no", *color, *args]
    if display and should_wrap_xvfb():
        argv = [*_XVFB_RUN, *argv]
    try:
        return _run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=capture,
            # Julia writes UTF-8 whatever the system's code page is. Read as that,
            # so a path under a home folder such as C:/Users/Bjørn comes out intact.
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            heard=heard,
            env=julia_environment(),
        )
    except subprocess.TimeoutExpired as exc:
        raise JuliaRunError(f"Julia timed out after {timeout:g} seconds") from exc
    except OSError as exc:
        raise JuliaRunError(f"could not run Julia: {exc}") from exc


def failure(result: subprocess.CompletedProcess[str], what: str = "Julia") -> str:
    """``<what> failed (<how it ended>)``, then the end of the output if it was captured."""

    from makker.kernel.kernel import describe_exit

    message = f"{what} failed ({describe_exit(result.returncode)})"
    if result.stdout is None:
        return f"{message}; see output above"
    return f"{message}:\n{output_tail(result)}"


def output_tail(result: subprocess.CompletedProcess[str], lines: int = 12) -> str:
    """The last ``lines`` of a captured run's output, stdout then stderr."""

    output = (result.stdout or "") + (result.stderr or "")
    return "\n".join(output.strip().splitlines()[-lines:])
