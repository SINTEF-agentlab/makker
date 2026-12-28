"""Holds the running sessions and stands new ones up on request.

The manager maps a session id to its ``SessionHost``. New sessions are built by
a *host factory*, which defaults to standing up a real session in the
folder asked for. Tests inject a factory that returns a host wrapping fakes,
so the server can be exercised without a Julia kernel or a model.

Each live host holds a Julia kernel (a real OS process, hundreds of MB) and a
SQLite checkpointer open, so the registry is bounded: it keeps the most recently
created/resumed sessions and closes the rest (LRU). Without this, browsing back
through history — each resume stands up a fresh host — would accumulate kernels
until the server stops. A closed session stays fully resumable; only its live
kernel is reclaimed.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from makker.agent.stack import import_agent_stack

if TYPE_CHECKING:
    from makker.plugins.base import Plugin
    from makker.session_host import SessionHost

HostFactory = Callable[..., Awaitable["SessionHost"]]

# How many live sessions (and so Julia kernels) to keep at once. A single user
# works in one session at a time; a few extra cover quickly flipping between
# recent chats. The oldest beyond this are closed (and stay resumable on disk).
#
# The cap exists because each live session holds its REPL processes, and a
# Julia one with a reservoir workload is one to two gigabytes resident before
# it simulates anything. Raise it (MAKKER_MAX_LIVE_SESSIONS, or the user config's
# ``max_live_sessions``) when there is memory to spare and you flip between more
# chats than this; the cost of being wrong is only that a resume restarts the REPLs.
DEFAULT_MAX_LIVE = 4
MAX_LIVE_ENV_VAR = "MAKKER_MAX_LIVE_SESSIONS"


def max_live_from_env() -> int | None:
    """The env override when it is a positive integer. A bad value is ignored
    rather than fatal: the server starting with the default beats it refusing to
    start over a typo in an optional tuning knob."""
    try:
        value = int(os.environ.get(MAX_LIVE_ENV_VAR, ""))
    except ValueError:
        return None
    return value if value > 0 else None


# How long a session opened for a page is kept for it to connect. Without this, tabs
# that open together past the cap close each other's sessions, over and over.
CONNECT_WITHIN_S = 10.0


def _configured_max_live() -> int:
    """The cap as it is set now: a change in the settings counts from the next chat."""
    from makker.user_config import load_user_config

    if (value := max_live_from_env()) is not None:
        return value
    try:
        return load_user_config().max_live_sessions or DEFAULT_MAX_LIVE
    except (OSError, ValueError):  # a config that cannot be read is said elsewhere
        return DEFAULT_MAX_LIVE


class SessionBusyError(RuntimeError):
    """An operation needed an idle session, but a connection is attached to it,
    it is changing its plugins or tools (``changing``), or jobs that end with
    it still run or messages wait in its queue (``jobs``)."""

    def __init__(self, session_id: str, *, changing: bool = False, jobs: bool = False) -> None:
        super().__init__(session_id)
        self.changing = changing
        self.jobs = jobs


def busy_detail(exc: SessionBusyError) -> str:
    """Why the session cannot be closed now, for the user."""
    if exc.changing:
        return "This session is changing its plugins or tools. Try again when that is done."
    if exc.jobs:
        return "This session has jobs or messages left. Stop the session, or let them finish."
    return "This session is open in another window."


@dataclass(frozen=True)
class SessionLaunchDefaults:
    """Server-wide knobs applied to every session a host factory stands up.

    These are fixed when ``makker web`` launches (one folder, one Julia
    environment), unlike the model and approval policy which a request can
    override per session. Empty/None means "use the session's own default".
    """

    julia_project: Path | None = None
    threads: str | None = None
    add_dirs: tuple[Path, ...] = ()
    ephemeral_memory: bool = False
    sysimage: bool | None = None
    mcp: bool = True
    mcp_config: tuple[Path, ...] = ()
    # Public URL prefix (e.g. ``/restricted``); see ``Session.base_path``.
    base_path: str = ""


def make_host_factory(defaults: SessionLaunchDefaults | None = None) -> HostFactory:
    """A real host factory that bakes in the server's launch defaults.

    The manager stays generic (it forwards only the per-request fields); the
    launch-wide knobs ride along in this closure, so neither the manager nor a
    test factory needs to know about them.
    """
    launch = defaults or SessionLaunchDefaults()

    async def factory(
        *,
        model: str | None,
        approval_mode: str | None,
        workspace: Any | None,
        resume: bool,
        session_id: str | None,
        plugins: Sequence[Plugin],
    ) -> SessionHost:
        await asyncio.to_thread(import_agent_stack, model)
        from makker.paths import workspace_root
        from makker.session_host import SessionHost

        # A Julia project and added folders named at the launch are for the
        # folder the server was started in, not for another project.
        here = workspace is None or Path(workspace).resolve() == workspace_root()
        julia_project = launch.julia_project if here else None
        host = await SessionHost.start(
            surface="web",
            model=model,
            approval_mode=approval_mode,
            workspace=workspace,
            resume=resume,
            session_id=session_id,
            attended=True,
            plugins=plugins,
            julia_project=julia_project,
            threads=launch.threads,
            add_dirs=launch.add_dirs if here else (),
            ephemeral_memory=launch.ephemeral_memory,
            sysimage=launch.sysimage,
            mcp=launch.mcp,
            mcp_config=launch.mcp_config,
        )
        host.session.base_path = launch.base_path
        return host

    return factory


_default_host_factory = make_host_factory()


class SessionManager:
    """Registry of running ``SessionHost``s, keyed by session id."""

    def __init__(
        self, *, host_factory: HostFactory | None = None, max_live: int | None = None
    ) -> None:
        self._host_factory = host_factory or _default_host_factory
        # Insertion order is recency: a (re)registered host moves to the end, so
        # the front is the least recently created/resumed and is evicted first.
        self._hosts: OrderedDict[str, SessionHost] = OrderedDict()
        self._lock = asyncio.Lock()
        self._fixed_max_live = max_live
        # Sessions being stood up right now: not registered yet, but already
        # preparing the Julia environment and starting a kernel.
        self._starting = 0
        # Resumes in flight, by session id; see ``resume``.
        self._resuming: dict[str, asyncio.Future[SessionHost]] = {}
        # Until when a session is kept for the page that has just opened it.
        self._expected: dict[str, float] = {}
        # Sessions off the list whose REPLs and database are still closing.
        self._closing: dict[str, asyncio.Task[None]] = {}

    @property
    def _max_live(self) -> int:
        fixed = self._fixed_max_live
        return _configured_max_live() if fixed is None else max(1, fixed)

    async def create(
        self,
        *,
        model: str | None = None,
        approval_mode: str | None = None,
        workspace: Any | None = None,
        plugins: Sequence[Plugin] = (),
    ) -> SessionHost:
        return await self._stand_up(None, model, approval_mode, workspace, plugins)

    async def resume(
        self,
        session_id: str,
        *,
        model: str | None = None,
        approval_mode: str | None = None,
        workspace: Any | None = None,
        plugins: Sequence[Plugin] = (),
    ) -> SessionHost:
        """Stand ``session_id`` up from disk; a resume already under way is joined.

        Two at once (two tabs, or a retry while the first still prepares the
        environment) would start two kernels, and registering the second would
        close the first under whichever socket had attached to it.
        """
        task = self._resuming.get(session_id)
        if task is None:
            task = asyncio.ensure_future(
                self._stand_up(session_id, model, approval_mode, workspace, plugins)
            )
            self._resuming[session_id] = task
            task.add_done_callback(lambda _t: self._resuming.pop(session_id, None))
        # Shielded: a caller that goes away (a closed tab) leaves the resume to finish.
        return await asyncio.shield(task)

    async def _stand_up(self, session_id, model, approval_mode, workspace, plugins) -> SessionHost:
        """Start a host, a new session's or ``session_id``'s from disk, and register it."""
        self._starting += 1
        try:
            if session_id is not None:
                await self._closed(session_id)
            host = await self._host_factory(
                model=model,
                approval_mode=approval_mode,
                workspace=workspace,
                resume=session_id is not None,
                session_id=session_id,
                plugins=plugins,
            )
        finally:
            self._starting -= 1
        await self._register(host)
        return host

    async def _register(self, host: SessionHost) -> None:
        """Add ``host`` as the most-recent session, then close any it displaces.

        A host already registered under this id (a re-resume) is replaced and the
        stale one closed, and anything beyond ``max_live`` is evicted oldest-first,
        but for a host in use: one a client is connected to or is about to, one
        still running a turn after its connection went away or waiting for an
        approval, and one whose study is being written or whose jobs still run (they
        would end with it). If every live host is, the cap is exceeded rather than
        killing one. Kernels are torn down outside the lock so a slow shutdown can't
        block other sessions; eviction never raises (a closed kernel stays resumable
        on disk).
        """
        to_close: list[asyncio.Task[None]] = []
        async with self._lock:
            stale = self._hosts.get(host.session_id)
            if stale is not None and stale is not host:
                to_close.append(self._retire(stale))
            self._hosts[host.session_id] = host
            self._hosts.move_to_end(host.session_id)  # newest → most-recently-used end
            most, now = self._max_live, time.monotonic()
            self._expected = {sid: end for sid, end in self._expected.items() if end > now}
            while len(self._hosts) > most:
                victim = next(
                    (
                        h
                        for h in self._hosts.values()
                        if not (
                            h.attached
                            or h.busy
                            or h.changing
                            or h.holds_work
                            or h.awaits_approval
                            or h.writing_study
                        )
                        and h is not host
                        and h.session_id not in self._expected
                    ),
                    None,
                )
                if victim is None:  # everything else is in use; keep them all
                    break
                to_close.append(self._retire(victim))
            self._expected[host.session_id] = now + CONNECT_WITHIN_S
        await asyncio.gather(*to_close, return_exceptions=True)

    def _retire(self, host: SessionHost) -> asyncio.Task[None]:
        """Take ``host`` off the list and start closing it, in one step."""
        sid = host.session_id
        self._hosts.pop(sid, None)
        task = asyncio.ensure_future(host.aclose())
        self._closing[sid] = task

        def closed(_task: asyncio.Task[None]) -> None:
            if self._closing.get(sid) is task:
                del self._closing[sid]

        task.add_done_callback(closed)
        return task

    async def _closed(self, session_id: str) -> None:
        """Wait until ``session_id`` is no longer closing."""
        if task := self._closing.get(session_id):
            await asyncio.wait({task})

    def get(self, session_id: str) -> SessionHost | None:
        return self._hosts.get(session_id)

    async def acquire(self, session_id: str) -> SessionHost | None:
        """Claim a live host for a new connection, atomically.

        Promotes it (so a concurrent create/resume can't evict it out from under the
        connection) and attaches it, both under the lock — eviction skips attached
        hosts, so doing this in one locked step closes the window where a host fetched
        for a socket gets torn down before the socket attaches. Returns ``None`` if the
        session is not live (evicted or never created) or is already attached by
        another connection.
        """
        async with self._lock:
            host = self._hosts.get(session_id)
            if host is None or host.attached:
                return None
            host.attach()
            self._expected.pop(session_id, None)
            self._hosts.move_to_end(session_id)
            return host

    def promote(self, session_id: str) -> None:
        """Mark a live host most-recently-used, so reattaching to it protects it
        from eviction the same way a fresh create/resume would."""
        if session_id in self._hosts:
            self._hosts.move_to_end(session_id)
            self._expected[session_id] = time.monotonic() + CONNECT_WITHIN_S

    def list_ids(self) -> list[str]:
        return list(self._hosts)

    def hosts(self) -> list[SessionHost]:
        return list(self._hosts.values())

    def any_busy(self) -> bool:
        """Whether a session is starting, or any live one is running a turn or
        has jobs that would end with it."""
        return self._starting > 0 or any(
            h.busy or h.changing or h.holds_work for h in self._hosts.values()
        )

    async def close(
        self, session_id: str, *, require_idle: bool = False, end_jobs: bool = False
    ) -> bool:
        """Close and unregister a session; ``False`` if it was not registered,
        once a close already under way has ended.

        With ``require_idle`` set, refuse (raise ``SessionBusyError``) when a connection
        is attached, a turn is still running or its jobs still run, so a stray delete
        can't tear a kernel down under live work. ``end_jobs`` leaves the jobs out
        of that: the user is ending the session, and they end with it. The check
        and the pop are one atomic step under the lock, with no TOCTOU gap for a
        connection to attach in between.
        """
        async with self._lock:
            host = self._hosts.get(session_id)
            if host is not None and require_idle:
                if host.attached or host.busy or host.changing:
                    changing = host.changing and not host.attached
                    raise SessionBusyError(session_id, changing=changing)
                if host.holds_work and not end_jobs:
                    raise SessionBusyError(session_id, jobs=True)
            closing = self._retire(host) if host is not None else None
        if closing is None:
            await self._closed(session_id)
            return False
        await asyncio.shield(closing)
        return True

    async def stop(self, session_id: str, *, grace: float = 2.0) -> bool:
        """Close a session someone asked to stop, its running turn and jobs included.

        ``False`` if it is not live. The page that asks has just closed its own
        connection, which the server may not have noticed yet, so an attached
        session gets ``grace`` seconds to be let go. One a connection still holds
        after that is someone else's: ``SessionBusyError``, with its turn untouched.
        """
        host = self._hosts.get(session_id)
        if host is None:
            return await self.close(session_id)
        waited = 0.0
        while host.attached and waited < grace:
            await asyncio.sleep(0.05)
            waited += 0.05
        if host.attached:
            raise SessionBusyError(session_id)
        turn = host.active_turn
        if turn is not None and not turn.done():
            host.session.queue.clear()  # or its end would start the next message
            turn.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await turn
        return await self.close(session_id, require_idle=True, end_jobs=True)

    async def aclose(self) -> None:
        """Close every running session (used on server shutdown).

        One session's teardown raising (e.g. a kernel already gone) must not abort
        the loop and leave the other kernels orphaned, so each close is isolated.
        """
        for session_id in self.list_ids():
            with contextlib.suppress(Exception):
                await self.close(session_id)
        await asyncio.gather(*self._closing.values(), return_exceptions=True)
