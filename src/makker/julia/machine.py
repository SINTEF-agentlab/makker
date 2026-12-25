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
    """Physical RAM, or ``None`` where it cannot be read.

    Read from the OS rather than through ``psutil``, which only arrives with the
    ``eval`` extra and so is absent from an ordinary install -- exactly the
    installs this has to work on. ``sysconf`` covers Linux and macOS;
    ``GlobalMemoryStatusEx`` covers Windows, which is where the ceiling matters
    most, since it is the platform whose out-of-memory death carries no message.
    """

    if os.name == "nt":
        return _windows_installed_memory()
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (OSError, ValueError, AttributeError):
        return None


def _windows_installed_memory() -> int | None:
    """``ullTotalPhys`` from ``GlobalMemoryStatusEx``, or ``None`` if the call fails."""

    import ctypes

    class _MemoryStatusEx(ctypes.Structure):
        # The layout the API expects; only ullTotalPhys is read, but the struct
        # has to be declared whole or dwLength is wrong and the call refuses.
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    try:
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return None
        return int(status.ullTotalPhys) or None
    except Exception:
        return None
