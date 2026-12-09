"""Julia toolchain requirement checks, shared across the CLI.

One place that knows "is Julia usable?" so a session, ``setup`` and
``doctor`` all agree on the same answer and the same remediation text.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from makker.julia.fetch import own_julia, use_own
from makker.julia.run import JuliaRunError, run_julia

# Floor set by the simulators, not the kernel (server.jl is stdlib-only): Mocca
# and JutulDarcy need 1.10. 1.10 is also the current Julia LTS.
MIN_JULIA_VERSION: tuple[int, int] = (1, 10)

_VERSION_RE = re.compile(r"julia version ((\d+)\.(\d+)\.(\d+)\S*)")


@dataclass(frozen=True)
class JuliaCheck:
    """Result of probing the ``julia`` executable on PATH."""

    found: bool
    path: str | None = None
    version: tuple[int, int, int] | None = None
    # As Julia prints it, so a prerelease keeps its suffix ("1.13.0-beta1"): a
    # system image is tied to the exact build.
    version_str: str | None = None
    error: str | None = None

    @property
    def version_ok(self) -> bool:
        return self.version is not None and self.version[:2] >= MIN_JULIA_VERSION

    @property
    def ok(self) -> bool:
        return self.found and self.version_ok


def min_version_str() -> str:
    return ".".join(str(n) for n in MIN_JULIA_VERSION)


@functools.cache
def check_julia() -> JuliaCheck:
    """Probe the ``julia`` to use and parse its version, once per process.

    Makker's own when ``makker setup`` fetched one, which then leads this
    process's PATH, else the one on PATH. Its own comes first so that a Julia
    installed later, or one only some front ends see on their PATH, does not
    swap the Julia a project's environment was made with.
    Never raises — failures are reported in the returned ``JuliaCheck``.
    """

    use_own()
    return _probe()


def _probe() -> JuliaCheck:
    path = shutil.which("julia")
    if path is None:
        return JuliaCheck(found=False, error="`julia` is not on PATH")

    try:
        # A timeout too: the juliaup launcher can stall for minutes on its update check.
        proc = run_julia("--version", timeout=30)
    except JuliaRunError as exc:
        return JuliaCheck(found=True, path=path, error=str(exc))

    match = _VERSION_RE.search(proc.stdout)
    if match is None:
        return JuliaCheck(
            found=True,
            path=path,
            error=f"could not parse version from `julia --version`: {proc.stdout!r}",
        )

    version = (int(match[2]), int(match[3]), int(match[4]))
    return JuliaCheck(found=True, path=path, version=version, version_str=match[1])


def depot_paths() -> list[Path]:
    """The depots Julia loads packages from, in `JULIA_DEPOT_PATH` order."""
    default = Path.home() / ".julia"
    raw = os.environ.get("JULIA_DEPOT_PATH", "")
    if not raw:
        return [default]
    # An empty entry in JULIA_DEPOT_PATH stands for the default depot list.
    return [Path(entry).expanduser() if entry else default for entry in raw.split(os.pathsep)]


def julia_on_machine() -> bool:
    """Whether there is a ``julia`` to start, by looking only: a session that
    may never run Julia does not start one to ask its version."""
    return shutil.which("julia") is not None or own_julia() is not None


def require_julia() -> JuliaCheck:
    """Like :func:`check_julia` but raises ``JuliaRequirementError`` if unusable."""

    check = check_julia()
    if not check.found:
        raise JuliaRequirementError(
            "`julia` is not on PATH. `makker setup` fetches Julia for Makker's own use."
        )
    if check.version is None:
        raise JuliaRequirementError(
            f"Julia {min_version_str()}+ is required, but `julia` ({check.path}) "
            f"did not say its version: {check.error}"
        )
    if not check.version_ok:
        raise JuliaRequirementError(
            f"Julia {min_version_str()}+ is required, but `julia` is {check.version_str}. "
            "`makker setup` fetches a newer one for Makker's own use."
        )
    return check


class JuliaRequirementError(RuntimeError):
    pass
