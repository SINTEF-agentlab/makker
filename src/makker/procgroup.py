"""A process and everything it starts, as one thing to ask to end and to end.

A job's command, a REPL's kernel and a one-shot ``julia`` all start programs of
their own: a simulator, the processes Julia compiles in, the workers of a pool,
something put in the background. Stopping the process has to reach those too, and
they have to be counted when deciding whether it is still at work.

POSIX: the process leads a session of its own (``start_new_session``), and the
group outlives its leader, so ``killpg`` reaches whatever is left of it.

Windows has no such group: ``taskkill /T`` follows parent links, which break as
soon as a parent ends, so a program a command left running (``start /b …``) was
out of reach. There the process gets a new process group (what lets
``CTRL_BREAK_EVENT`` reach it without reaching us) and a Job Object, which every
process it starts joins and cannot leave. The job ends all of them at once, says
how many still run, and, as it is made with ``KILL_ON_JOB_CLOSE``, ends them when
its owner goes, however that happens.

The process joins its job just after it starts, so a program it starts in the
first instant could escape the job; that is the old behaviour, for that program
only. Standard library only: the job runner imports it.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from typing import Any

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _Accounting(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_longlong),
            ("TotalKernelTime", ctypes.c_longlong),
            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    _k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPDWORD,
    ]
    _k32.QueryInformationJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateJobObject.restype = wintypes.BOOL
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    _BASIC_ACCOUNTING = 1  # JobObjectBasicAccountingInformation
    _EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
    _KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001


def spawn_kwargs(*, window: bool = True) -> dict[str, Any]:
    """The ``Popen`` (or ``create_subprocess_exec``) arguments that start a
    process as the head of a group of its own. ``window=False`` keeps a console
    program from opening a window of its own on Windows."""
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        if not window:
            flags |= subprocess.CREATE_NO_WINDOW
        return {"creationflags": flags}
    return {"start_new_session": True}


class Tree:
    """A process started with :func:`spawn_kwargs`, and what it starts.

    Make one right after the process starts. On Windows it holds the process's
    Job Object, which ends the tree when the ``Tree`` is closed or its owner
    goes; :meth:`close` it once nothing of it is left to wait for.
    """

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._job: int | None = None
        if os.name == "nt":
            self._job = _contain(pid)

    def left(self) -> bool:
        """Whether anything of the tree still runs, its head or what it started,
        even after the head has ended."""
        if os.name == "nt":
            if self._job is None:
                return _alive(self.pid)
            info = _Accounting()
            ok = _k32.QueryInformationJobObject(
                self._job, _BASIC_ACCOUNTING, ctypes.byref(info), ctypes.sizeof(info), None
            )
            return bool(ok) and info.ActiveProcesses > 0
        try:
            os.killpg(self.pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True  # a member that may not be signalled still holds the group
        return True

    def ask_to_end(self) -> None:
        """Ask the tree to end: SIGTERM to the group, or CTRL_BREAK to the
        process group on Windows (a console program ends at it, as at Ctrl-C)."""
        with contextlib.suppress(OSError, ValueError):
            if os.name == "nt":
                os.kill(self.pid, signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(self.pid, signal.SIGTERM)

    def kill(self) -> None:
        """End everything of the tree that still runs, at once."""
        if os.name != "nt":
            with contextlib.suppress(OSError):
                os.killpg(self.pid, signal.SIGKILL)
            return
        if self._job is not None and _k32.TerminateJobObject(self._job, 1):
            return
        # No job (it could not be made): the tree as far as Windows still knows it.
        kill_known(self.pid)

    def close(self) -> None:
        """Let go of the job. On Windows this ends whatever of the tree still runs."""
        if self._job is not None:
            job, self._job = self._job, None
            _k32.CloseHandle(job)

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()


def kill_known(pid: int) -> None:
    """End ``pid`` and what it started, as far as Windows still knows it (Windows)."""
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )


def _contain(pid: int) -> int | None:
    """A Job Object that ends its processes when closed, with ``pid`` in it;
    ``None`` when Windows would not make or fill one."""
    job = _k32.CreateJobObjectW(None, None)
    if not job:
        return None
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
    process = _k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
    try:
        if (
            process
            and _k32.SetInformationJobObject(
                job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
            )
            and _k32.AssignProcessToJobObject(job, process)
        ):
            return job
    finally:
        if process:
            _k32.CloseHandle(process)
    _k32.CloseHandle(job)
    return None


def _alive(pid: int) -> bool:
    """Whether ``pid`` still runs (Windows, where there is no job to ask)."""
    synchronize = 0x00100000
    handle = _k32.OpenProcess(synchronize, False, pid)
    if not handle:
        return False
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) != 0  # not signalled
    finally:
        _k32.CloseHandle(handle)
