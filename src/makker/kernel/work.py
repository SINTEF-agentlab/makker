"""Whether a kernel's process is at work: how long ago it last computed or said something."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable

import psutil

# How often the processor time is read, and the share of one core under which a process
# does nothing that counts: a loop that sleeps between looks stays below it.
_LOOK_S = 2.0
_BUSY_SHARE = 0.05


def _cpu_seconds(pid: int) -> float:
    """The processor time that ``pid`` and what it started, as far as it runs, have used."""
    used = 0.0
    with contextlib.suppress(psutil.Error):
        head = psutil.Process(pid)
        for process in (head, *head.children(recursive=True)):
            with contextlib.suppress(psutil.Error):
                used += sum(process.cpu_times()[:2])
    return used


class WorkWatch:
    """Follows a process while an eval runs in it. ``quiet_for`` is how many seconds it
    has computed nothing and printed nothing: it waits for something, or is stuck."""

    def __init__(self, pid: Callable[[], int | None]) -> None:
        self._pid = pid  # the process may be replaced while it is watched
        self._heard = 0.0
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self.heard()
        self._task = asyncio.create_task(self._look())

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def heard(self) -> None:
        """The process gave a sign of work."""
        self._heard = time.monotonic()

    def quiet_for(self) -> float:
        return time.monotonic() - self._heard if self._task is not None else 0.0

    async def _look(self) -> None:
        before: tuple[int, float, float] | None = None
        while True:
            if (pid := self._pid()) is None:
                before = None
                self.heard()  # it starts, or has ended: nothing to go by
            else:
                used, now = await asyncio.to_thread(_cpu_seconds, pid), time.monotonic()
                # Less than before: a process it had started has ended.
                worked = before is None or before[0] != pid
                if worked or abs(used - before[1]) > _BUSY_SHARE * (now - before[2]):
                    self.heard()
                before = (pid, used, now)
            await asyncio.sleep(_LOOK_S)
