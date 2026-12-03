"""Tests for the Python kernel: the same supervisor as Julia's, running server.py.

They need nothing but the interpreter running the tests, so they run in the
default suite on every OS.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from makker.juliakernel import (
    KernelStartupError,
    OutputChunk,
    PythonKernel,
    PythonKernelConfig,
)


def test_build_launch_runs_the_server_unbuffered_in_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAKKER_TEST_SECRET", "s3cret")
    kernel = PythonKernel(
        PythonKernelConfig(
            python_executable="/env/bin/python",
            env={"MPLBACKEND": "Agg"},
            env_remove=("MAKKER_TEST_SECRET",),
        )
    )
    command, args, env = kernel._build_launch(54321)
    assert command == "/env/bin/python"
    assert args[0] == "-u" and args[-1] == "54321" and args[-2].endswith("server.py")
    assert env["MPLBACKEND"] == "Agg" and env["PYTHONIOENCODING"] == "utf-8"
    assert "JK_TOKEN" in env and "MAKKER_TEST_SECRET" not in env


async def test_startup_error_for_a_missing_python() -> None:
    kernel = PythonKernel(PythonKernelConfig(python_executable="no-such-python-xyz"))
    with pytest.raises(KernelStartupError) as excinfo:
        await kernel.__aenter__()
    message = str(excinfo.value)
    assert message.startswith("Python failed to start") and "no-such-python-xyz" in message


async def test_startup_error_quotes_what_python_said(tmp_path: Path) -> None:
    log = tmp_path / "python.log"
    config = PythonKernelConfig(extra_args=("-c", "raise SystemExit('boom at start')"))
    kernel = PythonKernel(PythonKernelConfig(extra_args=config.extra_args, stderr_file=log))
    with pytest.raises(KernelStartupError) as excinfo:
        await kernel.__aenter__()
    assert "boom at start" in str(excinfo.value) and str(log) in str(excinfo.value)


async def test_eval_persistence_streaming_and_error() -> None:
    async with PythonKernel() as k:
        r = await k.eval("1 + 1")
        assert (r.error, r.output, r.value_repr) == (None, "2", "2")

        chunks: list[OutputChunk] = []
        r = await k.eval("x = 20\nprint('hello')\nx + 1", on_chunk=chunks.append)
        assert r.output == "hello\n21" and r.stdout == "hello"
        assert "".join(c.text for c in chunks) == "hello\n"
        assert (await k.eval("x * 2")).value_repr == "40"
        assert (await k.eval("_")).value_repr == "40"

        assert (await k.eval("y = 3")).output == ""  # a statement has no value
        assert (await k.eval("None")).output == ""

        r = await k.eval("def f():\n    return 1 / 0\nprint('before')\nf()")
        assert r.error is not None and r.error.endswith("ZeroDivisionError: division by zero")
        # The traceback quotes the session's own lines and none of the server's.
        assert "return 1 / 0" in r.error and "server.py" not in r.error
        assert r.output == "before"  # what was printed before the error is kept
        assert (await k.eval("x")).value_repr == "20"  # and the session lives on


async def test_a_syntax_error_points_at_the_code_only() -> None:
    async with PythonKernel() as k:
        r = await k.eval("for i in range(3:\n    pass")
        assert r.error is not None and "SyntaxError" in r.error
        assert "range(3:" in r.error and "Traceback" not in r.error


async def test_the_session_is_a_main_module_in_the_working_directory(tmp_path: Path) -> None:
    (tmp_path / "helper_mod.py").write_text("VALUE = 7\n", encoding="utf-8")
    async with PythonKernel(PythonKernelConfig(cwd=tmp_path)) as k:
        r = await k.eval("import sys, helper_mod\n(__name__, sys.argv, helper_mod.VALUE)")
        assert r.value_repr == "('__main__', [''], 7)"
        r = await k.eval("import __main__\ndef g(): return 1\n__main__.g is g")
        assert r.value_repr == "True"


async def test_output_of_child_processes_and_stderr_is_captured() -> None:
    async with PythonKernel() as k:
        code = (
            "import subprocess, sys\n"
            "subprocess.run([sys.executable, '-c', \"print('from the child')\"])\n"
            "sys.stderr.write('a warning\\n')\n"
            "import os; os.write(1, b'raw fd\\n')"
        )
        r = await k.eval(code)
        assert "from the child" in r.stdout and "raw fd" in r.stdout
        assert r.stderr == "a warning" and "[stderr]\na warning" in r.output


async def test_a_short_line_streams_before_the_eval_ends() -> None:
    async with PythonKernel() as k:
        seen: list[float] = []
        started = time.monotonic()
        r = await k.eval(
            "import time\nprint('tick')\ntime.sleep(1.0)",
            on_chunk=lambda chunk: seen.append(time.monotonic() - started),
        )
        assert r.error is None and seen and seen[0] < 0.8


async def test_unicode_survives_both_ways() -> None:
    async with PythonKernel() as k:
        r = await k.eval("s = 'é ✓ 🚀'\nprint(s)\ns")
        assert r.stdout == "é ✓ 🚀" and r.value_repr == "'é ✓ 🚀'"


async def test_top_level_await_runs() -> None:
    async with PythonKernel() as k:
        r = await k.eval("import asyncio\nawait asyncio.sleep(0.01)\n'awaited'")
        assert (r.error, r.value_repr) == (None, "'awaited'")


async def test_exit_and_input_leave_the_session_running() -> None:
    async with PythonKernel() as k:
        r = await k.eval("exit()")
        assert r.error is not None and r.error.startswith("SystemExit")
        r = await k.eval("input('? ')")
        assert r.error is not None and "EOFError" in r.error
        assert (await k.eval("1")).value_repr == "1"


async def test_huge_value_and_undisplayable_value_do_not_kill_the_session() -> None:
    async with PythonKernel() as k:
        r = await k.eval("'a' * 1_000_000")
        assert r.value_repr is not None and len(r.value_repr) < 80_000
        assert "bytes omitted" in r.value_repr
        r = await k.eval("class Bad:\n    def __repr__(self): raise RuntimeError('no')\nBad()")
        assert r.value_repr == "<Bad: value cannot be displayed as text>"
        assert (await k.eval("2")).value_repr == "2"


async def _cancel(task: asyncio.Task) -> float:
    started = time.monotonic()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return time.monotonic() - started


async def test_a_cancelled_wait_is_interrupted_and_keeps_state() -> None:
    async with PythonKernel() as k:
        await k.eval("kept = 'still here'")
        task = asyncio.create_task(k.eval("import time\ntime.sleep(60)"))
        await asyncio.sleep(0.4)
        assert k.busy
        assert await _cancel(task) < 5
        assert k.cancel_preserved_state and k.generation == 1 and not k.busy
        assert (await k.eval("kept")).value_repr == "'still here'"


async def test_a_cancelled_computation_is_interrupted_and_keeps_state() -> None:
    async with PythonKernel() as k:
        task = asyncio.create_task(k.eval("n = 0\nwhile True:\n    n += 1"))
        await asyncio.sleep(0.4)
        assert await _cancel(task) < 5
        assert k.cancel_preserved_state and k.generation == 1
        assert (await k.eval("n > 0")).value_repr == "True"


async def test_an_interrupted_child_process_stops_too(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    child = (
        "import time\n"
        "while True:\n"
        f"    open({json.dumps(str(beat))}, 'w').write(str(time.time()))\n"
        "    time.sleep(0.1)\n"
    )
    async with PythonKernel() as k:
        task = asyncio.create_task(
            k.eval(f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {child!r}])")
        )
        for _ in range(100):
            if beat.exists():
                break
            await asyncio.sleep(0.1)
        assert beat.exists()
        await _cancel(task)
        assert k.cancel_preserved_state
        await asyncio.sleep(0.5)
        last = beat.stat().st_mtime_ns
        await asyncio.sleep(0.5)
        assert beat.stat().st_mtime_ns == last, "the child ran on after the interrupt"


async def test_an_eval_that_ignores_interrupts_forces_a_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from makker.juliakernel import kernel as kernel_mod

    monkeypatch.setattr(kernel_mod, "_INTERRUPT_DRAIN_TIMEOUT", 1.0)
    async with PythonKernel() as k:
        stubborn = (
            "import time\nwhile True:\n    try:\n        time.sleep(60)\n"
            "    except KeyboardInterrupt:\n        pass"
        )
        task = asyncio.create_task(k.eval(stubborn))
        await asyncio.sleep(0.4)
        await _cancel(task)
        assert not k.cancel_preserved_state and k.generation == 2
        assert k.last_restart is not None and "did not stop" in k.last_restart.reason
        assert (await k.eval("1 + 1")).value_repr == "2"


async def test_interrupt_during_heavy_printing_repeatedly() -> None:
    async with PythonKernel() as k:
        for _ in range(5):
            task = asyncio.create_task(k.eval("while True:\n    print('x' * 200)"))
            await asyncio.sleep(0.2)
            await _cancel(task)
            assert k.cancel_preserved_state
            assert (await k.eval("40 + 2")).output == "42"  # no stray output, no lost result


async def test_a_handler_the_code_installed_does_not_outlive_its_eval() -> None:
    async with PythonKernel() as k:
        await k.eval("import signal\nsignal.signal(signal.SIGINT, signal.SIG_IGN)")
        task = asyncio.create_task(k.eval("import time\ntime.sleep(60)"))
        await asyncio.sleep(0.4)
        assert await _cancel(task) < 5
        assert k.cancel_preserved_state


async def test_reset_and_restart_clear_state() -> None:
    async with PythonKernel() as k:
        await k.eval("x = 1")
        assert (await k.reset()).output == "Python restarted with a fresh session."
        assert "NameError" in ((await k.eval("x")).error or "")
        await k.eval("x = 2")
        await k.restart("the test asked")
        assert "NameError" in ((await k.eval("x")).error or "")
        assert k.generation == 3 and k.last_restart.reason == "the test asked"


async def test_killed_process_surfaces_as_error_not_a_hang(tmp_path: Path) -> None:
    log = tmp_path / "python.log"
    async with PythonKernel(PythonKernelConfig(stderr_file=log)) as k:
        task = asyncio.create_task(k.eval("import time\ntime.sleep(60)"))
        await asyncio.sleep(0.4)
        assert k._proc is not None
        k._proc.kill()
        with pytest.raises(RuntimeError) as excinfo:
            await task
        message = str(excinfo.value)
        assert "the Python kernel exited unexpectedly" in message
        assert ("SIGKILL" in message) or ("exit code" in message)
        with pytest.raises(RuntimeError, match="Python kernel exited"):
            await k.eval("1")


async def test_a_crash_in_native_code_says_where_python_was(tmp_path: Path) -> None:
    log = tmp_path / "python.log"
    async with PythonKernel(PythonKernelConfig(stderr_file=log)) as k:
        with pytest.raises(RuntimeError) as excinfo:
            await k.eval("import ctypes\nctypes.string_at(0)")
        message = str(excinfo.value)
        assert "Python's last output" in message and "string_at" in message


async def test_pip_lines_run_against_this_interpreter() -> None:
    async with PythonKernel() as k:
        # No uv named and whatever pip the test interpreter has: the line only
        # has to become a pip call against this interpreter.
        code = (
            "import builtins\ncalls = []\n"
            "builtins.__pip__ = calls.append\n"
            "%pip install some-package==1.0\n"
            "if True:\n    !pip list\n"
            "calls"
        )
        r = await k.eval(code)
        assert r.value_repr == "['install some-package==1.0', 'list']"


async def test_a_pip_line_installs_through_uv_when_named(tmp_path: Path) -> None:
    fake_uv = tmp_path / "fake_uv.py"
    fake_uv.write_text("import sys; print('UV', *sys.argv[1:])\n", encoding="utf-8")
    async with PythonKernel(PythonKernelConfig(env={"JK_UV": sys.executable})) as k:
        # The interpreter stands in for uv: it shows the arguments uv would get.
        r = await k.eval("import os, sys\nos.environ['JK_UV'], sys.executable")
        assert r.error is None
        r = await k.eval(
            "import subprocess\nseen = []\n"
            "real = subprocess.call\n"
            "subprocess.call = lambda cmd, **kw: seen.append(cmd) or 0\n"
            "%pip install numpy\n"
            "subprocess.call = real\n"
            "seen[0][1:4], seen[0][4] == sys.executable, seen[0][5:]"
        )
        assert r.value_repr == "(['pip', 'install', '--python'], True, ['numpy'])"


_ORPHAN_PARENT = """
import asyncio, sys
from makker.juliakernel import PythonKernel

async def main():
    async with PythonKernel() as k:
        task = asyncio.create_task(k.eval(sys.argv[1]))
        await asyncio.sleep(1.0)
        print("running", flush=True)
        await task

asyncio.run(main())
"""


def test_python_stops_when_its_parent_dies_mid_eval(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    code = (
        "import time\nwhile True:\n"
        f"    open({json.dumps(str(beat))}, 'w').write(str(time.time()))\n    time.sleep(0.05)"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", _ORPHAN_PARENT, code], stdout=subprocess.PIPE, text=True
    )
    try:
        assert parent.stdout is not None and parent.stdout.readline().strip() == "running"
        parent.kill()  # no cleanup runs, as when a client kills its server
        parent.wait()
        time.sleep(1.5)
        last = beat.stat().st_mtime_ns
        time.sleep(1.0)
        assert beat.stat().st_mtime_ns == last, "Python ran on after its parent died"
    finally:
        parent.kill()


async def test_a_run_line_runs_a_script_and_keeps_its_names(tmp_path: Path) -> None:
    script = tmp_path / "script.py"
    script.write_text(
        "import sys\nanswer = 6 * 7\nif __name__ == '__main__':\n    print('args', sys.argv[1:])\n",
        encoding="utf-8",
    )
    async with PythonKernel(PythonKernelConfig(cwd=tmp_path)) as k:
        r = await k.eval("%run script.py --fast 3\nanswer")
        assert r.error is None and r.stdout == "args ['--fast', '3']" and r.value_repr == "42"
        assert (await k.eval("import sys\nsys.argv")).value_repr == "['']"


async def test_another_magic_line_says_what_works_here() -> None:
    async with PythonKernel() as k:
        r = await k.eval("%timeit sum(range(10))")
        assert r.error is not None and "SyntaxError" in r.error
        assert "plain Python" in r.error and "%run" in r.error
        # An ordinary syntax error is left as it is.
        assert "plain Python" not in ((await k.eval("1 +")).error or "")
