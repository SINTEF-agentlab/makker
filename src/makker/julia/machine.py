"""How much of this machine Makker's own processes may use.

On a cluster node or in a container that is less than the hardware: Slurm gives a
job some of the cores and the memory, a container has limits of its own. Sized
from the hardware there, Julia crowds the few cores it has with threads, and dies
of memory it was never given.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import psutil

# Linux's control groups: the ones this process is in, and where their limits are.
_OWN_GROUPS = Path("/proc/self/cgroup")
_GROUPS = Path("/sys/fs/cgroup")


def cpus() -> int:
    """The logical cores this process may use."""
    affinity = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else ()
    limits = [len(affinity) or os.cpu_count(), _slurm("SLURM_CPUS_ON_NODE")]
    for quota, period in (text.split() for text in _group_limits("cpu", "cpu.max")):
        if quota.isdigit():
            limits.append(-(-int(quota) // int(period)))
    return min((n for n in limits if n), default=1)


def memory() -> int | None:
    """The bytes of memory this process may use, or ``None`` where that cannot be read."""
    per_cpu = _slurm("SLURM_MEM_PER_CPU")
    megabytes = _slurm("SLURM_MEM_PER_NODE") or (per_cpu and per_cpu * cpus())
    limits = [_installed_memory(), megabytes and megabytes * 2**20]
    limits += [
        int(text)
        for text in _group_limits("memory", "memory.max", "memory.limit_in_bytes")
        if text.isdigit()
    ]
    return min((n for n in limits if n), default=None)


def _slurm(variable: str) -> int | None:
    value = os.environ.get(variable, "")
    return int(value) if value.isdigit() else None


def _group_limits(controller: str, *files: str) -> list[str]:
    """What the control groups around this process say in ``files``, in either
    version of them: its own group, and each that one is in."""
    try:
        own = _OWN_GROUPS.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = []
    for line in own:
        _, controllers, path = line.split(":", 2)
        if controllers and controller not in controllers.split(","):
            continue
        root = _GROUPS / controller if controllers else _GROUPS
        group = root / path.strip("/")
        for folder in (group, *group.parents):
            if not folder.is_relative_to(root):
                break
            for file in files:
                with contextlib.suppress(OSError):
                    found.append((folder / file).read_text(encoding="utf-8").strip())
    return found


def _installed_memory() -> int | None:
    with contextlib.suppress(Exception):  # costs the ceiling, never the build
        return psutil.virtual_memory().total
    return None
