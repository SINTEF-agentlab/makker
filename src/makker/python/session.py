"""The session's Python REPL, started the first time it is used."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from makker.kernel import OnChunk, PythonKernel, PythonKernelConfig
from makker.kernel.lazy import LazyKernel
from makker.paths import PACKAGE_ROOT
from makker.python.env import ensure_python_env, find_uv

# On the session's import path: the matplotlib backend that hands figures over.
RUNTIME_DIR = PACKAGE_ROOT / "python_runtime"


class PythonRepl(LazyKernel):
    """A Python kernel that is made, with its environment, on the first call.
    ``use`` starts it again on another interpreter."""

    def __init__(
        self,
        workspace: Path,
        *,
        env: Mapping[str, str] | None = None,
        env_remove: tuple[str, ...] = (),
        stderr_file: Path | None = None,
        figures_dir: Path | None = None,
        prepare: Callable[[Path], tuple[Path, str | None]] = ensure_python_env,
    ) -> None:
        super().__init__(workspace)
        self._env = dict(env or {})
        self._env_remove = env_remove
        self._stderr_file = stderr_file
        # Where the session's matplotlib figures land, for `take_figures`.
        # Without one, figures are drawn and shown to nobody.
        self._figures_dir = figures_dir
        self._prepare = prepare
        self.interpreter: Path | None = None  # the one it runs, once it does
        # The environment being made, until a call has taken what it returned.
        self._preparing: asyncio.Future[tuple[Path, str | None]] | None = None

    def _runs_on(self) -> Path:
        assert self.interpreter is not None
        return self.interpreter

    async def _started(self, on_chunk: OnChunk | None = None) -> PythonKernel:
        async with self._starting:
            if self._kernel is None:
                if self.chosen is not None:
                    python, note = self.chosen, None
                else:
                    python, note = await self._prepared()
                env = {"MPLBACKEND": "Agg", **self._env}
                load: tuple[Path, ...] = ()
                if self._figures_dir is not None:
                    load = (RUNTIME_DIR / "makker_session.py",)
                    self._figures_dir.mkdir(parents=True, exist_ok=True)
                    path = env.get("PYTHONPATH") or os.environ.get("PYTHONPATH")
                    env |= {
                        "MPLBACKEND": "module://makker_figures",
                        "MAKKER_FIGURES": str(self._figures_dir),
                        "PYTHONPATH": os.pathsep.join(filter(None, [str(RUNTIME_DIR), path])),
                    }
                if (Path(python).parent.parent / "pyvenv.cfg").is_file():
                    # As in an activated environment: the programs installed in
                    # it are found by name, by the code and what it starts.
                    path = env.get("PATH") or os.environ.get("PATH")
                    env |= {
                        "VIRTUAL_ENV": str(Path(python).parent.parent),
                        "PATH": os.pathsep.join(filter(None, [str(Path(python).parent), path])),
                    }
                uv = find_uv()
                if uv is not None:
                    env["JK_UV"] = uv
                kernel = PythonKernel(
                    PythonKernelConfig(
                        python_executable=str(python),
                        cwd=self._workspace,
                        env=env,
                        env_remove=self._env_remove,
                        stderr_file=self._stderr_file,
                        load=load,
                    )
                )
                await kernel.__aenter__()
                self._kernel = kernel
                self.interpreter = Path(python)
                self.env_note = note
            return self._kernel

    async def _prepared(self) -> tuple[Path, str | None]:
        """The project's interpreter, and what making its environment had to say.

        Off the event loop: making the environment can download a Python.
        Shielded: a thread is not stopped by the call that waits for it, so a
        call that is stopped leaves the making to the next one.
        """
        if self._preparing is None:
            self._preparing = asyncio.ensure_future(
                asyncio.to_thread(self._prepare, self._workspace)
            )
            # Looked at, so one that fails behind a closed session is not reported.
            self._preparing.add_done_callback(lambda f: f.cancelled() or f.exception())
        making = self._preparing
        try:
            return await asyncio.shield(making)
        finally:
            if making.done():
                self._preparing = None

    def take_figures(self) -> list[Path]:
        """The figures the session made since the last call, oldest first.

        Files the caller now owns: a figure is handed over once.
        """
        if self._figures_dir is None or not self._figures_dir.is_dir():
            return []
        return sorted(self._figures_dir.glob("*.png"))

    async def restart(self, reason: str = "it was restarted") -> None:
        await (await self._started()).restart(reason)
