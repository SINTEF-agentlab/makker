"""An ensemble's workers start with the solver compiled, and do not outlive the
Julia process that started them.

Julia starts a worker detached, and one whose master is killed (a session that
ends, a kernel that is restarted) stays, idle. The workers `warm_addprocs`
starts watch for that themselves. Needs Julia and an instantiated env with the
Makker package, like the plot tests.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import pytest

from makker.kernel import JuliaKernel, KernelConfig
from makker.plugins import environments
from makker.workspace import sync_shared_julia_package

JUTULDARCY = environments.get("jutuldarcy")

ENV = Path(os.environ.get("MAKKER_TEST_JULIA_PROJECT", JUTULDARCY.julia.env))

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        shutil.which("julia") is None or not (ENV / "Manifest.toml").exists(),
        reason="Julia and an instantiated jutuldarcy env are required",
    ),
]


async def test_workers_load_the_warm_package_with_their_setup() -> None:
    sync_shared_julia_package(ENV)
    loaded = 'any(id.name == "MakkerJutulDarcy" for id in keys(Base.loaded_modules))'
    async with JuliaKernel(KernelConfig(julia_project=ENV)) as julia:
        result = await julia.eval(
            "using MakkerJutulDarcy, Makker; "
            f"with = run_ensemble(_ -> {loaded}, 1:1; setup = :(using JutulDarcy)); "
            f"without = run_ensemble(_ -> {loaded}, 1:1); "
            'print(only(with), " ", only(without))'
        )
    assert not result.error, result.error
    assert result.stdout.strip() == "true false"


async def test_workers_end_when_the_julia_process_that_started_them_is_killed() -> None:
    sync_shared_julia_package(ENV)
    # A second Julia watches from outside, so the check is the same on every OS.
    async with (
        JuliaKernel(KernelConfig()) as observer,
        JuliaKernel(KernelConfig(julia_project=ENV)) as julia,
    ):

        async def alive(pids: list[int]) -> list[int]:
            exists = "ccall(:uv_kill, Cint, (Cint, Cint), p, 0) == 0"
            result = await observer.eval(f"print(join([p for p in {pids} if {exists}], ','))")
            assert not result.error, result.error
            return [int(p) for p in result.stdout.split(",") if p]

        started = await julia.eval(
            "using Makker, Distributed; "
            "print(join([remotecall_fetch(getpid, p) for p in Makker.warm_addprocs(2)], ','))"
        )
        assert not started.error, started.error
        workers = [int(p) for p in started.stdout.split(",")]
        assert len(workers) == 2 and await alive(workers) == workers

        await julia.restart()  # kills the process, as a closing session does

        for _ in range(30):
            if not await alive(workers):
                break
            await asyncio.sleep(0.5)
        assert await alive(workers) == []
