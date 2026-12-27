"""A kernel that is started on its first call."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from makker.progress import Progress

from .result import EvalResult, OnChunk


class LazyKernel:
    """A kernel that is made, with what it runs on, on the first call: a
    session that never runs the language pays nothing for being able to. The
    interface is the kernel's (``eval``, ``reset``, ``restart``), and ``use``
    starts it again on another choice (``chosen``)."""

    def __init__(self, workspace: Path, *, figures_dir: Path | None = None) -> None:
        self._workspace = workspace
        # Where the figures its code shows land, for ``take_figures``. Without
        # one, they are shown to nobody.
        self.figures_dir = figures_dir
        self._kernel: Any = None
        self._starting = asyncio.Lock()
        self.chosen: Any = None  # what to run on; None: the project's
        # What the call that made the environment has to say, read once by
        # whoever reports it.
        self.env_note: str | None = None
        # Told each time what the REPL held is gone while the session goes on,
        # whoever or whatever started it again. Set before the first call.
        self.on_fresh: Callable[[], None] | None = None
        self.progress = Progress()  # what the making and the start are at

    @property
    def kernel(self) -> Any:
        """The running kernel, or ``None`` before the first call."""
        return self._kernel

    def quiet_for(self) -> float:
        """See ``Kernel.quiet_for``; 0 while it starts."""
        return self._kernel.quiet_for() if self._kernel is not None else 0.0

    async def _started(self, on_chunk: OnChunk | None = None) -> Any:
        raise NotImplementedError

    def _runs(self, kernel: Any) -> None:
        """Take ``kernel`` as the running one."""
        self._kernel = kernel
        if (on_fresh := self.on_fresh) is not None:
            kernel.on_restart(lambda _restart: on_fresh())

    def _runs_on(self) -> Path:
        """What a started kernel runs on, for ``use`` to return."""
        raise NotImplementedError

    async def use(self, choice: Any) -> Path:
        """Start again on ``choice`` (``None``: the project's). What the kernel
        held is lost. Where it cannot be started on it, it is left on the one it
        was on, for the next call to start. What it runs on."""
        held = self._kernel is not None
        await self.aclose()
        if held and self.on_fresh is not None:
            self.on_fresh()
        before, self.chosen = self.chosen, choice
        try:
            await self._started()
        except BaseException:
            self.chosen = before
            raise
        return self._runs_on()

    async def eval(self, code: str, on_chunk: OnChunk | None = None) -> EvalResult:
        return await (await self._started(on_chunk)).eval(code, on_chunk)

    async def reset(self) -> EvalResult:
        return await (await self._started()).reset()

    def take_figures(self) -> list[Path]:
        """The figures its code made since the last call, oldest first.

        Files the caller now owns: a figure is handed over once.
        """
        if self.figures_dir is None or not self.figures_dir.is_dir():
            return []
        return sorted(self.figures_dir.glob("*.png"))

    async def aclose(self) -> None:
        async with self._starting:
            kernel, self._kernel = self._kernel, None
        if kernel is not None:
            await kernel.__aexit__(None, None, None)
