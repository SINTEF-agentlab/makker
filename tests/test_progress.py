"""What a session shows of a REPL getting ready (``makker.progress``)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from makker import progress
from makker.file_lock import file_lock
from makker.julia import env_setup, run
from makker.julia import progress as julia_steps
from makker.julia.prepared import Made
from makker.julia.repl import JuliaRepl
from makker.lab.fakes import FakeJulia
from makker.progress import Progress, Setup
from makker.python import env as python_env

# As Julia prints a precompile where no terminal shows it.
SAID = """\
  Installed Roots ─ v3.0.18
  [f2b01f46] + Roots v3.0.18
⌅ [04572ae6] + Deno_jll v1.33.4+0
To compile: Roots StatsBase CommonSolve
Precompiling packages...
   0.8 s  ✓ CommonSolve
   1.7 s  ✓ LogExpFunctions → LogExpFunctionsInverseFunctionsExt
   812.4 ms  ✓ StatsBase
   4.0 s  ✗ Roots
  3 dependencies successfully precompiled in 16 seconds. 9 already precompiled.
"""


def test_it_counts_the_packages_julia_is_through_with() -> None:
    julia = Progress()
    with julia.follow():
        julia.step(julia_steps.INSTALLING)
        setup, seen = julia.setup, []
        for line in SAID.splitlines(keepends=True):
            julia_steps.hear(julia, line)
            seen.append(setup.at())
    compiling = julia_steps.COMPILING
    assert set(seen[:3]) == {julia_steps.INSTALLING}
    # An extension is none of the packages counted; one that failed is.
    none, one = f"{compiling}, 0 of 3", f"{compiling}: Roots, StatsBase, 1 of 3"
    two, all_ = f"{compiling}: Roots, 2 of 3", f"{compiling}, 3 of 3"
    # The last ones are named: a single one can take many minutes.
    assert seen[3:] == [none, none, one, one, two, all_, all_]
    assert setup.status == "done" and julia.setup is None
    # Pkg's lists of all it changed are left out.
    assert setup.log[:3] == [julia_steps.INSTALLING, "  Installed Roots ─ v3.0.18", compiling]
    assert setup.log[-1].startswith("  3 dependencies")
    assert Setup.recorded(setup.payload()).log == setup.log


def test_a_compile_without_a_count_is_still_a_step() -> None:
    julia = Progress()
    with julia.follow():
        julia_steps.hear(julia, "Precompiling project...")
        julia_steps.hear(julia, "  ✓ Roots")
        assert julia.setup.at() == julia_steps.COMPILING


def test_what_overlaps_is_one_setup_and_ends_as_the_last_of_it() -> None:
    repl = Progress()
    with repl.follow():
        with pytest.raises(OSError), repl.follow():
            progress.step("Making")
            setup = repl.setup
            raise OSError
        assert repl.setup is setup and setup.status == "running"
        progress.step("Starting")
    assert setup.log == ["Making", "Starting"] and setup.status == "done"
    repl.step("Too late")  # a thread that outlived the call it was for
    progress.step("Of no REPL")
    assert repl.setup is None and setup.log == ["Making", "Starting"]

    # Why it failed is its last line, without what a program printed, which is there.
    for error, status, log in (
        (OSError("uv failed:\nno network"), "error", ["Making", "uv failed:"]),
        (asyncio.CancelledError(), "stopped", ["Making"]),
    ):
        with pytest.raises(type(error)), repl.follow():
            progress.step("Making")
            setup = repl.setup
            raise error
        assert (setup.status, setup.log) == (status, log)


async def test_what_gets_ready_within_another_is_part_of_it() -> None:
    adding, repl = Progress(), Progress()

    async def restart() -> None:
        with repl.follow():
            progress.step("Loading")
            await asyncio.sleep(0.01)
            progress.step("Warming")

    with adding.follow():
        progress.step("Compiling")
        setup = adding.setup
        loading = asyncio.create_task(restart())
        await asyncio.sleep(0)
    await loading
    assert setup.log == ["Compiling", "Loading", "Warming"] and setup.status == "done"
    # A task that goes on after it is its own again.
    with repl.follow():
        progress.step("Starting")
        assert repl.setup.at() == "Starting" and adding.setup is None


async def test_changes_on_a_thread_are_told_on_the_event_loop() -> None:
    repl, told = Progress(), []
    here = threading.get_ident()
    repl.on_change = lambda setup, over: told.append(
        (threading.get_ident() == here, setup.log[-1], over)
    )
    with repl.follow():
        await asyncio.to_thread(progress.step, "Making")  # a thread knows whose it is
    await asyncio.sleep(0)
    assert told == [(True, "Making", False), (True, "Making", True)]


def test_a_run_is_heard_line_by_line_and_its_output_kept(tmp_path: Path) -> None:
    """Each line as it comes: the program goes on only once the first was heard."""
    go = tmp_path / "go"
    code = (
        "import os, sys, time\n"
        "print('on ✓', flush=True)\n"
        f"while not os.path.exists({str(go)!r}): time.sleep(0.01)\n"
        "print('bad', file=sys.stderr); sys.exit(3)"
    )
    heard: list[str] = []

    def hear(line: str) -> None:
        heard.append(line)
        go.touch()

    result = run._run(
        [sys.executable, "-X", "utf8", "-c", code],
        capture_output=True,
        timeout=None,
        heard=hear,
        encoding="utf-8",
    )
    assert heard == ["on ✓\n", "bad\n"]
    assert result.returncode == 3 and run.output_tail(result) == "on ✓\nbad"


def test_a_pkg_step_reports_to_the_repl_it_is_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[dict[str, Any]] = []

    def run_julia(*args: str, heard: Any = None, **kwargs: Any) -> Any:
        ran.append({"code": args[1], "heard": heard})
        for line in SAID.splitlines(keepends=True) if heard else ():
            heard(line)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(env_setup, "run_julia", run_julia)
    julia = Progress()
    with julia.follow():
        env_setup.resolve_and_instantiate(tmp_path, capture=True)
        assert julia.setup.at() == f"{julia_steps.COMPILING}, 3 of 3"
    assert julia_steps.TO_COMPILE in ran[0]["code"]
    # Nobody to show it to: nothing is counted, which takes Julia seconds.
    env_setup.resolve_and_instantiate(tmp_path, capture=True)
    assert ran[1]["heard"] is None and julia_steps.TO_COMPILE not in ran[1]["code"]


def test_uvs_lines_reach_the_repl_and_its_error_the_call() -> None:
    code = "import sys; print('Resolved 4'); print('no wheel', file=sys.stderr); sys.exit(2)"
    repl = Progress()
    with repl.follow():
        progress.step("Installing")
        ran = python_env._uv(sys.executable, "-u", "-c", code)
        assert repl.setup.log == ["Installing", "Resolved 4", "no wheel"]
    assert ran.returncode == 2 and ran.stdout == "Resolved 4\nno wheel\n"


def test_waiting_for_another_session_is_said(tmp_path: Path) -> None:
    lock, repl = tmp_path / "prepare.lock", Progress()

    def second() -> None:
        with repl.follow(), file_lock(lock):
            pass

    with file_lock(lock):
        waits = threading.Thread(target=second)
        waits.start()
        for _ in range(500):
            if repl.setup is not None:
                break
            time.sleep(0.01)
        assert repl.setup is not None and repl.setup.step == "Waiting for another session"
    waits.join(5)
    assert not waits.is_alive() and repl.setup is None
    with repl.follow(), file_lock(lock):
        assert repl.setup is None  # a free one is no wait


async def test_julias_start_goes_through_its_steps(tmp_path: Path) -> None:
    release = threading.Event()

    def prepare(folder: Path) -> Made:
        progress.step(julia_steps.COMPILING)
        assert release.wait(5)
        return Made(folder)

    async def start(project: Path) -> FakeJulia:
        progress.step(julia_steps.LOADING)
        return FakeJulia(answers={"1": "1"})

    ended: list[Setup] = []
    repl = JuliaRepl(tmp_path, start=start, prepare=prepare)
    repl.progress.on_change = lambda setup, over: ended.append(setup) if over else None
    call = asyncio.ensure_future(repl.eval("1"))
    async with asyncio.timeout(5):
        while (setup := repl.progress.setup) is None or setup.step != julia_steps.COMPILING:
            await asyncio.sleep(0.01)
    # The call is stopped, and what it waited for goes on: that is still shown.
    call.cancel()
    await asyncio.wait([call])
    assert repl.progress.setup is setup
    # Nor does the next call say otherwise, which waits for it too.
    call = asyncio.ensure_future(repl.eval("1"))
    await asyncio.sleep(0.05)
    assert repl.progress.setup is setup and setup.step == julia_steps.COMPILING
    release.set()
    assert (await call).output == "1"
    await asyncio.sleep(0)
    assert ended == [setup] and setup.status == "done"
    assert setup.log[-2:] == [julia_steps.STARTING, julia_steps.LOADING]
    await repl.aclose()
