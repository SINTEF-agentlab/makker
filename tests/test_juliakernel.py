"""Tests for the JuliaKernel backend.

The integration tests need only ``julia`` on PATH; the kernel runs against base
Julia, no instantiated env required (a strict improvement over the old backend,
which needed a built env to test at all).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import shutil
import signal
import socket
import time
from pathlib import Path
from typing import Any

import pytest

from makker.julia.session import FIGURES_JL
from makker.kernel import JuliaKernel, KernelConfig, OutputChunk
from makker.kernel.connection import KernelConnection
from makker.kernel.kernel import (
    JuliaStartupError,
    _keep_previous_log,
    _thread_flag,
    describe_exit,
)

_HAS_JULIA = shutil.which("julia") is not None
needs_julia = pytest.mark.skipif(not _HAS_JULIA, reason="requires `julia` on PATH")


# ---- unit tests (no Julia) -------------------------------------------------


def test_build_launch_assembles_flags(tmp_path: Path) -> None:
    kernel = JuliaKernel(
        KernelConfig(
            julia_executable="julia",
            julia_project=tmp_path / "env",
            sysimage=tmp_path / "sys.so",
            threads="auto",
            env={"DISPLAY": ":7"},
        )
    )
    command, args, env = kernel._build_launch(54321)
    # Julia is launched directly (no xvfb-run wrapper); a display arrives via DISPLAY.
    assert command == "julia"
    assert f"--project={tmp_path / 'env'}" in args
    assert f"--sysimage={tmp_path / 'sys.so'}" in args
    assert "--threads=auto,2" in args
    assert "54321" in args
    assert any(a.endswith("server.jl") for a in args)
    assert env["DISPLAY"] == ":7"
    assert "JK_TOKEN" in env


def test_build_launch_names_the_files_the_session_starts_with(tmp_path: Path) -> None:
    kernel = JuliaKernel(KernelConfig(load=(tmp_path / "one.jl", tmp_path / "two.jl")))
    _command, args, _env = kernel._build_launch(54321)
    # After the port, where the server reads them.
    assert args[-3:] == ["54321", str(tmp_path / "one.jl"), str(tmp_path / "two.jl")]


def test_build_launch_leaves_out_removed_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAKKER_TEST_SECRET", "sk-do-not-leak")
    monkeypatch.setenv("MAKKER_TEST_KEPT", "yes")
    kernel = JuliaKernel(KernelConfig(env_remove=("MAKKER_TEST_SECRET",)))
    _command, _args, env = kernel._build_launch(54321)
    assert "MAKKER_TEST_SECRET" not in env
    assert env["MAKKER_TEST_KEPT"] == "yes"


def test_thread_flag_always_reserves_two_interactive_threads() -> None:
    """One for the eval loop (SIGINT routing), one for what must answer beside it."""
    assert _thread_flag(None) == "1,2"
    assert _thread_flag("4") == "4,2"
    assert _thread_flag("auto") == "auto,2"
    assert _thread_flag("4,1") == "4,1"  # explicit pools are respected


def test_exit_status_names_the_way_the_process_died() -> None:
    """A death has to be attributable: a crash and an OOM kill need different fixes."""
    assert describe_exit(None) == "exit status unknown"
    assert describe_exit(1) == "exit code 1"
    # Windows encodes the fault in the status; the hex form is the searchable one.
    assert "0xC0000005" in describe_exit(0xC0000005)


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX signals")
def test_a_signalled_death_points_at_its_usual_cause() -> None:
    assert "SIGKILL" in describe_exit(-signal.SIGKILL)
    assert "out-of-memory" in describe_exit(-signal.SIGKILL)
    assert "SIGSEGV" in describe_exit(-signal.SIGSEGV)


async def test_startup_error_for_missing_julia() -> None:
    kernel = JuliaKernel(KernelConfig(julia_executable="definitely-not-julia-zzz"))
    with pytest.raises(JuliaStartupError):
        await kernel.__aenter__()
    # _spawn tore down what it opened before raising (no leaked listener socket).
    assert kernel._listener is None


class _Wire:
    """A KernelConnection wired to an in-process socket playing the Julia side."""

    def __init__(self) -> None:
        self.log = io.BytesIO()
        self.conn: KernelConnection = None  # type: ignore[assignment]
        self.reader: asyncio.StreamReader = None  # type: ignore[assignment]
        self.writer: asyncio.StreamWriter = None  # type: ignore[assignment]

    async def __aenter__(self) -> _Wire:
        self.out_pipe, self.err_pipe = asyncio.StreamReader(), asyncio.StreamReader()
        self.conn = KernelConnection(self.out_pipe, self.err_pipe, stderr_fh=self.log)
        ours, theirs = socket.socketpair()
        await self.conn.attach_control(ours)
        self.reader, self.writer = await asyncio.open_connection(sock=theirs)
        return self

    async def __aexit__(self, *exc: object) -> None:
        with contextlib.suppress(Exception):
            self.writer.close()
        await self.conn.aclose()

    async def send(self, raw: bytes) -> None:
        self.writer.write(raw)
        await self.writer.drain()


async def test_an_interrupt_frame_names_its_eval() -> None:
    """INT carries the id of the eval it targets, so the server can tell one for
    the running eval from one for an eval that finished or has not started."""
    async with _Wire() as wire:
        pending = wire.conn.begin_eval(None)
        await wire.conn.send_exec(pending, "sleep(9)")
        await wire.conn.send_interrupt(pending)
        expected = f"EXE {pending.exec_id} 8\nsleep(9)INT {pending.exec_id} 0\n".encode()
        frames = await asyncio.wait_for(wire.reader.readexactly(len(expected)), 5)
        assert frames == expected
        wire.conn.end_eval(pending)


def test_a_respawn_keeps_the_last_log(tmp_path: Path) -> None:
    log = tmp_path / "julia.log"
    _keep_previous_log(log)  # no log yet: nothing to keep
    assert not (tmp_path / "julia.prev.log").exists()
    log.write_text("")
    _keep_previous_log(log)  # an empty one says nothing worth keeping
    assert log.exists() and not (tmp_path / "julia.prev.log").exists()
    log.write_text("why it died")
    (tmp_path / "julia.prev.log").write_text("older")
    _keep_previous_log(log)
    assert not log.exists()
    assert (tmp_path / "julia.prev.log").read_text() == "why it died"


async def test_restart_callbacks_hear_of_every_restart_until_removed(monkeypatch) -> None:
    """Each callback gets the restart, in the order they came; one that raises is
    reported the way asyncio reports a failed callback, and the rest still run."""
    kernel = JuliaKernel(KernelConfig())

    async def _no_process(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(kernel, "_spawn", _no_process)
    monkeypatch.setattr(kernel, "_teardown", _no_process)
    loop = asyncio.get_running_loop()
    reported: list[dict] = []
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    heard: list[str] = []

    def _broken(_restart: object) -> None:
        raise RuntimeError("broken callback")

    try:
        remove = kernel.on_restart(lambda r: heard.append(f"first: {r.reason}"))
        kernel.on_restart(_broken)
        kernel.on_restart(lambda r: heard.append(f"last: {r.reason}"))
        await kernel.restart("it was asked to")
        await kernel.reset()
        assert heard == [
            "first: it was asked to",
            "last: it was asked to",
            "first: it was reset",
            "last: it was reset",
        ]
        assert [str(context["exception"]) for context in reported] == ["broken callback"] * 2
        remove()
        remove()  # removing twice is harmless
        await kernel.restart()
        assert heard[-1] == "last: it was restarted"
        assert "first: it was restarted" not in heard
    finally:
        loop.set_exception_handler(None)


async def test_connection_routes_frames_to_the_pending_eval() -> None:
    """OUT frames fill the in-flight eval's buffers/sink; RES resolves its future."""
    async with _Wire() as wire:
        await wire.send(b"RDY deadbeef 0\n")
        assert await asyncio.wait_for(wire.conn.ready_token(), 5) == "deadbeef"

        chunks: list[OutputChunk] = []
        pending = wire.conn.begin_eval(chunks.append)
        await wire.send(b"OUT stdout 5\nhelloOUT stderr 4\noopsRES 1 ok 1\n2")
        assert await asyncio.wait_for(pending.future, 5) == ("ok", b"2")
        wire.conn.end_eval(pending)
        assert bytes(pending.out) == b"hello"
        assert bytes(pending.err) == b"oops"
        assert [(c.stream, c.text) for c in chunks] == [("stdout", "hello"), ("stderr", "oops")]

        # Output with no eval in flight lands in the log, not in anyone's result.
        await wire.send(b"OUT stdout 4\nlate")
        async with asyncio.timeout(5):
            while b"late" not in wire.log.getvalue():
                await asyncio.sleep(0.01)


async def test_streamed_chunks_keep_split_utf8_characters_whole() -> None:
    """A pipe flush can split a multi-byte character (e.g. the box-drawing
    corner of a results table) across OUT frames; the live sink must see the
    completed character, not replacement marks at the split."""
    async with _Wire() as wire:
        await wire.send(b"RDY t 0\n")
        chunks: list[OutputChunk] = []
        pending = wire.conn.begin_eval(chunks.append)

        corner = "\u2500\u256f".encode()  # "─╯", three bytes each
        head, tail = corner[:4], corner[4:]  # cut inside the second character
        await wire.send(b"OUT stdout %d\n" % len(head) + head)
        await wire.send(b"OUT stdout %d\n" % len(tail) + tail)
        await wire.send(b"RES 1 ok 0\n")
        await asyncio.wait_for(pending.future, 5)
        wire.conn.end_eval(pending)

        text = "".join(chunk.text for chunk in chunks)
        assert text == "\u2500\u256f"
        assert "\ufffd" not in text
        assert bytes(pending.out) == corner


async def test_connection_drops_a_stale_result() -> None:
    """The RES of an abandoned eval must not resolve the next eval's future."""
    async with _Wire() as wire:
        await wire.send(b"RDY t 0\n")
        abandoned = wire.conn.begin_eval(None)
        wire.conn.end_eval(abandoned)  # cancelled and recovered from
        await wire.send(b"RES 1 int 0\n")
        pending = wire.conn.begin_eval(None)
        await wire.send(b"RES 2 ok 1\n5")
        assert await asyncio.wait_for(pending.future, 5) == ("ok", b"5")
        assert not abandoned.future.done()


async def test_connection_poisons_waiters_when_the_socket_closes() -> None:
    """A blocked eval wakes with a clean error instead of hanging forever."""
    async with _Wire() as wire:
        await wire.send(b"RDY t 0\n")
        pending = wire.conn.begin_eval(None)
        wire.writer.close()
        with pytest.raises(RuntimeError, match="exited"):
            await asyncio.wait_for(pending.future, 5)
        assert wire.conn.closed.is_set()
        # Evals started after death fail immediately, with the same message.
        late = wire.conn.begin_eval(None)
        with pytest.raises(RuntimeError, match="exited"):
            await late.future


# ---- integration tests (need Julia) ----------------------------------------


@pytest.mark.integration
@needs_julia
async def test_relative_include_resolves_in_workspace(tmp_path: Path) -> None:
    # A file written to the workspace must be `include`-able by its relative name,
    # not looked for next to the kernel's own source file: also from code the
    # eval parses itself (as plot_julia's does), and a file included from another
    # is looked for next to that one, as Julia does.
    (tmp_path / "snippet.jl").write_text('println("loaded snippet")\n')
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "outer.jl").write_text('include("inner.jl")\n')
    (tmp_path / "sub" / "inner.jl").write_text('println("loaded inner")\n')
    async with JuliaKernel(KernelConfig(cwd=tmp_path)) as k:
        r = await k.eval('include("snippet.jl")')
        assert r.error is None, r.error
        assert "loaded snippet" in r.output
        r = await k.eval('Core.eval(Main, Meta.parseall("include(\\"snippet.jl\\")"))')
        assert r.error is None, r.error
        assert "loaded snippet" in r.output
        r = await k.eval('include("sub/outer.jl")')
        assert r.error is None, r.error
        assert "loaded inner" in r.output


@pytest.mark.integration
@needs_julia
async def test_julia_never_sees_a_removed_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAKKER_TEST_SECRET", "sk-do-not-leak")
    async with JuliaKernel(KernelConfig(env_remove=("MAKKER_TEST_SECRET",))) as k:
        r = await k.eval('haskey(ENV, "MAKKER_TEST_SECRET")')
        assert r.error is None, r.error
        assert r.output == "false"


@pytest.mark.integration
@needs_julia
async def test_eval_persistence_streaming_and_error() -> None:
    async with JuliaKernel(KernelConfig()) as k:
        r = await k.eval("1 + 1")
        assert r.error is None
        assert r.output == "2"
        assert r.value_repr == "2"

        assert (await k.eval("x = 41; x + 1")).output == "42"  # state persists

        r = await k.eval('println("hello"); nothing')
        assert r.error is None
        assert r.output == "hello"  # no "nothing" noise

        r = await k.eval("sqrt(-1)")
        assert r.error is not None
        assert "DomainError" in r.error

        chunks: list[OutputChunk] = []
        r = await k.eval(
            'for i in 1:4; println("tick $i"); flush(stdout); sleep(0.15); end',
            on_chunk=chunks.append,
        )
        assert chunks, "expected live output chunks"
        assert any("tick" in c.text for c in chunks if c.stream == "stdout")
        assert r.output == "tick 1\ntick 2\ntick 3\ntick 4"


@pytest.mark.integration
@needs_julia
async def test_a_loop_at_top_level_assigns_to_the_sessions_variables() -> None:
    """As at the Julia prompt; without it the loop below is an UndefVarError."""
    async with JuliaKernel(KernelConfig()) as k:
        r = await k.eval("total = 0\nfor i in 1:4\n    total += i\nend\ntotal")
        assert r.error is None, r.error
        assert r.output == "10"
        assert (await k.eval("module M; x = 1; end; M.x")).output == "1"


@pytest.mark.integration
@needs_julia
async def test_a_semicolon_at_the_end_hides_the_value() -> None:
    """As at the Julia prompt, also with a comment after it. Nor is the value
    handed to what runs after the eval, so a figure it ends with is not shown."""
    async with JuliaKernel(KernelConfig()) as k:
        assert (await k.eval("x = 1")).value_repr == "1"
        assert (await k.eval('s = "a;"')).value_repr == '"a;"'
        await k.eval("seen = Any[]; push!(AFTER_EVAL, v -> push!(seen, v));")
        for code in ("x = 1;", "x = 2; # note", "begin; x = 3; end;\n"):
            r = await k.eval(code)
            assert (r.error, r.output, r.value_repr) == (None, "", None), code
        await k.eval("empty!(AFTER_EVAL)")
        assert (await k.eval("x, seen")).output == "(3, Any[nothing, nothing, nothing, nothing])"


@pytest.mark.integration
@needs_julia
async def test_a_short_line_streams_before_the_eval_ends() -> None:
    # The pump used to hold back the last 17 bytes of all output in case they began
    # the end-of-eval marker, so a short progress line only appeared with the result.
    async with JuliaKernel(KernelConfig()) as k:
        loop = asyncio.get_running_loop()
        seen: list[tuple[float, str]] = []
        r = await k.eval(
            'println("Starting"); flush(stdout); sleep(1.5)',
            on_chunk=lambda c: seen.append((loop.time(), c.text)),
        )
        finished = loop.time()
        assert r.output == "Starting"
        live = "".join(text for at, text in seen if finished - at > 1.0)
        assert live == "Starting\n"


@pytest.mark.integration
@needs_julia
async def test_huge_error_frame_does_not_kill_session() -> None:
    """A giant error payload comes back as a normal error, not a false death.

    Frames are length-prefixed so size alone can't break the transport; the
    server additionally caps the result payload so a pathological error message
    returns bounded and readable.
    """
    async with JuliaKernel(KernelConfig()) as k:
        r = await k.eval('error("X" ^ 2_000_000)')
        assert r.error is not None
        assert k.running, "the session must survive a huge error frame"
        assert "bytes omitted" in r.error  # server-side cap kept the frame small
        assert len(r.error) < 600 * 1024
        assert (await k.eval("6 * 7")).output == "42"  # still usable, no reset needed


_VERBOSE = r"""
struct Verbose; n::Int; end
function Base.show(io::IO, ::MIME"text/plain", v::Verbose)
    println(io, "Verbose result")
    for i in 1:v.n
        println(io, "row ", i, " é")
    end
    print(io, "end of result")
end
"""


@pytest.mark.integration
@needs_julia
async def test_a_long_value_arrives_whole_up_to_the_cap_then_its_start_and_end() -> None:
    """A value that prints as long text reaches the caller as long output does:
    whole up to the cap (the agent moves a long result to a file), then both ends."""
    async with JuliaKernel(KernelConfig()) as k:
        await k.eval(_VERBOSE)
        r = await k.eval("Verbose(20_000)")  # about 250 KB
        assert r.value_repr is not None and len(r.value_repr.encode()) > 200_000
        assert r.value_repr.startswith("Verbose result\nrow 1 é\n")
        assert r.value_repr.endswith("row 20000 é\nend of result")
        assert "omitted" not in r.value_repr

        r = await k.eval("Verbose(100_000)")  # about 1.3 MB
        assert r.value_repr is not None and len(r.value_repr.encode()) < 600 * 1024
        assert "bytes omitted" in r.value_repr
        assert r.value_repr.startswith("Verbose result\nrow 1 é\n")
        assert r.value_repr.endswith("row 100000 é\nend of result")
        assert "\ufffd" not in r.value_repr  # cut at character boundaries


@pytest.mark.integration
@needs_julia
async def test_error_stacktrace_is_compact() -> None:
    """Errors use Julia's own REPL backtrace with the type limiter.

    ``format_error`` passes the ``:stacktrace_types_limited`` IOContext key, so a
    frame's huge specialized argument types collapse to ``{…}`` while the call chain
    and small types are kept.
    """
    async with JuliaKernel(KernelConfig()) as k:
        # A nested call so there are real frames with argument types.
        r = await k.eval("f(x) = sqrt(x); g(x) = f(x); g(-1.0)")
        assert r.error is not None
        assert "DomainError" in r.error
        assert "Stacktrace:" in r.error
        assert " @ " in r.error  # frames carry `@ file:line`
        assert len(r.error) < 8 * 1024  # compact, not a type-signature dump


@pytest.mark.integration
@needs_julia
async def test_an_error_names_the_calls_that_led_to_it() -> None:
    async with JuliaKernel(KernelConfig()) as k:
        await k.eval('inner(x) = error("boom")\nouter(x) = inner(x) + 1')
        r = await k.eval("y = 1\nouter(2)")
        assert r.error is not None
        assert all(part in r.error for part in ("boom", "inner(", "outer(", "none:2"))
        assert "server.jl" not in r.error


# As a server's requests are: handed over by a thread that is not the session's. Each is
# a chance for Julia to wake the one that does not run it.
REQUESTS = """
served = Int[]
Threads.@spawn :default for i in 1:20
    sleep(0.01)
    wait(Threads.@spawn :interactive push!(served, Threads.threadid()))
end;
"""


@pytest.mark.integration
@needs_julia
async def test_a_servers_tasks_run_between_the_code_not_beside_it() -> None:
    """The second interactive thread is for what asks for it, such as live figures."""
    async with JuliaKernel(KernelConfig(threads="2")) as k:
        task = "Threads.@spawn :interactive (sleep(0.01); Threads.threadid())"
        ran = await k.eval(f"unique(fetch.([{task} for _ in 1:50])) == [Threads.threadid()]")
        assert ran.output == "true"
        await k.eval(REQUESTS)
        await asyncio.sleep(1)
        # Answered while nothing ran here, and garbage collection is not held up.
        assert (await k.eval("GC.gc(); served == fill(Threads.threadid(), 20)")).output == "true"


# As Polyester, with which many packages thread their loops, has a worker on every thread
# from the second on: a loop puts it in the thread's queue and waits for it.
WORKER = """
ran = Threads.Atomic{Int}(0)
worker = Task(() -> while true; ran[] += 1; wait(); end)
worker.sticky = true
ccall(:jl_set_task_tid, Cint, (Any, Cint), worker, 1)
function loop()
    before = ran[]
    push!(Base.workqueue_for(2), worker)
    ccall(:jl_wakeup_thread, Cvoid, (Int16,), 1)
    timedwait(() -> ran[] > before && worker.queue === nothing, 5; pollint = 0.001)
end;
"""


@pytest.mark.integration
@needs_julia
async def test_what_a_package_puts_on_the_second_thread_runs() -> None:
    async with JuliaKernel(KernelConfig(threads="2")) as k:
        assert (await k.eval(f"{WORKER} all(loop() === :ok for _ in 1:20)")).output == "true"
        # What any thread may run still does not, once that has.
        task = "Threads.@spawn :interactive (sleep(0.01); Threads.threadid())"
        ran = await k.eval(f"unique(fetch.([{task} for _ in 1:50])) == [Threads.threadid()]")
        assert ran.output == "true"


@pytest.mark.integration
@needs_julia
async def test_error_keeps_output_printed_before_the_throw() -> None:
    """Output the user code printed before it threw is kept, not discarded."""
    async with JuliaKernel(KernelConfig()) as k:
        r = await k.eval('println("progress: step 1"); error("boom")')
        assert r.error is not None
        assert "boom" in r.error
        # The breadcrumb the agent needs survives in both the assembled output
        # and the structured stdout.
        assert "progress: step 1" in r.output
        assert "progress: step 1" in r.stdout


@pytest.mark.integration
@needs_julia
async def test_undisplayable_value_reports_its_type() -> None:
    """A value whose show/string both throw yields its type, not '<unprintable value>'."""
    async with JuliaKernel(KernelConfig()) as k:
        await k.eval(
            "struct _Unshowable end\n"
            'Base.show(io::IO, ::MIME"text/plain", ::_Unshowable) = error("no")\n'
            'Base.show(io::IO, ::_Unshowable) = error("no")'
        )
        r = await k.eval("_Unshowable()")
        assert r.error is None
        assert "_Unshowable" in r.output
        assert "cannot be displayed" in r.output


@pytest.mark.integration
@needs_julia
async def test_what_code_prints_is_heard_while_it_computes() -> None:
    """Served on the thread that computes, the last line was heard with the next one."""
    async with JuliaKernel(KernelConfig()) as k:
        if (await k.eval("isdefined(Base.Experimental, :make_io_thread)")).output != "true":
            pytest.skip("the event loop has no thread of its own before Julia 1.12")
        heard: list[tuple[float, str]] = []
        code = 'println("step ", 1); t = time(); while time() - t < 3; end; time() - t'
        started = time.monotonic()
        await k.eval(code, on_chunk=lambda c: heard.append((time.monotonic() - started, c.text)))
        before = "".join(text for at, text in heard if at < 2.5)
        assert before == "step 1\n"


@pytest.mark.integration
@needs_julia
async def test_interrupt_survives_and_recovers() -> None:
    async with JuliaKernel(KernelConfig()) as k:
        task = asyncio.create_task(
            k.eval("for i in 1:200; println(i); flush(stdout); sleep(0.05); end")
        )
        await asyncio.sleep(1.0)
        await k.interrupt()
        r = await task
        assert r.interrupted
        assert k.running  # the server survived the interrupt
        assert (await k.eval("21 * 2")).output == "42"  # and still works


@pytest.mark.integration
@needs_julia
async def test_cancelled_eval_interrupts_and_preserves_state() -> None:
    """Cancelling a running eval interrupts it and keeps the session + state alive.

    Instead of restarting Julia (losing packages and variables), the kernel
    soft-interrupts the eval and drains its result frame, so the process stays in
    protocol sync. POSIX uses SIGINT; Windows uses CTRL_BREAK to the kernel's
    process group, which Julia (exit_on_sigint=false) turns into the same
    catchable InterruptException.
    """
    async with JuliaKernel(KernelConfig()) as k:
        await k.eval("kept = 123")  # state that must survive the cancel
        task = asyncio.create_task(k.eval("for i in 1:1000; sleep(0.1); end; 1"))
        await asyncio.sleep(0.3)  # let it enter the loop
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert k.running, "the session must survive a cancelled eval"
        assert k.cancel_preserved_state, "state should be preserved, not restarted"
        # No protocol desync (results align with their code) and state is intact.
        # Bounded waits: recovery must come from the interrupt, not from the
        # 100-second loop quietly running to completion.
        assert (await asyncio.wait_for(k.eval("kept + 1"), timeout=15)).output == "124"
        assert (await asyncio.wait_for(k.eval("2 + 2"), timeout=15)).output == "4"


@pytest.mark.integration
@needs_julia
async def test_busy_while_an_eval_runs_or_waits_its_turn() -> None:
    async with JuliaKernel(KernelConfig()) as k:
        assert not k.busy
        running = asyncio.create_task(k.eval("sleep(0.5); 1"))
        queued = asyncio.create_task(k.eval("2"))
        await asyncio.sleep(0.2)
        assert k.busy
        assert [(await running).output, (await queued).output] == ["1", "2"]
        assert not k.busy


@pytest.mark.integration
@needs_julia
async def test_a_restart_keeps_the_previous_log_and_says_why(tmp_path: Path) -> None:
    log = tmp_path / "julia.log"
    async with JuliaKernel(KernelConfig(stderr_file=log)) as k:
        assert (k.generation, k.last_restart) == (1, None)
        # Printed while idle, so into the log; long, because the server holds back
        # the last few bytes of any output until more follows (a marker prefix).
        await k.eval('@async (sleep(0.2); println("FROM-THE-FIRST", "-"^60)); nothing')
        await asyncio.sleep(1.0)
        assert "FROM-THE-FIRST" in log.read_text()
        await k.restart("it was asked to")
        assert k.generation == 2
        assert k.last_restart is not None and k.last_restart.reason == "it was asked to"
        assert "FROM-THE-FIRST" in (tmp_path / "julia.prev.log").read_text()
        assert "FROM-THE-FIRST" not in log.read_text()
        await k.reset()
        assert k.generation == 3
        assert k.last_restart is not None and k.last_restart.reason == "it was reset"


@pytest.mark.integration
@needs_julia
async def test_an_eval_queued_behind_a_restart_runs_on_the_new_session() -> None:
    """An eval waiting for the lock while a cancel's recovery restarts Julia runs
    on the restarted process, not on the connection the restart tore down, and
    after the restart callbacks have set that process up.

    A client that gives up on a call can send the next one at once (an MCP client
    does), so it queues behind the recovery. The eval here swallows every
    interrupt, which is what forces the restart; the restart says why.
    """
    async with JuliaKernel(KernelConfig()) as k:
        restarts: list[Any] = []

        def set_up(restart: Any) -> asyncio.Task[Any]:
            restarts.append(restart)
            return asyncio.create_task(_set_up_slowly(k))

        k.on_restart(set_up)
        stuck = asyncio.create_task(k.eval(_SWALLOWS_INTERRUPTS))
        await asyncio.sleep(0.5)  # let it start
        queued = asyncio.create_task(k.eval("@isdefined(SETUP) && SETUP == getpid()"))
        await asyncio.sleep(0.1)  # let it wait for the lock
        assert k.busy
        stuck.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stuck
        assert not k.cancel_preserved_state, "the eval ignored the interrupt"
        result = await asyncio.wait_for(queued, timeout=60)
        assert result.error is None, result.error
        assert result.output == "true", "the queued eval ran before the setup"
        assert not k.busy
        assert k.generation == 2
        assert k.last_restart is not None
        assert "did not stop" in k.last_restart.reason
        # The recovery restarted Julia itself, and still said so to the callbacks.
        assert restarts == [k.last_restart]


@pytest.mark.integration
@needs_julia
async def test_evals_after_a_restart_wait_for_its_setup() -> None:
    """What a restart callback returns sets the fresh process up: evals wait for
    it, while the evals of what the callback started go ahead (or it never ends)."""
    async with JuliaKernel(KernelConfig()) as k:
        k.on_restart(lambda _restart: asyncio.create_task(_set_up_slowly(k)))
        first_pid = (await k.eval("getpid()")).output
        await k.reset()
        result = await asyncio.wait_for(k.eval(f"SETUP == getpid() != {first_pid}"), timeout=60)
        assert result.error is None, result.error
        assert result.output == "true"


async def _set_up_slowly(kernel: JuliaKernel) -> None:
    # Slow enough that an eval which did not wait for it would run first.
    await asyncio.sleep(0.5)
    result = await kernel.eval("SETUP = getpid()")
    assert result.error is None, result.error


@pytest.mark.integration
@needs_julia
async def test_code_that_catches_one_interrupt_and_goes_on_keeps_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first interrupt wakes the waiting case, which catches it; the next one
    computes, and only the signal reaches it."""
    from makker.kernel import kernel as kernel_mod

    monkeypatch.setattr(kernel_mod, "_INTERRUPT_DRAIN_TIMEOUT", 2.0)
    async with JuliaKernel(KernelConfig()) as k:
        cases = """
        kept = 5
        try; sleep(60); catch; end
        total = 0.0
        while true; global total += sum(rand(1000)); end
        """
        task = asyncio.create_task(k.eval(cases))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert k.cancel_preserved_state and k.generation == 1
        assert (await k.eval("kept")).output == "5"


# An eval that ignores interrupts, however they arrive.
_SWALLOWS_INTERRUPTS = """
while true
    try
        sleep(30)
    catch e
        e isa InterruptException || rethrow()
    end
end
"""


@pytest.mark.integration
@needs_julia
async def test_a_cancelled_wait_is_interrupted_whatever_else_runs() -> None:
    """A cancelled eval that is waiting is interrupted, and nothing else is.

    SIGINT lands in whichever task is current on the eval's thread when it
    arrives, and while the eval waits that is as likely any other task the
    session started there (a live plot server's handlers are such tasks). The
    interrupt then killed that task and missed the eval, which ran into the drain
    window and cost the session a restart. The server now wakes the eval itself.
    """
    async with JuliaKernel(KernelConfig()) as k:
        await k.eval(
            "kept = 123; ticks = Ref(0); "
            "bg = @async while true; sleep(0.01); ticks[] += 1; end; nothing"
        )
        for _ in range(3):  # the misdelivery was a race, so try it more than once
            task = asyncio.create_task(k.eval("sleep(30); 1"))
            await asyncio.sleep(0.5)
            started = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert time.monotonic() - started < 3, "the interrupt reached the eval late"
            assert k.cancel_preserved_state
        assert k.generation == 1, "the session restarted"
        assert (await k.eval("kept")).output == "123"
        assert (await k.eval("istaskdone(bg)")).output == "false"
        ticks = int((await k.eval("ticks[]")).output)
        await asyncio.sleep(0.3)
        assert int((await k.eval("ticks[]")).output) > ticks, "the background task stopped"


@pytest.mark.integration
@needs_julia
async def test_a_cancelled_eval_finishes_its_cleanup() -> None:
    """An ensemble ends its workers in such a `finally`. Also when the eval is
    cancelled again meanwhile: the session is not restarted."""
    async with JuliaKernel() as k:
        await k.eval('log = String[]; tidy() = (push!(log, "in"); sleep(1); push!(log, "out"))')
        task = asyncio.create_task(k.eval("try; sleep(60); finally; tidy(); end"))
        await asyncio.sleep(1.0)
        task.cancel()
        await asyncio.sleep(0.5)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert k.cancel_preserved_state and k.generation == 1
        assert (await k.eval("join(log, ' ')")).output == '"in out"'


@pytest.mark.integration
@needs_julia
async def test_a_cancelled_computation_is_interrupted_by_the_signal() -> None:
    """An eval that computes without yielding is reached by the SIGINT follow-up."""
    async with JuliaKernel(KernelConfig()) as k:
        await k.eval("kept = 7")
        task = asyncio.create_task(k.eval("x = 0.0; while true; global x += rand(); end"))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert k.cancel_preserved_state
        assert k.generation == 1
        assert (await k.eval("kept")).output == "7"


@pytest.mark.integration
@needs_julia
async def test_an_interrupt_that_comes_early_or_late_is_handled() -> None:
    """An interrupt for an eval that hasn't started cancels it outright, and one
    for an eval that already finished touches nothing."""
    async with JuliaKernel(KernelConfig()) as k:
        conn = k._conn
        assert conn is not None
        pending = conn.begin_eval(None)
        try:
            await conn.send_interrupt(pending)
            await conn.send_exec(pending, "global ran = true")
            status, _payload = await asyncio.wait_for(pending.future, timeout=10)
        finally:
            conn.end_eval(pending)
        assert status == "int"
        assert (await k.eval("@isdefined(ran)")).output == "false"

        await conn.send_interrupt(pending)  # long finished
        result = await asyncio.wait_for(k.eval("sleep(0.5); 42"), timeout=10)
        assert result.output == "42"


_ORPHAN_PARENT = """
import asyncio, sys
from makker.kernel import JuliaKernel, KernelConfig

async def main():
    async with JuliaKernel(KernelConfig()) as k:
        task = asyncio.create_task(k.eval(sys.argv[1]))
        await asyncio.sleep(1.0)
        print("running", flush=True)
        await task

asyncio.run(main())
"""


@pytest.mark.integration
@needs_julia
def test_julia_stops_when_its_parent_dies_mid_eval(tmp_path: Path) -> None:
    """A front end that is killed outright can't stop its Julia, which would run
    the eval to the end, for a simulation hours later. Julia ends itself once the
    eval next yields, as code that prints its progress does."""
    import json
    import subprocess
    import sys

    beat = tmp_path / "beat"
    code = (
        f"let s = 0.0; while true; s += sum(rand(10^6)); write({json.dumps(str(beat))}, "
        'string(s)); println("step"); end; end'
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", _ORPHAN_PARENT, code], stdout=subprocess.PIPE, text=True
    )
    try:
        assert parent.stdout is not None and parent.stdout.readline().strip() == "running"
        parent.kill()  # no cleanup runs, as when a client kills its server
        parent.wait()
        time.sleep(3)
        last = beat.stat().st_mtime_ns
        time.sleep(2)
        assert beat.stat().st_mtime_ns == last, "Julia ran on after its parent died"
    finally:
        parent.kill()


@pytest.mark.integration
@needs_julia
async def test_the_kernel_hides_no_exported_name() -> None:
    """What server.jl defines in Main would hide a function that a package exports."""
    async with JuliaKernel(KernelConfig()) as k:
        result = await k.eval("using Distributed; parentmodule(interrupt)")
        assert result.output == "Distributed"


@pytest.mark.integration
@needs_julia
async def test_an_error_is_printed_with_what_the_session_defined() -> None:
    """Printed as of the server's start, a trace with a function of the session's in it
    came with Julia's warning of a binding used before it was defined."""
    async with JuliaKernel() as k:
        await k.eval(
            "struct Mine <: Exception end\n"
            'Base.showerror(io::IO, ::Mine) = print(io, "in my words")\n'
            "mine(x) = throw(Mine())"
        )
        result = await k.eval("mine(1)")
        assert result.error is not None and result.error.startswith("in my words")
        assert "mine(x::Int64)" in result.error and result.stderr == ""


@pytest.mark.integration
@needs_julia
async def test_reset_and_restart_clear_state() -> None:
    async with JuliaKernel(KernelConfig()) as k:
        await k.eval("y = 7")
        await k.reset()
        assert (await k.eval("@isdefined(y)")).output == "false"

        await k.eval("z = 9")
        await k.restart()
        assert k.running
        assert (await k.eval("@isdefined(z)")).output == "false"


@pytest.mark.integration
@needs_julia
async def test_ccall_output_is_captured() -> None:
    """Output written by C code (fd 1, bypassing Julia's IO) is still captured.

    The server redirects the fds themselves (dup2), so printf from a solver's C
    or Fortran dependency lands in the eval's output like any println.
    """
    async with JuliaKernel(KernelConfig()) as k:
        r = await k.eval(
            'ccall(:printf, Cint, (Cstring,), "from-c\\n"); Libc.flush_cstdio(); nothing'
        )
        assert r.error is None
        assert "from-c" in r.output


@pytest.mark.integration
@needs_julia
async def test_interrupt_during_heavy_printing_repeatedly() -> None:
    """A call that floods its output is stopped, and the session stays in step.

    Repeated because an interrupt that misses the eval is a race, not a certainty.
    Stopped as the app does it: by itself, a SIGINT that finds Julia's thread at a
    garbage collection can crash the process on macOS.
    """
    async with JuliaKernel(KernelConfig()) as k:
        for i in range(3):
            task = asyncio.create_task(k.eval("for i in 1:10_000_000; println(i); end"))
            await asyncio.sleep(0.4)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=15)
            assert k.cancel_preserved_state, f"iteration {i}: the session was lost"
            clean = await asyncio.wait_for(k.eval('"clean"'), timeout=15)
            assert clean.value_repr == '"clean"', f"iteration {i}: protocol out of sync"


@pytest.mark.integration
@needs_julia
async def test_background_task_output_stays_out_of_the_result() -> None:
    """Output printed by a task after its eval returned isn't in that result."""
    async with JuliaKernel(KernelConfig()) as k:
        r = await k.eval('@async (sleep(0.6); println("LATE")); nothing')
        assert "LATE" not in r.output
        await asyncio.sleep(1.0)  # the stray print lands while idle, into the log
        assert (await k.eval("1 + 1")).value_repr == "2"


@pytest.mark.integration
@needs_julia
async def test_killed_process_surfaces_as_error_not_a_hang(tmp_path: Path) -> None:
    """If the process dies mid-eval, the blocked eval wakes with a clean error.

    The connection poisons the pending eval's future when the control socket or
    the process pipes close, so the await raises instead of hanging forever. The
    error names the exit status and points at the log, because "the kernel
    exited" alone leaves the caller guessing between a crash and a kill.
    """
    log = tmp_path / "julia.log"
    async with JuliaKernel(KernelConfig(stderr_file=log)) as k:
        task = asyncio.create_task(k.eval("sleep(60)"))
        await asyncio.sleep(0.5)
        assert k._proc is not None
        k._proc.kill()  # hard kill mid-eval, not a survivable SIGINT
        with pytest.raises(RuntimeError) as excinfo:
            await task
        assert not k.running
        message = str(excinfo.value)
        assert "exited unexpectedly" in message
        assert ("SIGKILL" in message) or ("exit code" in message)  # Windows has no signals
        assert str(log) in message

        # The next call is the one a user is most likely to see, since a death
        # often lands under a tool call they have already moved on from; it has
        # to explain itself too, not just report that nothing is running.
        with pytest.raises(RuntimeError) as later:
            await k.eval("1 + 1")
        assert ("SIGKILL" in str(later.value)) or ("exit code" in str(later.value))


# ---- after an eval, and what the code displays ------------------------------


@pytest.mark.integration
@needs_julia
async def test_code_can_ask_to_be_called_after_each_eval() -> None:
    async with JuliaKernel() as k:
        await k.eval("seen = Any[]; push!(AFTER_EVAL, v -> push!(seen, v)); nothing")
        await k.eval("x = 1")
        await k.eval("x + 41")
        await k.eval('error("no")')
        # Each eval's hook is given its value, and nothing for one that threw.
        assert (await k.eval("repr(seen[1:4])")).value_repr == '"Any[nothing, 1, 42, nothing]"'

        # What a hook prints belongs to the eval it ran after, and one that
        # fails says so there without ending the session.
        await k.eval(
            'empty!(AFTER_EVAL); push!(AFTER_EVAL, v -> println("after ", v), v -> error("broke"))'
        )
        r = await k.eval('println("in"); 7')
        assert r.error is None and r.value_repr == "7"
        assert r.stdout == "in\nafter 7" and "broke" in r.stderr
        await k.eval("empty!(AFTER_EVAL)")
        assert (await k.eval("x")).output == "1"


@pytest.mark.integration
@needs_julia
async def test_an_interrupt_reaches_a_hook_that_takes_long() -> None:
    async with JuliaKernel() as k:
        await k.eval("push!(AFTER_EVAL, v -> v == 1 && sleep(60)); nothing")
        task = asyncio.create_task(k.eval("1"))
        await asyncio.sleep(1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=15)
        assert k.cancel_preserved_state
        assert (await k.eval("21 * 2")).output == "42"  # the session lives on


@pytest.mark.integration
@needs_julia
async def test_what_the_code_displays_as_text_is_in_its_output() -> None:
    async with JuliaKernel() as k:
        r = await k.eval("display([1, 2]); 3")
        assert "2-element Vector{Int64}" in r.stdout and r.value_repr == "3"


@pytest.mark.integration
@needs_julia
async def test_the_files_named_at_launch_are_in_every_fresh_session(tmp_path: Path) -> None:
    start, broken, log = tmp_path / "start.jl", tmp_path / "broken.jl", tmp_path / "julia.log"
    start.write_text("at_start = 41\n", encoding="utf-8")
    broken.write_text('error("not this one")\n', encoding="utf-8")
    async with JuliaKernel(KernelConfig(load=(broken, start), stderr_file=log)) as k:
        assert (await k.eval("at_start + 1")).value_repr == "42"
        # One that fails is left out, and the startup log says so.
        assert "not this one" in log.read_text(encoding="utf-8")
        await k.reset()
        assert (await k.eval("at_start")).value_repr == "41"


# What Makker's figures file needs of a value is that it can be written as a
# PNG, so a type of our own stands in for a plotting package here.
_PICTURE = """
struct Picture end
Base.show(io::IO, ::MIME"image/png", ::Picture) = write(io, "a picture")
"""


@pytest.mark.integration
@needs_julia
async def test_a_picture_the_code_displays_or_ends_with_is_saved(tmp_path: Path) -> None:
    figures = tmp_path / "figures"

    def saved() -> list[Path]:
        return sorted(figures.glob("*.png"))

    config = KernelConfig(load=(FIGURES_JL,), env={"MAKKER_FIGURES": str(figures)})
    async with JuliaKernel(config) as k:
        assert (await k.eval(_PICTURE)).error is None and saved() == []
        await k.eval("Picture()")
        assert [file.read_bytes() for file in saved()] == [b"a picture"]
        # Displayed, it is saved then; what is no picture is text as before.
        r = await k.eval("display(Picture()); display([1, 2]); 3")
        assert len(saved()) == 2 and "2-element Vector{Int64}" in r.stdout
        # Displayed and then the call's value: one picture.
        await k.eval("p = Picture(); display(p); p")
        assert len(saved()) == 3
        # Code that shows its own figure says so, for the eval it is in.
        await k.eval("MakkerFigures.QUIET[] = true; display(Picture()); Picture()")
        assert len(saved()) == 3
        await k.eval("Picture()")
        assert len(saved()) == 4
        # In the order made, and nothing half written is among them.
        assert saved() == sorted(saved(), key=lambda file: file.stat().st_mtime_ns)
        assert list((figures / "part").iterdir()) == []


@pytest.mark.integration
@needs_julia
async def test_without_a_folder_for_figures_the_session_is_as_it_was() -> None:
    async with JuliaKernel(KernelConfig(load=(FIGURES_JL,))) as k:
        r = await k.eval("(length(AFTER_EVAL), length(Base.Multimedia.displays))")
        assert r.value_repr == "(0, 1)"
