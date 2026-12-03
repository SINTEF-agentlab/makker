"""The session's Python REPL, started the first time it is used."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from pathlib import Path

from makker.juliakernel import EvalResult, OnChunk, PythonKernel, PythonKernelConfig
from makker.python.env import ensure_python_env, find_uv


class PythonRepl:
    """A Python kernel that is made, with its environment, on the first call.

    A session that never runs Python pays nothing for being able to. The
    interface is the kernel's (``eval``, ``reset``, ``restart``).
    """

    def __init__(
        self,
        workspace: Path,
        *,
        env: Mapping[str, str] | None = None,
        env_remove: tuple[str, ...] = (),
        stderr_file: Path | None = None,
        prepare: Callable[[Path], tuple[Path, bool]] = ensure_python_env,
    ) -> None:
        self._workspace = workspace
        self._env = dict(env or {})
        self._env_remove = env_remove
        self._stderr_file = stderr_file
        self._prepare = prepare
        self._kernel: PythonKernel | None = None
        self._starting = asyncio.Lock()
        # Set by the call that made the environment, read once by whoever reports it.
        self.created_env: Path | None = None

    @property
    def kernel(self) -> PythonKernel | None:
        """The running kernel, or ``None`` before the first call."""
        return self._kernel

    async def _started(self) -> PythonKernel:
        async with self._starting:
            if self._kernel is None:
                # Off the event loop: making the environment can download a Python.
                python, created = await asyncio.to_thread(self._prepare, self._workspace)
                env = {"MPLBACKEND": "Agg", **self._env}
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
                    )
                )
                await kernel.__aenter__()
                self._kernel = kernel
                if created:
                    self.created_env = python.parent.parent
            return self._kernel

    async def eval(self, code: str, on_chunk: OnChunk | None = None) -> EvalResult:
        return await (await self._started()).eval(code, on_chunk)

    async def reset(self) -> EvalResult:
        return await (await self._started()).reset()

    async def restart(self, reason: str = "it was restarted") -> None:
        await (await self._started()).restart(reason)

    async def aclose(self) -> None:
        async with self._starting:
            kernel, self._kernel = self._kernel, None
        if kernel is not None:
            await kernel.__aexit__(None, None, None)
