"""The Julia REPL that is made on its first call, or behind an open session."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from makker.julia.prepared import Made, apart, project_env
from makker.kernel.lazy import LazyKernel
from makker.kernel.result import OnChunk, OutputChunk


class JuliaRepl(LazyKernel):
    """A Julia kernel that is made, with the project's environment, on the first call:
    no environment in the folder and no process before. Every attribute of the
    kernel is the REPL's once there is a kernel.

    ``begin`` makes them ahead, behind a session that is open. ``building``
    says what a call that arrives before they are made is waiting for, when
    that is long: packages that are compiled first.

    ``use`` starts it again on another environment: a plugin's own, or any
    folder. The project's is made all the same, and is where Makker's own
    packages are found from a folder that does not have them.
    """

    def __init__(
        self,
        workspace: Path,
        *,
        start: Callable[[Path], Awaitable[Any]],
        prepare: Callable[[Path], Made] = project_env,
        building: Callable[[], str | None] = lambda: None,
        figures_dir: Path | None = None,
    ) -> None:
        super().__init__(workspace, figures_dir=figures_dir)
        self._start = start  # a running kernel on the project it is given
        self._prepare = prepare
        self._building = building
        self._failed: Exception | None = None  # how ``begin`` ended, for the first call
        self._preparing: asyncio.Future[Made] | None = None
        # The environment asked for: ``None`` the project's, a name a plugin's
        # own, else a folder.
        self.chosen: str | Path | None = None
        self.made: Made | None = None  # the project's, once it is made
        self.env_dir: Path | None = None  # the folder Julia runs on

    def _runs_on(self) -> Path:
        assert self.env_dir is not None
        return self.env_dir

    def waits_for(self) -> str | None:
        """What a call made now waits for before Julia runs: packages being
        compiled, in the words for whoever waits. ``None`` when Julia is up, or
        starts without a build."""
        return None if self._kernel is not None else self._building()

    def begin(self) -> asyncio.Task[None]:
        """Make the environment and start Julia now, in the background. A
        failure is the first call's to report; the call after it tries again."""

        async def run() -> None:
            try:
                await self._started()
            except Exception as exc:
                self._failed = exc

        return asyncio.create_task(run(), name="julia-start")

    async def _started(self, on_chunk: OnChunk | None = None) -> Any:
        if on_chunk is not None:
            with contextlib.suppress(Exception):
                if said := self.waits_for():
                    on_chunk(OutputChunk(f"{said}\n", "stdout"))
        async with self._starting:
            if self._failed is not None:
                failed, self._failed = self._failed, None
                raise failed
            if self._kernel is None:
                # Off the event loop: on a machine where the packages are not
                # prepared yet, this is where they are compiled. Shielded: a
                # thread is not stopped by the call that waits for it.
                self._preparing = asyncio.ensure_future(
                    asyncio.to_thread(self._prepare, self._workspace)
                )
                # Looked at, so one that fails behind a closed session is not reported.
                self._preparing.add_done_callback(lambda f: f.cancelled() or f.exception())
                made = self.made = await asyncio.shield(self._preparing)
                self.env_note = made.note
                where = self._where(made)
                self._kernel = await self._start(where)
                self.env_dir = where  # once Julia runs on it: jobs follow
            return self._kernel

    def _where(self, made: Made) -> Path:
        chosen = self.chosen
        if chosen is None:
            return made.path
        if isinstance(chosen, str):
            own = self.environments()
            if chosen not in own:
                raise ValueError(f"this project has no Julia environment named {chosen!r}")
            return own[chosen]
        return chosen

    def environments(self) -> dict[str, Path]:
        """The environments of the project's plugins that have one of their
        own, by plugin name."""
        return {**apart(self._workspace), **(self.made.apart if self.made else {})}

    async def settled(self) -> None:
        """Wait for a start that is under way, however it ends: what Julia has
        loaded is known only once it runs."""
        async with self._starting:
            pass

    @property
    def preparing(self) -> bool:
        """Whether the environment is being made now, also after ``aclose``:
        what is compiled for the machine is kept for the next session."""
        return self._preparing is not None and not self._preparing.done()

    async def prepared(self) -> None:
        """Wait for an environment that is being made; however that ends."""
        if self._preparing is not None:
            await asyncio.wait([self._preparing])

    async def restart(self, reason: str = "it was restarted") -> None:
        if self._kernel is not None:  # nothing runs yet, so nothing to restart
            await self._kernel.restart(reason)

    def __getattr__(self, name: str) -> Any:
        kernel = self.__dict__.get("_kernel")
        if kernel is None:
            raise AttributeError(name)
        return getattr(kernel, name)
