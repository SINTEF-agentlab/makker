"""A supervised, persistent code session with live output and interrupt.

A ``Kernel`` owns one subprocess that runs a language's server (``server.jl``
for ``JuliaKernel``, ``server.py`` for ``PythonKernel``) and talks to it over a
single loopback-TCP control connection carrying length-prefixed frames: code
out, live output and one authoritative ``ok``/``err``/``int`` result back per
eval (see :mod:`.connection` for the framing). Output is captured *inside* the
process at the fd level, so an eval's result frame arrives only after all of
its output; completion is one event, ordered by TCP. Evaluation runs
in-process in that process, so a Julia ``Distributed`` worker pool launched
from user code uses it the normal way (the process is the cluster master). The
kernel is the supervisor: it spawns, interrupts (an ``INT`` frame, then SIGINT
on POSIX or CTRL_BREAK on Windows), and respawns the process, so a reset never
takes the surrounding session down with it. It counts the processes it
has started (``generation``), records why the latest one replaced the one
before (``last_restart``), and tells whoever asked (``on_restart``), so that what
set the last process up can set the new one up too, before other evals reach it.
The package depends on the standard library and ``psutil``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import os
import secrets
import signal
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Self

from makker.procgroup import Tree, spawn_kwargs

from .config import KernelConfig, LaunchConfig
from .connection import KernelConnection, KernelDied, KernelEnded, PendingEval
from .result import EvalResult, OnChunk, OutputChunk
from .text import render_terminal_output
from .work import WorkWatch

_SERVER_JL = Path(__file__).resolve().parent / "server.jl"
# A cancelled eval is first interrupted through the server, which wakes a waiting
# eval within milliseconds; one still running after this long is computing, and
# gets SIGINT. Every cancel of a computing eval waits this long first.
_INTERRUPT_SIGNAL_DELAY = 0.25
# After interrupting a cancelled eval we wait this long for its result frame;
# past this we treat it as wedged and restart.
_INTERRUPT_DRAIN_TIMEOUT = 10.0
# A process that computes nothing for this long after an interrupt, and whose server has
# not answered it either, is stuck, and is not waited for any longer.
_STUCK_AFTER = 5.0
# The pipes usually reach EOF a moment before the process is reaped, so allow the
# exit status a short wait rather than reporting it as unknown.
_EXIT_STATUS_TIMEOUT = 2.0
# Set while the restart callbacks run, so every task they start carries it: their
# evals set the fresh process up, and so are the ones that do not wait for that.
_SETTING_UP: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "julia_kernel_setting_up", default=False
)


class KernelStartupError(RuntimeError):
    """The kernel process died or never connected before the kernel was ready.

    Carries the diagnostic context a bare transport error throws away: what was
    launched (``details``, label to value), the tail of the process's own stderr
    (the actual error, usually a package-load failure), and where the full log
    lives.
    """

    def __init__(
        self,
        summary: str,
        *,
        language: str,
        details: dict[str, object],
        stderr_tail: str = "",
        log_file: Path | None = None,
    ) -> None:
        self.summary = summary
        self.language = language
        self.details = details
        self.stderr_tail = stderr_tail
        self.log_file = log_file
        super().__init__(self.format())

    def format(self) -> str:
        lines = [f"{self.language} failed to start before the kernel was ready: {self.summary}"]
        lines.extend(f"  {label + ':':<14} {value}" for label, value in self.details.items())
        if self.stderr_tail.strip():
            lines.append(f"  {self.language} said:")
            lines.extend(f"    {line}" for line in self.stderr_tail.strip().splitlines()[-40:])
        if self.log_file is not None:
            lines.append(f"  {'full log:':<14} {self.log_file}")
        return "\n".join(lines)


# The name a Julia kernel's startup failure was known by.
JuliaStartupError = KernelStartupError


@dataclass(frozen=True)
class KernelRestart:
    """When a fresh kernel process replaced a running one, and why."""

    at: float  # wall-clock time (``time.time()``) the fresh process was ready
    reason: str  # completes "<language> restarted because ..."


# Told of each restart; may return an awaitable that sets the fresh process up.
RestartCallback = Callable[[KernelRestart], Awaitable[object] | None]


class Kernel:
    """The supervisor of one persistent code session, whatever its language.

    A subclass names the language and says how its server is launched.
    """

    language = ""  # as written in messages: "Julia", "Python"
    interrupt_error = ""  # the error text of an interrupted eval
    answers_interrupts = False  # its server says so when it has interrupted an eval
    # How much of the process's own last output to quote back on a death; a crash
    # banner and the top of its backtrace fit, a whole solver log does not.
    death_tail_chars = 600

    def __init__(self, config: LaunchConfig) -> None:
        self._config = config
        self._proc: asyncio.subprocess.Process | None = None
        self._tree: Tree | None = None
        self._listener: socket.socket | None = None
        self._conn: KernelConnection | None = None
        self._watch_task: asyncio.Task[None] | None = None
        self._stderr_fh: IO[bytes] | None = None
        self._token = ""
        self._lock = asyncio.Lock()
        self._evals = 0  # running or waiting for the lock
        self._work = WorkWatch(lambda: self._proc.pid if self.running else None)
        self._cancel_preserved_state = True
        self._generation = 0
        self._last_restart: KernelRestart | None = None
        # What a restart that ended a stopped call has to say, read once by
        # whoever reports it: nobody asked for that restart.
        self.lost_note: str | None = None
        self._restart_callbacks: list[RestartCallback] = []
        # What the callbacks are doing to set the fresh process up; other evals wait.
        self._setups: list[asyncio.Future[object]] = []
        # Set when the kernel is closed: a cancelled eval's recovery that ends
        # after that starts no process again.
        self._closed = False

    # ---- lifecycle ---------------------------------------------------------

    async def __aenter__(self) -> Self:
        self._closed = False
        await self._spawn()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self._closed = True
        await self._teardown(graceful=True)

    @property
    def running(self) -> bool:
        return (
            self._proc is not None
            and self._proc.returncode is None
            and self._conn is not None
            and not self._conn.closed.is_set()
        )

    @property
    def busy(self) -> bool:
        """Whether an eval is running or waiting for its turn.

        Work nobody waits on (a plot re-fit) checks this to run only on an idle
        kernel, so that a deadline it sets counts its own time, not the queue's.
        """
        return self._evals > 0

    def quiet_for(self) -> float:
        """For how many seconds the process has computed nothing and printed nothing
        while an eval runs: it waits for something, or is stuck. 0 with none running."""
        return self._work.quiet_for()

    @property
    def generation(self) -> int:
        """How many processes this kernel has started; a change means the
        session's state (variables, packages, live plots) was lost."""
        return self._generation

    @property
    def last_restart(self) -> KernelRestart | None:
        """Why and when the current process replaced the one before, if it did."""
        return self._last_restart

    def on_restart(self, callback: RestartCallback) -> Callable[[], None]:
        """Call ``callback`` each time a fresh process replaces the running one.

        Whether ``reset``, ``restart`` or a cancelled eval's recovery started it,
        the callback gets the ``KernelRestart`` once the new process is ready,
        before the call that restarted it returns. It must not block: work for the
        new process goes in a task. To set the new process up before anything else
        runs on it, return an awaitable that finishes once that is done: other
        evals wait for it, even those queued before the restart, while the evals
        of the tasks the callback started go ahead.
        Returns a function that removes the callback.
        """
        self._restart_callbacks.append(callback)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._restart_callbacks.remove(callback)

        return remove

    async def reset(self) -> EvalResult:
        """Respawn a fresh process (cooperative; never raises)."""
        with contextlib.suppress(BaseException):
            await self._teardown(graceful=True)
        await self._spawn()
        self._restarted("it was reset")
        return EvalResult(output=f"{self.language} restarted with a fresh session.")

    async def restart(self, reason: str = "it was restarted") -> None:
        """Force the process down (SIGKILL) and respawn, ignoring responsiveness.

        ``reason`` completes "<language> restarted because ..." in ``last_restart``.
        """
        await self._teardown(graceful=False)
        await self._spawn()
        self._restarted(reason)

    def _restarted(self, reason: str) -> None:
        """Record why the fresh process replaced the last one, and tell the callbacks."""
        restart = KernelRestart(time.time(), reason)
        self._last_restart = restart
        self.lost_note = None
        token = _SETTING_UP.set(True)
        try:
            for callback in list(self._restart_callbacks):
                try:
                    setup = callback(restart)
                    if setup is not None:
                        self._setups.append(asyncio.ensure_future(setup))
                except Exception as exc:
                    # The restart has happened either way; a broken callback is
                    # reported the way asyncio reports one, and the rest still hear.
                    asyncio.get_running_loop().call_exception_handler(
                        {
                            "message": f"a {self.language} restart callback failed",
                            "exception": exc,
                        }
                    )
        finally:
            _SETTING_UP.reset(token)

    def _setting_up(self) -> bool:
        """Whether a fresh process is being set up, by work this task is not part of."""
        if _SETTING_UP.get():
            return False
        self._setups = [setup for setup in self._setups if not setup.done()]
        return bool(self._setups)

    async def interrupt(self) -> bool:
        """Try to soft-interrupt the running eval; return whether a signal was sent.

        The eval cancels as the language's interrupt exception while the session
        and its loaded state survive. On POSIX that's SIGINT to the kernel's own
        process group (``start_new_session`` isolated it from ours). On Windows
        there is no per-process SIGINT, but ``CTRL_BREAK_EVENT`` to the kernel's
        process group (created via ``CREATE_NEW_PROCESS_GROUP``) reaches the
        server's handler (Julia's console handler with ``exit_on_sigint(false)``,
        Python's ``SIGBREAK`` handler), which delivers the same catchable
        exception rather than killing the process. Both stay off our own process
        group, so the agent is never hit.

        Returns ``False`` only if no signal could be sent (e.g. no console to
        target on Windows); the caller then restarts to stop a runaway eval.
        """
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return False
        with contextlib.suppress(ProcessLookupError, OSError, NotImplementedError, ValueError):
            if os.name == "nt":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                # The whole process group, not just the master: the processes
                # the code started (Distributed workers of an ensemble, a
                # simulator run as a child) must see the interrupt too, or a
                # compute-bound one outlives the drain window and forces a
                # full restart. ``start_new_session`` made the kernel its own
                # group leader, so pgid == pid.
                os.killpg(proc.pid, signal.SIGINT)
            return True
        return False

    # ---- evaluation --------------------------------------------------------

    async def eval(self, code: str, on_chunk: OnChunk | None = None) -> EvalResult:
        """Evaluate ``code`` in the persistent session.

        ``on_chunk`` (optional) receives :class:`OutputChunk` fragments live as
        the eval produces them; the returned :class:`EvalResult` carries the full
        cleaned output plus the structured value/error.
        """
        if self._proc is None:
            raise RuntimeError(f"{type(self).__name__} must be used inside an `async with` block")
        self._evals += 1
        if self._evals == 1:
            self._work.start()
        try:
            while True:
                while self._setting_up():
                    await asyncio.wait(self._setups)
                result = await self._eval_locked(code, on_chunk)
                if result is not None:
                    return result
        finally:
            self._evals -= 1
            if not self._evals:
                self._work.stop()

    async def _eval_locked(self, code: str, on_chunk: OnChunk | None) -> EvalResult | None:
        async with self._lock:
            # A restart while this waited for the lock may have begun setting the
            # fresh process up, which goes first: ``None`` to wait for it and queue
            # again.
            if self._setting_up():
                return None
            # Checked under the lock: an eval queued behind a cancelled one can find
            # that the cancel's recovery restarted the process, with a new connection.
            if not self.running:
                # Every call after a death lands here, so it explains itself the same
                # way the one that witnessed the death does; otherwise only the first
                # caller learns why and the rest see a bare "not running".
                raise await self._explain_death(
                    KernelDied(f"the {self.language} kernel exited unexpectedly"), self._conn
                )
            conn = self._conn
            assert conn is not None

            def heard(chunk: OutputChunk) -> None:
                self._work.heard()
                if on_chunk is not None:
                    on_chunk(chunk)

            pending = conn.begin_eval(heard)
            try:
                await conn.send_exec(pending, code)
                # Waited for apart: cancelling this task must not cancel the result
                # slot itself; the recovery below still needs the result frame to
                # land in it (a cancelled future could never be resolved).
                await asyncio.wait({pending.future})
                status, payload = pending.future.result()
            except KernelDied as exc:
                raise await self._explain_death(exc, conn) from None
            except (ConnectionError, OSError) as exc:
                # A torn control socket mid-send or while waiting for the result frame
                # is operationally the same as the kernel dying: callers need the
                # supervised process context, not a bare socket error.
                raise await self._explain_death(
                    KernelDied(f"control connection failed ({type(exc).__name__}: {exc})"), conn
                ) from None
            except asyncio.CancelledError:
                # The caller was cancelled mid-eval. Interrupt the eval and wait
                # for its one result frame so the session stays usable, rather
                # than restarting. Shielded, and waited for to its end, so that no
                # further cancellation cuts the recovery itself short.
                recovery = asyncio.ensure_future(self._recover_from_cancel(pending))
                while not recovery.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.shield(recovery)
                raise
            finally:
                conn.end_eval(pending)
                if pending.future.done() and not pending.future.cancelled():
                    pending.future.exception()  # seen, also where a restart ended it
        return self._build_result(status, payload, pending)

    async def _explain_death(self, exc: KernelDied, conn: KernelConnection | None) -> KernelDied:
        """Restate a kernel death with the exit status and the process's last output.
        ``conn`` is the connection the eval had: one that is no longer this kernel's was
        taken down on purpose.

        The transport only knows that the connection went away, which leaves a
        crash, an out-of-memory kill and a plain exit indistinguishable to the
        caller even though each needs a different response. The supervisor owns
        the process, so it can say which one happened and quote the output that
        came just before.
        """
        if conn is None or conn is not self._conn:
            how = "closed" if self._closed else "started again"
            return KernelEnded(f"the {self.language} session was {how} before this was done")
        proc = self._proc
        code = proc.returncode if proc is not None else None
        if proc is not None and code is None:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_EXIT_STATUS_TIMEOUT):
                    code = await proc.wait()
        parts = [f"{exc}: {describe_exit(code)}"]
        tail = conn.stderr_tail.decode("utf-8", "replace").strip()
        if tail:
            parts.append(f"{self.language}'s last output:\n{tail[-self.death_tail_chars :]}")
        if self._config.stderr_file is not None:
            parts.append(f"Full log: {self._config.stderr_file}")
        return KernelDied("\n".join(parts))

    async def _recover_from_cancel(self, pending: PendingEval) -> None:
        """Leave the session usable after an eval was cancelled mid-flight.

        If the eval is still running (its future is unresolved), interrupt it and
        wait for its result frame; the connection drops that stale result. The
        interrupt comes in two steps. The server is asked first (an ``INT``
        frame): it wakes a waiting eval with the exception itself, which SIGINT
        cannot be relied on to do: SIGINT lands in whichever task is current on
        the eval's thread, and while the eval waits, that can be any other task
        running there (see server.jl). An eval still going after
        ``_INTERRUPT_SIGNAL_DELAY`` is computing, which only the signal reaches,
        unless the server says it has interrupted it: then it is cleaning up.
        One that goes on all the same has caught the interrupt, as a loop does that
        tries each case, and is interrupted once more. If the signal can't be sent,
        the eval ignores that too, the process is stuck or dies, fall back to a restart
        (the only case where REPL state is lost): a running solve we can't interrupt
        must not be left to keep going.
        """
        for _ in range(2):  # code that caught the first one and went on gets another
            if not await self._interrupt_eval(pending):
                await self._restart_after_cancel("a cancelled evaluation could not be interrupted")
                return
            if await self._drained(pending) is not False:
                break
        if pending.future.done() and pending.future.exception() is None:
            self._cancel_preserved_state = True
        else:
            await self._restart_after_cancel("a cancelled evaluation did not stop")

    async def _drained(self, pending: PendingEval) -> bool | None:
        """Wait for an interrupted eval to end: whether it did, ``None`` when the
        process is stuck and another interrupt would not reach it either."""
        begun = time.monotonic()
        while (waited := time.monotonic() - begun) < _INTERRUPT_DRAIN_TIMEOUT:
            await asyncio.wait({pending.future}, timeout=0.5)
            if pending.future.done():
                return True
            unanswered = self.answers_interrupts and not pending.interrupted.done()
            if unanswered and min(waited, self.quiet_for()) > _STUCK_AFTER:
                return None
        return False

    async def _interrupt_eval(self, pending: PendingEval) -> bool:
        """Interrupt a running eval, in the two steps above. ``False`` when neither
        the server nor a signal could reach it."""
        conn = self._conn
        if not pending.future.done() and conn is not None:
            pending.interrupted = asyncio.get_running_loop().create_future()
            with contextlib.suppress(Exception):
                await conn.send_interrupt(pending)
            await asyncio.wait(
                {pending.future, pending.interrupted},
                timeout=_INTERRUPT_SIGNAL_DELAY,
                return_when=asyncio.FIRST_COMPLETED,
            )
        # `or` short-circuits, so interrupt() is only attempted while the eval is
        # still running and the server has not reached it.
        reached = pending.future.done() or pending.interrupted.done()
        return reached or await self.interrupt()

    async def _restart_after_cancel(self, reason: str) -> None:
        self._cancel_preserved_state = False
        with contextlib.suppress(Exception):
            await self.restart(reason)
            self.lost_note = (
                f"{self.language} was restarted, since a call that was stopped would not "
                "end. The variables and loaded packages it held are gone."
            )

    @property
    def cancel_preserved_state(self) -> bool:
        """Whether the last cancelled eval kept REPL state (vs. forced a restart)."""
        return self._cancel_preserved_state

    def _build_result(self, status: str, payload: bytes, pending: PendingEval) -> EvalResult:
        out = render_terminal_output(bytes(pending.out).decode("utf-8", "replace"))
        err = render_terminal_output(bytes(pending.err).decode("utf-8", "replace"))
        text = payload.decode("utf-8", "replace")
        # REPL-style text the user code produced, whatever the outcome: stdout, then
        # stderr under a heading. On ok this gets the value's repr appended; on an
        # error or interrupt it is the output printed before the eval stopped, kept
        # so the caller can surface it next to the error.
        parts: list[str] = []
        if out.strip():
            parts.append(out.rstrip("\n"))
        if err.strip():
            parts.append("[stderr]\n" + err.rstrip("\n"))
        if pending.omitted:
            dropped = " and ".join(
                f"{count:,} bytes of {stream}" for stream, count in sorted(pending.omitted.items())
            )
            parts.append(
                f"[note: the output exceeded the capture buffer; {dropped} were "
                "omitted from the middle (the start and the end are kept)]"
            )
        if status == "int":
            return EvalResult(
                output="\n".join(parts),
                error=self.interrupt_error,
                stdout=out,
                stderr=err,
                interrupted=True,
            )
        if status == "err":
            return EvalResult(output="\n".join(parts), error=text, stdout=out, stderr=err)
        # ok; append the value's repr.
        if text:
            parts.append(text)
        return EvalResult(
            output="\n".join(parts),
            value_repr=text or None,
            stdout=out,
            stderr=err,
        )

    # ---- spawn / teardown --------------------------------------------------

    async def _spawn(self) -> None:
        if self._closed:
            raise RuntimeError(f"the {self.language} kernel was closed")
        loop = asyncio.get_running_loop()

        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(1)
        self._listener.setblocking(False)
        port = self._listener.getsockname()[1]
        self._token = secrets.token_hex(16)

        if self._config.stderr_file is not None:
            self._config.stderr_file.parent.mkdir(parents=True, exist_ok=True)
            _keep_previous_log(self._config.stderr_file)
            self._stderr_fh = open(self._config.stderr_file, "wb")  # noqa: SIM115

        command, args, env = self._build_launch(port)
        # Put the kernel in its own process group so an interrupt targets only it,
        # never the agent. POSIX: a new session (setsid) for SIGINT. Windows:
        # CREATE_NEW_PROCESS_GROUP, which is what lets CTRL_BREAK_EVENT reach this
        # child (and its Distributed workers) without hitting our console.
        try:
            self._proc = await asyncio.create_subprocess_exec(
                command,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self._config.cwd) if self._config.cwd is not None else None,
                env=env,
                **spawn_kwargs(),
            )
        except OSError as exc:
            await self._teardown(graceful=False)  # close the listener / stderr log we opened
            cwd = self._config.cwd
            if cwd is not None and not Path(cwd).is_dir():
                why = f"the folder {cwd} does not exist"
            elif isinstance(exc, FileNotFoundError):
                why = f"`{command}` is not on PATH"
            else:
                why = str(exc)
            raise self._startup_error(why, log=False) from exc
        # What the kernel's code starts (a simulator, a pool's workers, the
        # processes Julia compiles in) ends with it, and with this process too.
        self._tree = Tree(self._proc.pid)

        assert self._proc.stdout is not None and self._proc.stderr is not None
        self._conn = KernelConnection(
            self._proc.stdout,
            self._proc.stderr,
            stderr_fh=self._stderr_fh,
            language=self.language,
        )
        self._watch_task = asyncio.create_task(self._watch_proc(self._proc, self._tree, self._conn))

        try:
            conn = await self._accept_control(loop, port)
            await self._conn.attach_control(conn)
            await self._await_ready()
        except KernelStartupError:
            await self._teardown(graceful=False)
            raise
        except BaseException as exc:
            error = self._startup_error(
                f"the {self.language} process exited before it was ready "
                f"(see {self.language} output below)"
            )
            await self._teardown(graceful=False)
            raise error from exc
        if self._closed:  # closed while this started
            await self._teardown(graceful=False)
            raise RuntimeError(f"the {self.language} kernel was closed")
        self._generation += 1

    async def _accept_control(self, loop: asyncio.AbstractEventLoop, port: int) -> socket.socket:
        assert self._listener is not None and self._conn is not None
        accept = asyncio.ensure_future(loop.sock_accept(self._listener))
        dead = asyncio.ensure_future(self._conn.closed.wait())
        done, _ = await asyncio.wait(
            {accept, dead},
            timeout=self._config.startup_timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if accept not in done:
            accept.cancel()
            dead.cancel()
            why = (
                f"the {self.language} process exited"
                if self._conn.closed.is_set()
                else "timed out connecting"
            )
            raise self._startup_error(f"{why} before the control channel came up")
        dead.cancel()
        conn, _ = accept.result()
        return conn

    async def _await_ready(self) -> None:
        assert self._conn is not None
        try:
            # The accept above is timed, but a client that connects and then
            # stays silent would otherwise hold startup forever (the listener
            # accepts exactly one connection, first come first served).
            async with asyncio.timeout(self._config.startup_timeout):
                token = await self._conn.ready_token()
        except TimeoutError:
            raise self._startup_error("timed out waiting for the control handshake") from None
        if token != self._token:
            raise self._startup_error("the control handshake failed (token mismatch)", log=False)

    async def _watch_proc(
        self, proc: asyncio.subprocess.Process, tree: Tree, conn: KernelConnection
    ) -> None:
        with contextlib.suppress(Exception):
            await proc.wait()
        # A kernel that left by itself (`exit()`, a crash, the OOM killer) leaves
        # what its code started behind: ended now, while its group still has the
        # kernel's id, since nothing reaches them once the session moves on.
        await _end_what_it_started(tree)
        conn.closed.set()

    async def _teardown(self, *, graceful: bool) -> None:
        proc = self._proc
        # Let go of at once: an eval that this ends tells by it that nothing crashed.
        conn, self._conn = self._conn, None
        if proc is not None and proc.returncode is None:
            if graceful and conn is not None and conn.has_control:
                conn.close_control()  # clean EOF exit for the server
                with contextlib.suppress(TimeoutError, Exception):
                    await asyncio.wait_for(proc.wait(), timeout=5)
            if self._tree is not None:
                await _end_what_it_started(self._tree)
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError, OSError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
        if self._watch_task is not None:
            self._watch_task.cancel()
            with contextlib.suppress(BaseException):
                await self._watch_task
            self._watch_task = None
        if conn is not None:
            await conn.aclose()
        if self._listener is not None:
            with contextlib.suppress(Exception):
                self._listener.close()
            self._listener = None
        if self._stderr_fh is not None:
            with contextlib.suppress(Exception):
                self._stderr_fh.close()
            self._stderr_fh = None
        if self._tree is not None:
            self._tree.close()
            self._tree = None
        self._proc = None
        self._token = ""

    def _startup_error(self, summary: str, *, log: bool = True) -> KernelStartupError:
        """The startup failure ``summary`` with what was launched; with the
        process's own last output and its log too, unless ``log`` is off (a
        failure that output says nothing about)."""
        tail = ""
        if log and self._conn is not None:
            tail = self._conn.stderr_tail.decode("utf-8", "replace")
        return KernelStartupError(
            summary,
            language=self.language,
            details=self._startup_details(),
            stderr_tail=tail,
            log_file=self._config.stderr_file if log else None,
        )

    def _startup_details(self) -> dict[str, object]:
        """What was launched, label to value, for a startup failure."""
        raise NotImplementedError

    def _build_launch(self, port: int) -> tuple[str, list[str], dict[str, str]]:
        """The command, its arguments and the environment of the kernel process."""
        raise NotImplementedError

    def _launch_env(self) -> dict[str, str]:
        """The inherited environment with the config's changes and the token."""
        cfg = self._config
        env = {key: value for key, value in os.environ.items() if key not in cfg.env_remove}
        if cfg.env:
            env.update(cfg.env)
        env["JK_TOKEN"] = self._token
        return env


class JuliaKernel(Kernel):
    """A ``JuliaSession``-compatible persistent Julia runtime."""

    language = "Julia"
    interrupt_error = "InterruptException: evaluation was interrupted"
    answers_interrupts = True
    _config: KernelConfig

    def __init__(self, config: KernelConfig | None = None) -> None:
        super().__init__(config or KernelConfig())

    def _startup_details(self) -> dict[str, object]:
        project = self._config.julia_project
        return {"julia": self._config.julia_executable, "julia project": project or "(default)"}

    def _build_launch(self, port: int) -> tuple[str, list[str], dict[str, str]]:
        cfg = self._config
        args: list[str] = []
        if cfg.julia_project is not None:
            args.append(f"--project={cfg.julia_project}")
        if cfg.sysimage is not None:
            args.append(f"--sysimage={cfg.sysimage}")
        args.append(f"--threads={_thread_flag(cfg.threads)}")
        args.extend(cfg.extra_args)
        args.extend([str(_SERVER_JL), str(port), *map(str, cfg.load)])
        return cfg.julia_executable, args, self._launch_env()


async def _end_what_it_started(tree: Tree) -> None:
    """End the programs a kernel's code started, and the kernel if it still runs.

    A simulator run as a child or the workers of a pool are in the kernel's
    tree, and nothing else ends them: they would go on computing, and writing
    into the project, behind the fresh session. Called as soon as the kernel is
    gone too: the tree outlives its head (a POSIX group, a Windows job), so this
    reaches them after a clean exit as well.
    """
    with contextlib.suppress(OSError):
        await asyncio.to_thread(tree.kill)


def _keep_previous_log(log: Path) -> None:
    """Move the last process's log aside (``<stem>.prev<suffix>``) before a respawn
    starts a fresh one, so that why the last process went away stays readable."""
    with contextlib.suppress(OSError):
        if log.stat().st_size > 0:
            os.replace(log, log.with_name(f"{log.stem}.prev{log.suffix}"))


def describe_exit(code: int | None) -> str:
    """How the process ended, in the terms of whichever platform ended it.

    Public because the kernel is not the only place that has to explain a dead
    Julia: the system-image build reports one too, and a crash should read the
    same way whichever of them saw it.

    POSIX reports a signal as a negative code; SIGKILL is called out because the
    common source of one nobody sent is the out-of-memory killer. Windows has no
    signals and encodes a fault in the status itself, so a large code is also
    given in hex, the form its documentation and search results use.
    """
    if code is None:
        return "exit status unknown"
    if code < 0:
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = f"signal {-code}"
        if -code == getattr(signal, "SIGKILL", None):
            return f"killed by {name}, usually the system out-of-memory killer"
        return f"killed by {name}, which normally means a crash inside native code"
    if code > 0xFF:
        return f"exit code {code} (0x{code:08X}), which normally means a crash inside native code"
    return f"exit code {code}"


def _thread_flag(threads: str | None) -> str:
    """The ``--threads`` value, always with two interactive threads.

    The server runs its eval loop on the first and its output pumps on the default
    pool; SIGINT delivery relies on that separation (a pump sharing the eval's
    thread could swallow the InterruptException). The second is for tasks that
    must answer while an eval computes, such as a live figure's, and runs nothing
    else. So a plain count N (or ``auto``) becomes ``N,2``; an explicit ``N,M`` is
    respected as given.
    """
    if threads is None:
        return "1,2"
    if "," in threads:
        return threads
    return f"{threads},2"
