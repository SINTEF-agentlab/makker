"""How many packages Julia may precompile at once here.

Julia sizes this from the core count alone (``base/precompilation.jl``):
``CPU_THREADS/2 + 1`` on Windows, ``CPU_THREADS + 1`` elsewhere, capped at 16. A
worker precompiling a package of the Makie/Jutul class peaks at gigabytes, so on
a many-core machine with ordinary memory that default oversubscribes RAM several
times over, and a machine that runs out while precompiling does not report an
error: it dies with a native fault (``0xC0000005`` on Windows, ``SIGKILL`` under
the Linux OOM killer) that says nothing about the cause.

One module because two places precompile a whole environment and both can be the
one that dies: ``simulators.env_setup`` when a workspace is prepared, and
``sysimage_build`` before an image is baked. The second is the worse of the two
(see :func:`makker.sysimage_build._precompile_for_the_build`), but nothing
about the policy differs between them.
"""

from __future__ import annotations

import os

from makker.julia import machine
from makker.julia.threads import resolve_compute_threads

# Julia's own knob. Set for every Julia we run that might precompile, and
# inherited by any Julia those in turn spawn -- which is the point, since
# PackageCompiler runs its own precompile from inside ``create_sysimage``.
PRECOMPILE_TASKS_ENV_VAR = "JULIA_NUM_PRECOMPILE_TASKS"

# What one worker peaks at for a package of the Makie/Jutul class. Deliberately
# generous: guessing high costs a slower precompile, guessing low costs the
# machine, with no error to explain it.
GIB_PER_PRECOMPILE_TASK = 4

# Julia caps its own default here, so neither do we go above it.
JULIA_MAX_PRECOMPILE_TASKS = 16

# Julia keeps this many caches of a package in a depot (10 unless set) and drops
# the one used longest ago to make another. Each project's environment and each
# plugin's own resolves its packages apart, with caches of its own for Makie and
# the like: with more of them in use than that, a session's start compiled
# minutes over, unasked, for caches the others had pushed out.
CACHE_FILES_ENV_VAR = "JULIA_MAX_NUM_PRECOMPILE_FILES"
CACHE_FILES = 30

# What Julia takes for the machine's core count (``Sys.CPU_THREADS``).
CPU_THREADS_ENV_VAR = "JULIA_CPU_THREADS"

# How OpenMP tells which of its threads runs, for HYPRE, which solves on several. On
# macOS it goes by the address of the stack, and each Julia task has a stack of its own:
# a solve in another task than the one before (a button's, a web page's) then waited in
# HYPRE for ever, with all of Julia. 2 keeps it with the thread itself.
OPENMP_THREADS_ENV_VAR = "KMP_GTID_MODE"

# How many threads a session computes with. Julia compiles packages on one thread, and
# a warm-up package compiles code for the number a session has.
COMPUTE_THREADS_ENV_VAR = "MAKKER_COMPUTE_THREADS"


def precompile_task_limit() -> int | None:
    """The ceiling for this machine, judged by memory rather than by cores.

    A ceiling, never a floor: Julia's own default wins where it is already lower,
    so memory to spare never adds parallelism. ``None`` where the memory cannot be
    read, which leaves Julia's default alone rather than guessing at it blind.
    """

    total = machine.memory()
    if total is None:
        return None
    by_memory = int(total // (GIB_PER_PRECOMPILE_TASK * 2**30))
    return max(1, min(by_memory, julia_default_precompile_tasks()))


def julia_defaults() -> dict[str, str]:
    """What every Julia Makker starts is given: the ceiling, room for the caches
    of its environments, and how many cores there are where Makker has a share
    of the machine, which is the number Julia sizes its worker processes by. And
    how many threads a session has, for the warm-up packages, and how OpenMP
    knows its own.

    An operator who has set a variable keeps their value: these are defaults for
    machines nobody has tuned, not a policy that overrides one who has.
    """

    defaults = {
        CACHE_FILES_ENV_VAR: str(CACHE_FILES),
        COMPUTE_THREADS_ENV_VAR: str(resolve_compute_threads()),
        OPENMP_THREADS_ENV_VAR: "2",
    }
    limit = precompile_task_limit()
    if limit is not None:
        defaults[PRECOMPILE_TASKS_ENV_VAR] = str(limit)
    if (cpus := machine.cpus()) < (os.cpu_count() or 1):
        defaults[CPU_THREADS_ENV_VAR] = str(cpus)
    return {name: value for name, value in defaults.items() if name not in os.environ}


def julia_environment() -> dict[str, str]:
    """This process's environment with the defaults applied, for a Julia subprocess."""

    return {**os.environ, **julia_defaults()}


def julia_default_precompile_tasks() -> int:
    """Julia's own default, mirrored from ``base/precompilation.jl``."""

    cpus = machine.cpus()
    default = cpus // 2 + 1 if os.name == "nt" else cpus + 1
    return min(default, JULIA_MAX_PRECOMPILE_TASKS)
