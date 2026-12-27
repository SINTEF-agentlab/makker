"""What a REPL is at while it gets ready: its environment is made, its packages
are installed and compiled, it starts and loads them.

That can take minutes, in processes no terminal shows. Each REPL has a
:class:`Progress`, and each time it gets ready is a :class:`Setup`, which the front
ends show. The work is done far from the REPL, on threads: there, :func:`step` and
:func:`current` reach the one it is for.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

# Of a log, what the trace keeps: its end.
_KEPT_LINES = 1000
# So many are named when no more are left of a step: one can take many minutes.
_NAMED = 2

_current: ContextVar[Progress | None] = ContextVar("repl_progress", default=None)


def current() -> Progress | None:
    """The progress what runs here is part of, or ``None``."""
    return _current.get()


def step(name: str) -> None:
    """Begin a step of the progress what runs here is part of, if of any."""
    if (progress := current()) is not None:
        progress.step(name)


def aside(work: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
    """``work`` off the event loop, for what can take minutes. To be waited for shielded:
    a thread is not stopped by the call that waits for it, so what it reports is followed
    until it ends."""
    here = current()

    def run() -> Any:
        with here.follow() if here is not None else contextlib.nullcontext():
            return work(*args)

    doing = asyncio.ensure_future(asyncio.to_thread(run))
    # Looked at, so one that fails behind a closed session is not reported.
    doing.add_done_callback(lambda f: f.cancelled() or f.exception())
    return doing


@dataclass(eq=False)
class Setup:
    """One time a REPL got ready, from its first step."""

    began: float = field(default_factory=time.time)  # on the system's clock
    step: str = ""
    total: int = 0  # what the step has to come through, such as packages; 0: not counted
    left: list[str] = field(default_factory=list)  # those it has not, by name
    log: list[str] = field(default_factory=list)  # each step, and what was said in it
    status: str = "running"  # then "done", "error" or "stopped", as a call's
    took: float | None = None  # seconds, once it has ended

    @property
    def done(self) -> int:
        return self.total - len(self.left)

    def now(self) -> str:
        """Its step, with the last of what is left by name."""
        few = 0 < len(self.left) <= _NAMED
        return f"{self.step}: {', '.join(self.left)}" if few else self.step

    def at(self) -> str:
        """Its step, with how far that has come."""
        return f"{self.now()}, {self.done} of {self.total}" if self.total else self.step

    def payload(self) -> dict[str, Any]:
        """It as the trace has it, once it has ended (``recorded``)."""
        log = "\n".join(self.log[-_KEPT_LINES:])
        return {"began": self.began, "took": self.took, "status": self.status, "log": log}

    @classmethod
    def recorded(cls, payload: Mapping[str, Any]) -> Setup:
        """One read back from the trace."""
        known = {key: payload[key] for key in ("began", "took", "status") if key in payload}
        return cls(**known, log=str(payload.get("log") or "").splitlines())


class Progress:
    """A REPL's getting ready, now and again. Any thread may report to it."""

    def __init__(self) -> None:
        self.setup: Setup | None = None  # the one under way
        # Told on the event loop of each change of a setup, and once, with ``True``,
        # that it has ended.
        self.on_change: Callable[[Setup, bool], None] | None = None
        self._following = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.RLock()

    @contextmanager
    def follow(self) -> Iterator[None]:
        """Report what runs inside here, as one setup with whatever overlaps it. It
        ends with the last of them, as that one does. Within what another progress
        follows (Julia restarts as a plugin is added) it is part of that."""
        outer = _current.get()
        if outer is not None and outer is not self and outer._following:
            with outer.follow():
                yield
            return
        with contextlib.suppress(RuntimeError):  # on a thread: the loop is known
            self._loop = asyncio.get_running_loop()
        token = _current.set(self)
        with self._lock:
            self._following += 1
        status, why = "stopped", ""
        try:
            yield
            status = "done"
        except Exception as exc:
            status, why = "error", str(exc)
            raise
        finally:
            _current.reset(token)
            self._leave(status, why)

    def _leave(self, status: str, why: str) -> None:
        with self._lock:
            self._following -= 1
            if self._following or (setup := self.setup) is None:
                return
            self.setup = None
            # What a program printed as it failed is in the log already: the line above.
            setup.log += why.splitlines()[:1]
            setup.status, setup.took = status, time.time() - setup.began
            self._tell(setup, True)

    def step(self, name: str, parts: Sequence[str] = ()) -> None:
        """Begin a step, with the ``parts`` to count in it."""
        with self._lock:
            if not self._following:  # a thread that outlived what it was for
                return
            setup = self.setup = self.setup or Setup()
            if setup.step != name:
                setup.step, setup.total, setup.left = name, len(parts), list(parts)
                setup.log.append(name)
                self._tell(setup)

    def say(self, line: str, *, through: str = "") -> None:
        """Add a line of output. ``through`` is the part it says is done."""
        with self._lock:
            if (setup := self.setup) is not None:
                if through in setup.left:
                    setup.left.remove(through)
                setup.log.append(line.rstrip())
                self._tell(setup)

    def _tell(self, setup: Setup, over: bool = False) -> None:
        if self.on_change is not None and self._loop is not None:
            with contextlib.suppress(RuntimeError):  # a loop that has closed
                self._loop.call_soon_threadsafe(self.on_change, setup, over)
