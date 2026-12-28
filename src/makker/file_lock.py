"""A lock file that processes and threads wait for."""

from __future__ import annotations

import errno
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from makker import progress

# The locks each thread holds, so that taking one again goes on at once.
_held = threading.local()

# What a REPL that gets ready is at while it waits for one.
_WAITING = "Waiting for another session"


@contextmanager
def file_lock(path: Path, waiting: str = _WAITING):
    """Hold ``path`` as a lock, waiting for whoever has it, in this process or
    another, which a REPL that gets ready calls ``waiting``. A thread that holds it
    already goes on."""
    held: set[Path] = _held.__dict__.setdefault("paths", set())
    if path.resolve() in held:
        yield
        return
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno != errno.EACCES:
                        raise
                    progress.step(waiting)
                    time.sleep(0.2)
        else:
            import fcntl

            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                progress.step(waiting)
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        held.add(path.resolve())
        try:
            yield
        finally:
            held.discard(path.resolve())
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
