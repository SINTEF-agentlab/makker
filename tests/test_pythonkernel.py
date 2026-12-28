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

from makker.kernel import (
    KernelStartupError,
    OutputChunk,
    PythonKernel,
    PythonKernelConfig,
)
from makker.kernel.connection import KernelEnded


def test_build_launch_runs_the_server_unbuffered_in_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAKKER_TEST_SECRET", "s3cret")
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)  # one inherited would win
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


async def test_startup_error_for_a_folder_that_is_gone(tmp_path: Path) -> None:
    kernel = PythonKernel(PythonKernelConfig(cwd=tmp_path / "gone"))
    with pytest.raises(KernelStartupError) as excinfo:
        await kernel.__aenter__()
    message = str(excinfo.value)
    assert f"the folder {tmp_path / 'gone'} does not exist" in message and "PATH" not in message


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


async def test_a_semicolon_at_the_end_hides_the_value() -> None:
    """As in IPython, also with a comment after it."""
    async with PythonKernel() as k:
        assert (await k.eval("x = [1]\nx.append(2) or x")).value_repr == "[1, 2]"
        assert (await k.eval("';'")).value_repr == "';'"
        for code in ("x.append(3) or x;", "x.append(4) or x; # note", "x.append(5) or x;\n"):
            r = await k.eval(code)
            assert (r.error, r.output, r.value_repr) == (None, "", None), code
        assert (await k.eval("x")).value_repr == "[1, 2, 3, 4, 5]"


async def test_code_can_ask_to_be_called_after_each_eval() -> None:
    async with PythonKernel() as k:
        await k.eval("seen = []\n__after_eval__.append(seen.append)")
        await k.eval("x = 1")
        await k.eval("x + 41")
        # Each eval's hook is given its value, the registering eval's included.
        assert (await k.eval("seen[:3]")).value_repr == "[None, None, 42]"

        # What a hook prints belongs to the eval it ran after, and one that
        # fails says so there without ending the session.
        await k.eval("__after_eval__[:] = [lambda v: print('after', v), lambda v: 1 / 0]")
        r = await k.eval("print('in')\n7")
        assert r.error is None and r.value_repr == "7"
        assert r.stdout == "in\nafter 7" and "ZeroDivisionError" in r.stderr
        await k.eval("__after_eval__.clear()")
        assert (await k.eval("x")).output == "1"


async def test_the_files_named_at_launch_are_in_every_fresh_session(tmp_path: Path) -> None:
    start, broken, log = tmp_path / "start.py", tmp_path / "broken.py", tmp_path / "python.log"
    start.write_text("import builtins\nbuiltins.at_start = 41\n", encoding="utf-8")
    broken.write_text("raise RuntimeError('not this one')\n", encoding="utf-8")
    async with PythonKernel(PythonKernelConfig(load=(broken, start), stderr_file=log)) as k:
        assert (await k.eval("at_start + 1")).value_repr == "42"
        # One that fails is left out, and the startup log says so.
        assert "not this one" in log.read_text(encoding="utf-8")
        await k.reset()
        assert (await k.eval("at_start")).value_repr == "41"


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


async def test_a_long_value_arrives_whole_as_long_output_does() -> None:
    async with PythonKernel() as k:
        r = await k.eval("'<' + 'a' * 200_000 + '>'")
        assert r.value_repr == repr("<" + "a" * 200_000 + ">")
        assert r.output == r.value_repr


async def test_huge_value_and_undisplayable_value_do_not_kill_the_session() -> None:
    async with PythonKernel() as k:
        r = await k.eval("'<' + 'é' * 1_000_000 + '>'")
        assert r.value_repr is not None and len(r.value_repr.encode()) < 600_000
        assert "bytes omitted" in r.value_repr
        # Both ends are kept, cut at character boundaries.
        assert r.value_repr.startswith("'<éé") and r.value_repr.endswith("éé>'")
        assert "\ufffd" not in r.value_repr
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


async def test_a_cancelled_eval_finishes_its_cleanup(monkeypatch) -> None:
    """Also when it is cancelled again meanwhile, and one that waits for something for as
    long as only a stuck Julia does: the session is not restarted."""
    monkeypatch.setattr("makker.kernel.kernel._STUCK_AFTER", 0.1)
    slow = (
        "log = []\ntry:\n    time.sleep(60)\nfinally:\n"
        "    log.append('in'); time.sleep(1); log.append('out')"
    )
    async with PythonKernel() as k:
        await k.eval("import time")
        task = asyncio.create_task(k.eval(slow))
        await asyncio.sleep(0.4)
        task.cancel()
        await asyncio.sleep(0.3)
        assert await _cancel(task) < 5
        assert k.cancel_preserved_state and k.generation == 1
        assert (await k.eval("log")).value_repr == "['in', 'out']"


@pytest.mark.parametrize("last", ["1", "time.sleep(60)"])
async def test_an_interrupt_reaches_a_hook_that_takes_long(last: str) -> None:
    """A figure that is slow to draw, also after the code itself was stopped."""
    async with PythonKernel() as k:
        # It computes, as drawing does: a signal ends no wait on Windows.
        await k.eval("import time\nslow = False\ndef draw(value):\n    while slow: pass")
        await k.eval("__after_eval__.append(draw)")
        task = asyncio.create_task(k.eval(f"slow = True\n{last}"))
        await asyncio.sleep(0.4)
        assert await _cancel(task) < 5
        assert k.cancel_preserved_state and k.generation == 1
        assert (await k.eval("slow = False\n21 * 2")).output == "42"


async def test_a_kernel_closed_while_a_cancelled_eval_recovers_starts_no_process_again() -> None:
    k = PythonKernel()
    await k.__aenter__()
    stubborn = (
        "import time\nwhile True:\n    try:\n        time.sleep(0.1)\n"
        "    except KeyboardInterrupt:\n        pass"
    )
    task = asyncio.create_task(k.eval(stubborn))
    await asyncio.sleep(0.4)
    task.cancel()  # the recovery waits for the eval to stop, which it does not
    await asyncio.sleep(0.5)
    await k.__aexit__(None, None, None)
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.5)
    assert not k.running and k.generation == 1
    with pytest.raises(RuntimeError, match="closed"):
        await k.restart("too late")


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


@pytest.mark.parametrize("how", ["restart", "reset", "close", "exit"])
async def test_ending_a_kernel_ends_the_programs_its_code_started(tmp_path: Path, how: str) -> None:
    """A simulator the code runs as a child, a pool's workers: nothing else ends
    them, and they would go on writing into the project behind a fresh session.
    Also when the kernel leaves by itself."""
    if sys.platform == "win32" and how != "restart":
        pytest.skip("Windows finds a process's children only while it lives")
    beat = tmp_path / "beat"
    child = (
        "import time\n"
        "for _ in range(600):\n"  # a minute, should nothing end it
        f"    open({json.dumps(str(beat))}, 'w').write(str(time.time()))\n"
        "    time.sleep(0.1)\n"
    )
    k = PythonKernel()
    await k.__aenter__()
    try:
        await k.eval(
            f"import subprocess, sys\np = subprocess.Popen([sys.executable, '-c', {child!r}])"
        )
        for _ in range(100):
            if beat.exists():
                break
            await asyncio.sleep(0.1)
        assert beat.exists()
        if how == "restart":
            await k.restart("the test asked")
        elif how == "reset":
            await k.reset()
        elif how == "exit":
            with pytest.raises(RuntimeError, match="exited"):
                await k.eval("import os\nos._exit(3)")
            await asyncio.sleep(0.5)
            last = beat.stat().st_mtime_ns
            await asyncio.sleep(0.5)
            assert beat.stat().st_mtime_ns == last, "the child ran on after the kernel left"
    finally:
        await k.__aexit__(None, None, None)
    await asyncio.sleep(0.5)
    last = beat.stat().st_mtime_ns
    await asyncio.sleep(0.5)
    assert beat.stat().st_mtime_ns == last, f"the child ran on after the {how}"


async def test_a_run_that_a_reset_ends_and_one_waiting_behind_it_say_so() -> None:
    """Told as a crash, it had the agent look for one, or for what filled the memory."""
    async with PythonKernel() as k:
        running = asyncio.create_task(k.eval("import time\ntime.sleep(60)"))
        await asyncio.sleep(0.4)
        waiting = asyncio.create_task(k.eval("1 + 1"))
        await asyncio.sleep(0)
        await k.reset()
        for each in (running, waiting):
            with pytest.raises(KernelEnded, match="the Python session was started again before"):
                await each
        assert (await k.eval("1 + 1")).value_repr == "2"


async def test_code_that_catches_one_interrupt_and_goes_on_keeps_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from makker.kernel import kernel as kernel_mod

    monkeypatch.setattr(kernel_mod, "_INTERRUPT_DRAIN_TIMEOUT", 1.0)
    async with PythonKernel() as k:
        cases = (
            # Python 3.12 takes no interrupt in a loop right after an `except` block.
            "import time\ntry:\n    time.sleep(60)\n"
            "except KeyboardInterrupt:\n    pass\nkept = 5\nwhile True: pass"
        )
        task = asyncio.create_task(k.eval(cases))
        await asyncio.sleep(0.4)
        await _cancel(task)
        assert k.cancel_preserved_state and k.generation == 1
        assert (await k.eval("kept")).value_repr == "5"


async def test_an_eval_that_ignores_interrupts_forces_a_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from makker.kernel import kernel as kernel_mod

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
        # A bad read inside a ctypes call would do on POSIX; Windows turns that
        # one into an exception.
        code = "import faulthandler\ndef solve_step():\n    faulthandler._sigsegv()\nsolve_step()"
        with pytest.raises(RuntimeError) as excinfo:
            await k.eval(code)
        message = str(excinfo.value)
        assert "Python's last output" in message and "solve_step" in message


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
from makker.kernel import PythonKernel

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


async def test_a_run_line_reads_quotes_and_backslashes_the_same_on_every_system(
    tmp_path: Path,
) -> None:
    (tmp_path / "my script.py").write_text("import sys\nprint(sys.argv[1:])\n", encoding="utf-8")
    async with PythonKernel(PythonKernelConfig(cwd=tmp_path)) as k:
        r = await k.eval('%run "my script.py" "two words" C:\\data\\x.csv')
        assert r.error is None and r.stdout == r"['two words', 'C:\\data\\x.csv']"


async def test_a_notebook_line_inside_a_string_is_text(tmp_path: Path) -> None:
    (tmp_path / "one.py").write_text("one = 1\n", encoding="utf-8")
    text = "%pip install tides\n  %run other.py\n!pip install x"
    async with PythonKernel(PythonKernelConfig(cwd=tmp_path)) as k:
        assert (await k.eval(f'cell = """{text}"""\ncell')).value_repr == repr(text)
        # Also in code that has such a line itself, in a block or not.
        r = await k.eval(f'if True:\n    %run one.py\nhelp = """{text}"""\n%run one.py\none, help')
        assert (r.error, r.value_repr) == (None, repr((1, text)))


async def test_another_magic_line_says_what_works_here() -> None:
    async with PythonKernel() as k:
        r = await k.eval("%timeit sum(range(10))")
        assert r.error is not None and "SyntaxError" in r.error
        assert "plain Python" in r.error and "%run" in r.error
        # An ordinary syntax error is left as it is.
        assert "plain Python" not in ((await k.eval("1 +")).error or "")
