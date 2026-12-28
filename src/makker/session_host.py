"""One running session, with everything it needs to take a turn.

A ``SessionHost`` owns a ``Session`` (its Julia kernel, trace, and directories),
the agent built for it, and the ``TurnRunner`` that drives a turn. ``start`` is
the single session bootstrap every front end uses: the TUI, the headless CLI,
the web server, and the bench solver all stand up sessions here, so the kernel
environment, plugin discovery, and the checkpointer cannot drift between
them. ``aclose`` tears everything down.

The constructor takes a ready-made session and agent so tests can wrap fakes;
``start`` is the production path that stands up a real kernel.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import inspect
import itertools
import logging
import os
import shutil
import sqlite3
import sys
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

from makker.agent.added_dirs import AddDirError, add_dir, added_dirs
from makker.agent.approval import ApprovalPolicy, build_resume_payload, parse_approval_mode
from makker.agent.job_tools import jobs_on, julia_busy
from makker.agent.memory import ensure_memory_dir
from makker.agent.pictures import keep_linked_pictures
from makker.agent.turns import TurnRunner, TurnUserMessage
from makker.context_budget import context_budget
from makker.jobs.manager import Jobs, duration, trace_payload
from makker.julia import prepared
from makker.julia.env_setup import (
    EnvSetupError,
    unsatisfiable,
    why_unsatisfiable,
)
from makker.julia.requirements import JuliaRequirementError
from makker.mcp_servers import (
    FAILED,
    ServerStatus,
    held_back,
    lasting_allows,
    load_servers,
    start_notes,
)
from makker.models import DEFAULT_MODEL, runs_here
from makker.paths import workspace_memory_dir
from makker.plugins import environments, listing, requirements
from makker.plugins import folder as plugin_folder
from makker.plugins.base import (
    collect_branding,
    replace_host_context,
    select_for_surface,
)
from makker.plugins.folder import AgentCanAdd, PluginError
from makker.progress import Progress, Setup, aside
from makker.session import CHANGING, HostBusy
from makker.session_julia import (
    SessionJulia,
    in_environment,
    load_warm_packages,
    on_project,
    reached,
    running,
)
from makker.trace import schema
from makker.trace.messages import content_to_str
from makker.trace.schema import (
    JOB,
    MCP_SERVERS,
    MESSAGE_ASSISTANT,
    PLUGINS,
    REPL_RESTART,
    REPL_SETUP,
    SUBAGENT,
    subagent_payload,
)
from makker.workspace import load_workspace_config

if TYPE_CHECKING:
    from contextlib import AsyncExitStack
    from pathlib import Path

    from makker.plugins.base import Plugin
    from makker.session import Session
    from makker.study import Study

_log = logging.getLogger(__name__)

# Sizing a local model is worth a note once it has taken this long: a model
# measured before, or any other model, is through in milliseconds.
_MEASURE_NOTE_AFTER_S = 1.5

# What a running Julia has loaded, one "uuid version" a line.
_LOADED = (
    "for (id, m) in Base.loaded_modules\n"
    "    v = pkgversion(m)\n"
    '    id.uuid === nothing || v === nothing || println(id.uuid, " ", v)\n'
    "end"
)


def _drop_staged(staging: asyncio.Future[Path | None]) -> None:
    """Remove the folder a staging that nobody waits for any more has made."""
    if not staging.cancelled() and staging.exception() is None and staging.result():
        shutil.rmtree(staging.result(), ignore_errors=True)


# How often a change of plugins made while a turn ran looks for the turn's end.
_IDLE_POLL_S = 0.5

# How long the agent has to read a message once its waits have been let go of,
# before the turn is stopped for it: something else in the step still runs.
_LET_GO_S = 1.5


def _label(plugins: Sequence[Plugin]) -> str:
    """What a session with ``plugins`` is called: their titles."""
    return ", ".join(dict.fromkeys(plugin.label for plugin in plugins if plugin.title))


class SessionHost:
    """A live session plus its agent and turn runner."""

    def __init__(
        self,
        *,
        session: Session,
        agent: Any,
        backend: Any | None = None,
        exit_stack: AsyncExitStack | None = None,
        checkpointer: Any | None = None,
        model: str | None = None,
        approval_mode: ApprovalPolicy | str | None = None,
        surface: str = "web",
        plugins: Sequence[Plugin] = (),
        workspace: Path | None = None,
        add_dirs: Sequence[Path] = (),
    ) -> None:
        self.session = session
        self.agent = agent
        self.backend = backend
        self.workspace = workspace
        # Launch-time extra folders; the rebuild fallback when there is no live
        # backend to read them from (e.g. the first build after a key arrives).
        self._add_dirs = list(add_dirs)
        self._exit_stack = exit_stack
        self._runner: TurnRunner | None = None
        # What the user did between turns that the agent cannot see, said at the
        # start of its next turn (with the jobs that ended meanwhile).
        self._told: list[str] = []
        # Kept so the agent can be rebuilt in place (e.g. /model) without
        # restarting the kernel; the same checkpointer keeps the history and the
        # same session keeps the live Julia state.
        self._checkpointer = checkpointer
        self._model = model
        # The one approval policy the agent graph reads; front ends change the mode
        # and "always allow" here, and it applies from the next tool call.
        self.approval = (
            approval_mode
            if isinstance(approval_mode, ApprovalPolicy)
            else ApprovalPolicy(approval_mode, workspace=workspace)
        )
        self._surface = surface
        self.session_plugins = list(plugins)
        # The MCP servers this session started with, and how each fared; what
        # ``restart_mcp`` needs to start them again.
        self.mcp_servers: list[Any] = []
        # The session's own plugin list (``plugins.listing``), its plugin
        # folders with what each needs, and the entries that named nothing.
        self.plugin_entries: tuple[str, ...] = ()
        self.plugin_folders: list[tuple[Any, list[Any]]] = []
        self.plugin_problems: list[str] = []
        # The list changed during a turn: the agent is rebuilt when the turn ends.
        self.plugins_waiting = False
        # The plugin list the MCP servers were last started for.
        self._served_plugins: tuple[str, ...] = ()
        # Makes the session's Python REPL, for a plugin that needs one in a
        # session that started without. Set by ``start``.
        self._make_python: Callable[[], Any] | None = None
        # The Julia environment Makker makes for the session's project, where a
        # plugin added to the session brings its packages.
        self.julia_env: Path | None = None
        # The plugins whose Julia packages that environment is made with, for a
        # list of plugins (see ``start``).
        self._env_plugins: Callable[[Sequence[str]], list[Plugin]] = lambda _names: []
        # The plugins whose Julia packages this session's Julia has.
        self.julia_plugins: set[str] = set()
        # Set while ``restart_mcp`` rebuilds the agent: no turn starts on it.
        self._rebuilding = False
        # One change of the plugin list at a time: the agent may add two at once.
        self._plugins_lock = asyncio.Lock()
        # What is written behind a turn, a title and a card: held, so that none is
        # garbage-collected before it is done.
        self._behind: set[asyncio.Task[None]] = set()
        # The last writing of the study, and how far one has come that is written from the
        # start.
        self.study_task: asyncio.Task[Study] | None = None
        self.study_draft: Study | None = None
        # The change under way: the plugin as it was asked for, and whether it
        # is turned on.
        self.changing_plugin: dict[str, Any] | None = None
        # Applies a change of plugins made while a turn ran, once none runs.
        self._applying: asyncio.Task[None] | None = None
        # Told when such a change is applied: a page shows the plugins again.
        self.on_plugins_applied: Callable[[], Awaitable[None]] | None = None
        # Told the name of a REPL that was started again, and the ``task`` call of the
        # subagent whose it is, if one's: a page marks where.
        self.on_repl_restarted: Callable[[str, str | None], None] | None = None
        # What gets ready now, the newest last, with the REPL's name and ``task`` (as
        # above), and who is told of each change of one, with whether it has ended.
        self.setups: dict[Setup, tuple[str, str | None]] = {}
        self.on_repl_setup: Callable[[str, str | None, Setup, bool], None] | None = None
        # The turns driven so far, which tell the change above that one ended.
        self._turns = 0
        self._mcp_window: int | None = None
        self._mcp_hub: Any | None = None
        self._mcp_launch: tuple[Path, ...] | None = None
        # The resolved env package sources: kept so an in-place rebuild keeps the
        # read-only depot guard and the source-path prompt note.
        self._package_sources: list[Any] = []
        # Set once a content-aware (LLM) title has been generated for this session,
        # so the server only attempts it on the first turn.
        self.titled = False
        # At most one live WebSocket drives a session at a time: two would run
        # turns against the one kernel concurrently and corrupt its state. ``attach``
        # claims the session for a connection; ``detach`` releases it on disconnect.
        self._attached = False
        self._driving = 0  # the ``drive_turn`` calls under way
        self._active_turn: asyncio.Task[None] | None = None
        # The web server's turn stream for this session, kept here so a turn and
        # what it has sent outlive the socket that started it.
        self.turn_stream: Any = None
        # Background Julia warm-up (load warm package, set GLMakie offscreen); held
        # so it can be cancelled on teardown. Set by ``start``.
        self.warmup_task: Any | None = None
        # Starts Julia behind the session, where a plugin brings its packages; set
        # by ``start`` and called by ``wake_julia``.
        self._begin_julia: Callable[[], Any] | None = None
        # Stops the warm-up from running again after a restart; set by ``start``.
        self.stop_rewarming: Callable[[], None] = lambda: None

    def attach(self) -> bool:
        """Claim this session for a connection; ``False`` if one already holds it."""
        if self._attached:
            return False
        self._attached = True
        return True

    def detach(self) -> None:
        """Release the session so a later connection can attach."""
        self._attached = False

    @property
    def attached(self) -> bool:
        """Whether a live connection currently holds this session."""
        return self._attached

    def claim_turn(self, task: asyncio.Task[None]) -> bool:
        """Reserve this host for one WebSocket turn, including after disconnect."""
        if self.busy or self._rebuilding:
            return False
        self._active_turn = task
        task.add_done_callback(self.release_turn)
        return True

    def release_turn(self, task: asyncio.Task[None]) -> None:
        if self._active_turn is task:
            self._active_turn = None

    @property
    def active_turn(self) -> asyncio.Task[None] | None:
        return self._active_turn

    @property
    def busy(self) -> bool:
        """Whether a turn is in flight.

        Separate from ``attached`` because a turn outlives the connection that
        started it: switching sessions closes the socket but leaves the work
        running, and nothing may tear the session down until it finishes.
        """
        return self._driving > 0 or (self._active_turn is not None and not self._active_turn.done())

    @property
    def awaits_approval(self) -> bool:
        """Whether its turn stopped at an approval nobody has answered yet. The
        turn goes on in this session's REPLs once someone does."""
        stream = self.turn_stream
        return bool(stream is not None and stream.waiting)

    @property
    def writing_study(self) -> bool:
        """Whether its study is being written, which would be lost if the session closed."""
        return self.study_task is not None and not self.study_task.done()

    @property
    def holds_work(self) -> bool:
        """Whether jobs that end with the session still run, or something the user
        sent waits in its queue.

        Separate from ``busy`` because a job outlives the turn that started it:
        a turn may start beside it, but nothing may close the session for being
        idle until it has ended.
        """
        jobs = self.session.jobs
        return bool(self.session.queue.items) or (jobs is not None and jobs.unfinished())

    @property
    def rebuilding(self) -> bool:
        """Whether the agent is being rebuilt (no turn starts meanwhile): moments,
        around a change of its plugins or MCP servers."""
        return self._rebuilding

    @property
    def changing(self) -> bool:
        """Whether its plugins or tools are changing: the agent is rebuilt, or a
        plugin is made ready beside the turns (its packages, minutes the first
        time). The session is not closed meanwhile."""
        return self._rebuilding or self._plugins_lock.locked()

    @property
    def mcp_notes(self) -> list[str]:
        """What to tell the user about the MCP servers at start: one that did not
        start, or tools that take much of the model's context."""
        return start_notes(self.mcp_servers, self._mcp_window)

    @property
    def mcp_launch(self) -> tuple[Path, ...] | None:
        """The ``--mcp-config`` files this session started with; None without MCP."""
        return self._mcp_launch

    @property
    def model(self) -> str | None:
        """The session's model spec (``provider:model``), or ``None`` for the default."""
        return self._model

    @property
    def approval_mode(self) -> str:
        """The session's approval mode (``ask``, ``workspace`` or ``auto``)."""
        return self.approval.mode.value

    def set_approval_mode(self, mode: str) -> None:
        """Change the approval mode; it applies from the next tool call, no rebuild.

        Raises ``ValueError`` for an unknown mode, leaving the current one. Noted
        with the session, which never resumes in one that asks less.
        """
        from makker.session import APPROVAL_FILENAME

        chosen = parse_approval_mode(mode)
        if chosen is self.approval.mode:
            return
        self.approval.mode = chosen
        with contextlib.suppress(OSError):
            (self.session.state_dir / APPROVAL_FILENAME).write_text(chosen.value, encoding="utf-8")

    @property
    def branding(self):
        """What this session's plugins call it, or ``None`` when unbranded.

        Only the layers that reach this surface count, so a plugin that
        renames the web UI does not rename a TUI it never runs in.
        """
        return collect_branding(select_for_surface(self.session_plugins, self._surface))

    def adopt_agent(self, agent: Any, backend: Any | None, *, model: str | None = None) -> None:
        """Point the host at an externally rebuilt agent.

        ``reconfigure`` is the normal rebuild path; this is the escape hatch
        for a front end whose factory built the agent itself (test harnesses).
        The runner is rebuilt lazily against the new agent.
        """
        self.agent, self.backend = agent, backend
        if model is not None:
            self._model = model
        self._runner = None

    def reconfigure(self, *, model: str | None = None) -> None:
        """Rebuild the agent in place with a new model.

        The kernel, checkpointer, and session are untouched, so conversation
        history and the live Julia REPL survive the switch; only the agent graph
        and its turn runner are replaced."""
        from makker.agent.builder import build_agent

        new_model = model if model is not None else self._model
        # Rebuilding makes a fresh backend, so carry the added folders (launch
        # --add-dir and any runtime /add-dir) over or the switch would silently
        # drop the agent's access to them. Without a live backend (a session
        # started without a model), the launch-time folders are the source.
        carried = (
            [entry.path for entry in added_dirs(self.backend)]
            if self.backend
            else list(self._add_dirs)
        )
        # Build first, then commit the new model, only once it succeeds. A build
        # that fails must leave the host consistent with the agent still running,
        # not reporting a model it never applied (which a same-value reattach would
        # then take as "unchanged").
        agent, backend = build_agent(
            self.session,
            model=new_model,
            checkpointer=self._checkpointer,
            approval_mode=self.approval,
            surface=self._surface,
            plugins=self.session_plugins,
            added_dirs=carried or None,
            package_sources=self._package_sources or None,
        )
        self.agent, self.backend = agent, backend
        self._model = new_model
        self._runner = None  # rebuilt lazily against the new agent

    @staticmethod
    async def measure_model(
        model_id: str | None, *, on_wait: Callable[[], Awaitable[Any]] | None = None
    ) -> None:
        """Size a local model before an agent is built on it, off the event loop.

        An unmeasured local model is loaded to find the context that fits this
        machine, which can take minutes. The build asks for that figure on the
        loop's own thread, where it would stop every session and front end; done
        here first, the build finds it known. ``on_wait`` is called once the
        measuring has gone on long enough to deserve a word.
        """
        from makker.models import measure_local_context

        measuring = asyncio.ensure_future(asyncio.to_thread(measure_local_context, model_id))
        if on_wait is not None:
            done, _ = await asyncio.wait({measuring}, timeout=_MEASURE_NOTE_AFTER_S)
            if not done:
                await on_wait()
        await measuring

    def set_host_context(self, context: dict[str, Any] | None, *, rebuild: bool = True) -> bool:
        """Adopt the host application's selection; return whether it changed.

        Keeps three things in step: the session (which persists the value and
        records the change in the trace, and is what plugin tools read), the
        stored plugin list (so a later rebuild for an unrelated reason, such
        as a model switch, does not resurrect the previous selection), and the live
        agent's system prompt.

        ``rebuild=False`` is for the moment just after ``start``, where the
        plugin list the agent was built from already carries this value and a
        rebuild would only repeat the work. Every later change wants the default:
        the fragment is baked into the agent at build time, so an update reaches
        the model only by building a new one. That is safe mid-session (the
        kernel, the checkpointed history, and the live Julia state all survive)
        but *not* mid-turn, so callers must be idle before calling.
        """
        changed = self.session.adopt_host_context(context)
        # Rewritten even when nothing changed, so the stored layer is the one
        # invariant that always holds: what the agent is told matches what the
        # session knows. Only the rebuild is conditional, because that is the
        # expensive half.
        self.session_plugins = replace_host_context(self.session_plugins, context)
        if changed and rebuild and self.agent is not None:
            self.reconfigure()
        return changed

    async def restart_mcp(self, change: Callable[[], Any] | None = None) -> list[Any]:
        """Make ``change`` (an edit of the config, run in a thread), then start the MCP
        servers again from their config as it is now and rebuild the agent.

        For a change made while the session runs: a server added, removed, turned
        on or off, or trusted. Raises ``HostBusy`` while a turn runs or waits on an
        approval, or another restart or a change of plugins is under way; the
        check and the flag that keeps turns out are one step. A session started
        without them (``mcp=False``) only makes the change.
        """
        await self._require_idle()
        self._rebuilding = True
        try:
            if change is not None:
                await asyncio.to_thread(change)
            return await self._restart_servers()
        finally:
            self._rebuilding = False

    async def _require_idle(self, *, turn_ok: bool = False) -> None:
        """Raise ``HostBusy`` unless the agent can be rebuilt now, or, with
        ``turn_ok``, when the turn that runs ends."""
        if self.agent is not None and await self.pending_interrupts():
            raise HostBusy("answer the pending approval first")
        if self.changing:  # a plugin change rebuilds the agent when it is done
            raise HostBusy(CHANGING)
        if self.busy and not turn_ok:
            raise HostBusy("wait for the turn to end, then try again")

    async def _restart_servers(self) -> list[Any]:
        """Start the MCP servers again from their config and the session's plugins,
        then rebuild the agent. The caller holds ``_rebuilding``."""
        stack = self._exit_stack
        if self._mcp_launch is None or self.workspace is None or stack is None:
            return self.mcp_servers
        served = self._layers()
        if self._mcp_hub is not None:
            await self._mcp_hub.aclose()
            self._mcp_hub = None
        hub, statuses = await _begin_mcp(
            stack, self.workspace, self.session.state_dir, self._mcp_launch, served
        )
        if hub is not None:
            statuses = [*statuses, *await hub.ready()]
            if self._exit_stack is not stack:  # the session closed meanwhile
                await hub.aclose()
                return statuses
        self._mcp_hub = hub
        self._served_plugins = served
        layers = hub.plugins() if hub is not None else []
        self.session_plugins = [c for c in self.session_plugins if not c.name.startswith("mcp:")]
        self.session_plugins += layers
        # An "always allow" was given to a program: it holds while the entry does.
        before = {s.name: (s.origin, s.digest) for s in self.mcp_servers}
        same = [s.name for s in statuses if before.get(s.name) == (s.origin, s.digest)]
        self.approval.reset_servers(keep=same, lasting=lasting_allows(statuses))
        self.mcp_servers = statuses
        self._mcp_window = _record_mcp(self.session, statuses, self._model)
        if self.agent is not None:
            self.reconfigure()
        return statuses

    # ---- the session's plugins ----------------------------------------------

    async def change_plugins(
        self,
        *,
        add: str | None = None,
        remove: str | None = None,
        by: str = "user",
        restart: bool = False,
    ) -> tuple[str, ...]:
        """Add a plugin to this session's list, or remove one; the new list.

        A plugin with Julia packages brings them into the project's Julia
        environment first. Where the running
        Julia has packages loaded that change version with it, that takes
        ``restart``: Julia starts again and loses what it holds. Without it the
        change is refused (``PluginError``), and nothing is changed.

        The change is also the project's list from now on, which is where its
        next session starts. ``by="agent"`` is the agent's own tools, called
        while a turn runs: the change takes effect when the turn ends, where
        the agent is rebuilt. Any other caller does not hold the session up
        either: what takes long (a plugin's packages) is made while turns go on,
        and the agent is rebuilt on the change at once when no turn runs, else
        when the turn ends. ``HostBusy`` while an approval waits or another
        change is under way. Raises ``PluginError`` for a name that is nothing,
        or is not in the list.
        """
        if by != "agent":
            await self._require_idle(turn_ok=True)
        async with self._plugins_lock:
            self.changing_plugin = {"name": add or remove, "on": add is not None}
            # Apart from the Julia that runs, which can start meanwhile.
            preparing = Progress()
            self._follow_setups("Julia", preparing)
            try:
                with preparing.follow():
                    return await self._change_plugins(add, remove, by, restart)
            finally:
                self.changing_plugin = None

    async def _change_plugins(
        self, add: str | None, remove: str | None, by: str, restart: bool
    ) -> tuple[str, ...]:
        from makker.paths import workspace_root

        mid_turn = by == "agent"
        workspace = self.workspace or workspace_root()
        entries = self.plugin_entries
        if add is not None:
            entries = listing.with_plugin(entries, add, workspace)
        if remove is not None:
            entries = listing.without_plugin(entries, remove, workspace)
        if entries == self.plugin_entries:
            return entries
        brought: list[Plugin] = []
        julia = self.session.julia
        if add is not None:
            # Adding it is the yes to what the folder brings to this machine.
            added = listing.entry_for(add, workspace)
            await asyncio.to_thread(listing.trust, workspace, added)
        if add is not None and self.julia_env is not None:
            own, borrowed = await asyncio.to_thread(self._newly_asked, entries, workspace)
            # Where it brings packages, a Julia starting behind the session is
            # waited for: it starts on the environment as it was, and what it
            # loaded is asked below.
            if (own or borrowed) and (settled := getattr(julia, "settled", None)) is not None:
                await settled()
            for plugin in own:
                await self._bring_environment(plugin, workspace, restart=restart, by=by)
                brought.append(plugin)
            # An environment a plugin borrows: a Julia that has not started gets
            # it when it does. One that runs gets it now where it can go on with
            # it; the plugin is added either way, and says what it is missing.
            for plugin in borrowed if running(julia) else ():
                with contextlib.suppress(PluginError):
                    await self._bring_environment(plugin, workspace, restart=restart, by=by)

        def save() -> None:
            listing.record(self.session.state_dir, entries)
            # The change, made to the project's list as it is now: another
            # session, or `makker plugins`, may have changed it since this
            # session started.
            project = listing.project_list(workspace)
            if add is not None:
                project = listing.with_plugin(project, add, workspace)
            if remove is not None:
                with contextlib.suppress(PluginError):
                    project = listing.without_plugin(project, remove, workspace)
            listing.save_project(workspace, project)

        await asyncio.to_thread(save)
        self.plugin_entries = entries
        self.session.trace.append(
            PLUGINS, {"plugins": list(entries), "added": add, "removed": remove, "by": by}
        )
        if brought and running(julia) and on_project(julia):
            plugins = await asyncio.to_thread(self._env_plugins, entries)
            await load_warm_packages(self.session, julia, self.julia_env, plugins)
        # A turn keeps the agent it started with to its end, or to where it is
        # stopped. The agent's change outside a turn (another agent's call over
        # MCP) its caller applies.
        if mid_turn:
            self.plugins_waiting = True
            if self.busy:
                self._apply_later()
            return entries
        approval = self.agent is not None and bool(await self.pending_interrupts())
        # ``busy`` is read after the approvals: a turn may have started meanwhile.
        if approval or self.busy:
            self._apply_later()
        else:
            await self.apply_plugins()
        return entries

    def _newly_asked(
        self, entries: Sequence[str], workspace: Path
    ) -> tuple[list[Plugin], list[Plugin]]:
        """The plugins whose Julia packages ``entries`` asks for and the session's
        list does not: those with their own, and those borrowed. One the list only
        borrows is new on its own where the Julia that runs could not take it."""
        had = {plugin.name for plugin in self._env_plugins(self.plugin_entries)}
        own, borrowed = environments.asked(entries, workspace)
        left_out: set[str] = set()
        if running(self.session.julia):
            _, lent = environments.asked(self.plugin_entries, workspace)
            there = {plugin.name for plugin in in_environment(lent, self.julia_env)}
            left_out = {plugin.name for plugin in lent} - there - set(prepared.apart(workspace))
        return (
            [plugin for plugin in own if plugin.name not in had - left_out],
            [plugin for plugin in borrowed if plugin.name not in had],
        )

    async def send_now(self, item_id: str, stop: Callable[[], Awaitable[bool]]) -> None:
        """Have the agent read a message that waits at once, not at its next step.

        If all it does is wait for Julia, Python or a job, it stops waiting, and
        reads the message while that runs on. Anything else (it thinks, or runs a
        shell command) ends only with the turn. ``stop`` stops that and says whether
        one ran: the front end then starts the next turn with the message.
        """
        queue, jobs = self.session.queue, self.session.jobs
        if (item := queue.hurry(item_id)) is None:
            return
        with jobs.let_go() if jobs is not None else contextlib.nullcontext(False) as waited:
            deadline = time.monotonic() + (_LET_GO_S if waited else 0)
            while item in queue.items and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            if item in queue.items:
                item.cut_in = True
                item.cut_in = await stop()

    def recheck_plugins(self) -> None:
        """Have the agent told anew what its plugins are and need, once no turn runs:
        the user said where a program is, or changed what a setting gives a session."""
        self._apply_later()

    def _apply_later(self) -> None:
        """Have the change applied once no turn runs (``_apply_when_idle``)."""
        self.plugins_waiting = True
        if self._applying is None or self._applying.done():
            self._applying = asyncio.ensure_future(self._apply_when_idle())

    async def _apply_when_idle(self) -> None:
        """Apply a change made while a turn ran, once no turn runs or waits on an
        approval, unless the turn's end applied it first (``drive_turn``).

        It watches the host's own flags, and reads the approvals from the
        conversation's state once after each turn: only another turn (the
        answer to one) changes them.
        """
        read_at = -1  # the turns there had been when an approval was found
        while self.plugins_waiting:
            if not (self.busy or self._rebuilding) and self._turns != read_at:
                if self.agent is not None and await self.pending_interrupts():
                    read_at = self._turns
                    continue
                if not (self.busy or self._rebuilding):  # none began during the read
                    await self._apply_changed_plugins()
                    return
            await asyncio.sleep(_IDLE_POLL_S)

    async def _bring_environment(
        self, plugin: Plugin, workspace: Path, *, restart: bool, by: str
    ) -> None:
        """Bring a plugin's Julia packages into this session's Julia environment.

        The environment is made anew beside the project's and takes its place
        only when the running Julia can go on in it, or is started again. A
        plugin whose packages do not fit in it gets an environment of its own.
        """
        name, julia = plugin.label, self.session.julia
        on_ours = running(julia) and on_project(julia)
        if on_ours and jobs_on(self.session, julia, within_wait=True):
            # Julia is asked what it has loaded, which would wait for the code
            # it runs, with every other plugin change behind: even a call still
            # within its wait can run for hours.
            if by == "agent" and (busy := julia_busy(self.session)):
                raise PluginError(busy.removeprefix("ERROR: ").removesuffix("."))
            raise PluginError("Julia is busy with a run. Let it finish or stop it, then try again")
        try:
            # The environment of a Julia that runs is made. What that could not
            # take is not brought in under it here, unchecked.
            if not on_ours:
                had = await asyncio.to_thread(self._env_plugins, self.plugin_entries)
                await asyncio.shield(aside(prepared.project_env, workspace, had))
        except (EnvSetupError, JuliaRequirementError) as exc:
            raise PluginError(
                f"{name} was not added: this project's Julia environment could not be made: {exc}"
            ) from exc
        staging = aside(prepared.stage, workspace, plugin)
        try:
            staged = await asyncio.shield(staging)
        except asyncio.CancelledError:
            # The turn was stopped. A thread is not: it stages to the end, and
            # the folder it makes is nobody's then.
            staging.add_done_callback(_drop_staged)
            raise
        except (EnvSetupError, JuliaRequirementError) as exc:
            if not unsatisfiable(str(exc)):
                # Not Pkg's word on the versions (no network, a stopped Julia).
                raise PluginError(
                    f"{name} was not added: its Julia packages could not be added to "
                    f"this project's Julia environment: {exc}"
                ) from exc
            why = why_unsatisfiable(str(exc))
            try:
                await asyncio.to_thread(prepared.set_apart, workspace, plugin)
            except (EnvSetupError, JuliaRequirementError):
                raise PluginError(
                    f"{name} does not go into this project's Julia environment: {why}"
                ) from exc
            return
        if staged is None:
            return
        try:
            moved: list[str] = []
            if running(julia) and on_project(julia):
                said = (await julia.eval(_LOADED)).stdout.splitlines()
                loaded = dict(line.split() for line in said if len(line.split()) == 2)
                moved = prepared.moved(staged, loaded)
            if moved and not restart:
                few = ", ".join(moved[:4]) + (f" and {len(moved) - 4} more" if moved[4:] else "")
                how = (
                    "save what is needed to files, then call add_plugin again with restart=True"
                    if by == "agent"
                    else "ask the agent to add it, or add it in a new session"
                )
                raise (AgentCanAdd if by != "agent" else PluginError)(
                    f"{name} needs other versions of packages this session's Julia has "
                    f"loaded ({few}). Adding it starts Julia again, which loses what the "
                    f"REPL holds: {how}"
                )
            # Waits for whoever is making the environment: off the event loop.
            try:
                await asyncio.to_thread(prepared.adopt, staged)
            except EnvSetupError as exc:
                raise PluginError(f"{name} was not added: {exc}") from exc
        finally:
            shutil.rmtree(staged, ignore_errors=True)
        if moved:
            await julia.restart(f"{name} was added to its environment")

    async def apply_plugins(self) -> None:
        """Rebuild the agent on the session's plugin list as it is now: the
        folders' skills and prompt sections, their MCP servers, and a Python
        REPL when one of them needs it."""
        from makker.paths import workspace_root

        workspace = self.workspace or workspace_root()
        self.plugins_waiting = False
        self._rebuilding = True
        try:
            programs = load_workspace_config(workspace).executables
            julia = self.session.julia is not None
            checked, problems = await asyncio.to_thread(
                requirements.load_checked, self._layers(), workspace, programs, julia=julia
            )
            had = {item.name for item, _ in self.plugin_folders}
            if julia:
                # The session has the Julia packages of those its environment lists.
                listed = await asyncio.to_thread(self._env_plugins, self.plugin_entries)
                listed = reached(
                    listed, self.session.julia, self.julia_env, self.session.julia.env_dir
                )
                self.julia_plugins = {plugin.name for plugin in listed}
            self.plugin_folders = checked
            self.plugin_problems = list(problems)
            layers = [plugin_folder.plugin(item, needs) for item, needs in self.plugin_folders]
            self.session_plugins = [p for p in self.session_plugins if p.name not in had]
            self.session_plugins += layers
            self.session.label = _label(self.session_plugins)
            needs_python = any(item.python_packages for item, _ in self.plugin_folders)
            if needs_python and self.session.python is None and self._make_python is not None:
                self.session.python = self._make_python()
                self._follow("Python", self.session.python)
            # The servers start again only when the plugins' own servers changed.
            if self._mcp_launch is not None and await asyncio.to_thread(self._servers_changed):
                await self._restart_servers()
            elif self.agent is not None:
                self.reconfigure()
        except BaseException:
            self.plugins_waiting = True  # not applied: the next turn tries again
            raise
        finally:
            self._rebuilding = False

    async def _apply_changed_plugins(self) -> None:
        """Apply a change of plugins that waited for a turn's end. Where that
        fails, the turn is not lost: the agent stays as it was, and the next
        turn tries again."""
        try:
            await self.apply_plugins()
        except Exception as exc:
            waits = f"the session's plugins changed, which its agent does not have yet: {exc}"
            if waits not in self.plugin_problems:
                self.plugin_problems.append(waits)
        if self.on_plugins_applied is not None:
            with contextlib.suppress(Exception):
                await self.on_plugins_applied()

    def _follow(self, name: str, repl: Any, task: str | None = None) -> None:
        """Record each time ``repl`` gets ready or is started again, and tell the front
        end. ``task`` is the call its subagent works for, if it is a subagent's."""

        def restarted() -> None:
            self._record_of_repl(REPL_RESTART, {"name": name}, task)
            if self.on_repl_restarted is not None:
                self.on_repl_restarted(name, task)

        repl.on_fresh = restarted
        self._follow_setups(name, repl.progress, task)

    def _follow_setups(self, name: str, progress: Progress, task: str | None = None) -> None:
        def getting_ready(setup: Setup, over: bool) -> None:
            if over:
                self.setups.pop(setup, None)
                with contextlib.suppress(sqlite3.ProgrammingError):  # closed meanwhile
                    self._record_of_repl(REPL_SETUP, {"name": name, **setup.payload()}, task)
            else:
                self.setups[setup] = (name, task)
            if self.on_repl_setup is not None:
                self.on_repl_setup(name, task, setup, over)

        progress.on_change = getting_ready

    def _record_of_repl(self, kind: str, payload: dict[str, Any], task: str | None) -> None:
        if task is not None:
            payload = subagent_payload(task=task, kind=kind, payload=payload)
            kind = SUBAGENT
        self.session.trace.append(kind, payload)

    def _layers(self) -> tuple[str, ...]:
        """The session's plugins, and with them what the user's settings give a session
        that has MCP servers."""
        served = self._mcp_launch is not None
        return listing.with_settings(self.plugin_entries) if served else self.plugin_entries

    def _servers_changed(self) -> bool:
        from makker.paths import workspace_root

        workspace = self.workspace or workspace_root()
        before, now = (
            {(server.name, server.digest) for server in listing.servers(entries, workspace)}
            for entries in (self._served_plugins, self._layers())
        )
        return before != now

    @property
    def memory_dir(self):
        """The workspace memory directory for this session (created if needed)."""
        return ensure_memory_dir(
            self.session.memory_dir(workspace_memory=workspace_memory_dir(self.workspace))
        )

    async def compact(self) -> tuple[str, Any | None]:
        """Summarize older turns to free context now.

        Returns the note to show and the ``CompactResult`` (``None`` when there
        was nothing to compact). It counts as a turn: the session is ``busy``.
        Raises ``HostBusy`` beside a turn or a rebuild, or before an approval is answered.
        """
        from makker.agent.summarization import (
            MANUAL_KEEP_MESSAGES,
            compact_thread,
        )

        if self._driving:
            raise HostBusy("wait for the turn to end, then try again")
        if self._rebuilding:
            raise HostBusy(CHANGING)
        self._driving += 1
        try:
            # It rewrites the conversation, which would drop the paused call.
            if await self.pending_interrupts():
                raise HostBusy("answer the pending approval before compacting")
            result = await compact_thread(
                self.agent,
                thread_id=self.session.session_id,
                model=self._model or DEFAULT_MODEL,
                backend=self.backend,
                trace=self.session.trace,
            )
        finally:
            self._driving -= 1
        if result is None:
            return (
                f"Nothing to compact yet: the newest {MANUAL_KEEP_MESSAGES} messages are kept.",
                None,
            )
        return schema.COMPACTION_NOTE, result

    def write_study(self, *, anew: bool = False) -> asyncio.Task[Study]:
        """Have the session's study (``makker.study``) brought up to date with the trace,
        or written ``anew``, beside whatever runs. One that is being written already is the
        one the caller gets."""
        if not self.writing_study:
            self.study_task = asyncio.create_task(self._write_study(anew))
            # Nobody may ask what came of it: the log has a failure.
            self.study_task.add_done_callback(lambda task: task.cancelled() or task.exception())
        return self.study_task

    async def _write_study(self, anew: bool) -> Study:
        from makker import study

        def drafted(draft: Study) -> None:
            self.study_draft = draft

        model = self._model or DEFAULT_MODEL
        try:
            return await study.write(
                self.session.state_dir,
                model,
                window=context_budget(model).window,
                anew=anew,
                drafted=drafted,
            )
        except Exception:
            _log.warning("the study could not be written", exc_info=True)
            raise
        finally:
            self.study_draft = None

    def add_dir(self, path: str) -> str:
        """Give the agent read/write access to another folder; return a result note."""
        from makker.paths import workspace_root

        if not path:
            dirs = added_dirs(self.backend)
            if not dirs:
                return "Usage: /add-dir <path>. Adds a folder the agent can read and edit."
            return "Added folders:\n" + "\n".join(f"  {e.path}" for e in dirs)
        try:
            entry = add_dir(self.backend, path, workspace=self.workspace or workspace_root())
        except AddDirError as exc:
            return f"Could not add folder: {exc}"
        return f"Added folder: {entry.path}. The agent can read and edit it from its next turn."

    async def restart_repl(self, language: str) -> str:
        """Restart the session's Julia or Python REPL for the user, between turns.
        What it says to the user; the agent is told at its next turn. ``HostBusy``
        while the REPL runs a call of the agent's that became a job."""
        from makker.agent.tools import _fresh

        name = {"julia": "Julia", "python": "Python"}.get(language.lower())
        repl = getattr(self.session, language.lower(), None) if name else None
        if name is None or repl is None or getattr(repl, "kernel", None) is None:
            return f"{name or language} is not running in this session."
        for job in jobs_on(self.session, repl, within_wait=True):
            raise HostBusy(
                f"{name} is still running {job.id} ({duration(job.seconds())} so far), "
                "which a restart would end: ask the agent to stop it, or wait for it"
            )
        if failed := await _fresh(repl, name):
            return failed.removeprefix("ERROR: ").capitalize()
        if name == "Julia":
            self.session.forget_live_plots()
        self._told.append(
            f"[harness] The user restarted {name} between turns: its variables and the "
            "packages it had loaded are gone."
        )
        return f"{name} restarted. The agent is told at its next turn."

    def _news(self) -> str | None:
        """What the agent's next turn starts with: what the user did meanwhile, and
        the jobs that ended."""
        jobs = self.session.jobs
        control = self.session.plugin_control
        if control is not None and control.refresh is not None:
            control.refresh()  # add_plugin's list, with what was added to a plugin folder
        told, self._told = self._told, []
        if jobs is not None and (ended := jobs.news_note()):
            told.append(ended)
        return "\n\n".join(told) or None

    @property
    def session_id(self) -> str:
        return self.session.session_id

    def wake_julia(self) -> None:
        """Make Julia ready behind the session, if nothing has yet.

        Done as a session starts, except in a chat opened again in the browser. Most
        of those are only read, and Julia with a simulator takes 2 GB, so there it
        waits for the first letter or turn.
        """
        if self._begin_julia is not None and self.warmup_task is None:
            self.warmup_task = self._begin_julia()

    @property
    def package_sources(self) -> list[Any]:
        """The env's resolved package sources (read-only depot guard inputs)."""
        return list(self._package_sources)

    async def julia_built(self, package_sources: Sequence[Any]) -> None:
        """Julia started behind the session, in an environment that was built
        first. The agent gets what is read from it (where its packages' sources
        are) now, or when the turn ends."""
        self._package_sources = list(package_sources)
        if self.agent is None:
            return
        try:
            await self._require_idle()
        except HostBusy:
            self.plugins_waiting = True
        else:
            self.reconfigure()

    async def pending_interrupts(self) -> list[Any]:
        """Approvals persisted in the graph state, awaiting a decision.

        A turn that pauses on an approval completes with the interrupt recorded
        in the checkpointer. A front end (re)connecting to the session reads
        these back and re-surfaces them, so the paused turn is never orphaned.
        """
        return await self.runner.pending_interrupts()

    async def drop_interrupts(self) -> None:
        """End the turn that waits for the user, with what it asked unanswered."""
        with contextlib.suppress(Exception):
            await self.runner.drop_interrupts()
        if (repls := self.session.subagent_repls) is not None:
            repls.end_all()

    async def drive_turn(
        self,
        start_turn: Callable[[], Awaitable[Any]],
        *,
        on_message: Any = None,
    ) -> Any:
        """Run one turn to its resting point, applying the approval policy.

        The graph only pauses for calls the policy says need a person. If the
        policy changed while the turn ran (say, to auto), a pause it now allows
        is resumed here, until the turn completes or a pause genuinely needs a
        human. When the turn settles with nothing pending, the end-of-turn
        duties run. Every front end drives turns through here so the policy
        loop and the settle hooks cannot drift between them.
        """
        self._driving += 1
        self._turns += 1
        # Not awaited where the agent takes a message up: a stop that came in
        # there would lose the message.
        telling: set[asyncio.Future[Any]] = set()
        if on_message is not None:
            self.session.queue.on_joined = lambda item: telling.add(
                asyncio.ensure_future(_told(on_message, TurnUserMessage(item.text, item.id)))
            )
        self.wake_julia()
        try:
            # A change that still waits: one whose rebuild failed, say.
            if self.plugins_waiting and not await self.pending_interrupts():
                await self._apply_changed_plugins()
            said = self.session.trace.max_id()
            result = await start_turn()
            while result.interrupts and self.approval.approves(result.interrupts):
                payload = build_resume_payload(result.interrupts, {"type": "approve"})
                result = await self.runner.resume(payload, on_message=on_message)
            with contextlib.suppress(Exception):
                self._prepare_linked(said)
            if not result.interrupts:
                self.approval.settled()
                if self.plugins_waiting:
                    await self._apply_changed_plugins()
            return result
        finally:
            self._driving -= 1
            self.session.queue.on_joined = None

    def _prepare_linked(self, since: int) -> None:
        """Have ready what the agent's replies since ``since`` link: a copy of the pictures,
        and the study, unless a local model would keep the chat waiting for it."""
        from makker.study import sends_to

        hosted = not runs_here(self._model or DEFAULT_MODEL)
        for event in self.session.trace.events_after(since, kinds=(MESSAGE_ASSISTANT,)):
            reply = str(event.payload.get("content") or "")
            keep_linked_pictures(self.session, reply)
            if sends_to(reply) and hosted and self.approval.attended:
                self.write_study()

    def maybe_title(self, on_titled: Any = None) -> asyncio.Task[None] | None:
        """After the first turn, upgrade the first-prompt title to an LLM one.

        Fire-and-forget and once per session: the first-prompt title already
        shows in listings, so this only improves it from what the exchange was
        actually about. Runs only when exactly one user message is recorded and
        is wholly best-effort. ``on_titled`` (sync or async) is called with the
        new title so a front end can refresh its display.
        """
        if self.titled:
            return None
        trace = self.session.trace
        asked = [e for e in trace.events_of(schema.MESSAGE_USER) if not e.payload.get("joined")]
        self.titled = bool(asked)
        if len(asked) != 1:
            return None
        first_user = str(asked[0].payload.get("content", "")).strip()
        if not first_user:
            return None
        replies = trace.events_of(schema.MESSAGE_ASSISTANT)
        first_reply = str(replies[0].payload.get("content", "")).strip() if replies else ""
        conversation = f"User: {first_user}\n\nAssistant: {first_reply}"
        return self._start_behind(self._retitle(conversation, on_titled))

    async def _retitle(self, conversation: str, on_titled: Any) -> None:
        from makker.agent.titling import generate_session_title

        before = self.session.title
        title = await generate_session_title(self._model, conversation)
        if not title or self.session.title != before:  # renamed by hand meanwhile
            return
        with contextlib.suppress(Exception):  # session may be closing; never raise here
            self.session.retitle(title)
        if on_titled is not None:
            await _told(on_titled, title)

    def suggest_next(self, on_ready: Callable[[dict[str, Any]], Any]) -> asyncio.Task[None] | None:
        """After a turn that ran something, write the card with what could follow
        (``agent.next_steps``), where something does, and give it, as the trace has it,
        to ``on_ready`` (sync or async).

        Best-effort like the title, and dropped when the user has gone on meanwhile. Only
        where somebody watches, and not with a local model: the call would take the
        conversation's place in its memory, and the next answer would wait for that.
        """
        from makker.user_config import load_user_config

        off = self._model is None or runs_here(self._model)
        off = off or load_user_config().next_steps is False
        if off or not self.approval.attended or self.session.queue.items:
            return None
        trace = self.session.trace
        asked = [e for e in trace.events_of(schema.MESSAGE_USER) if not e.payload.get("note")]
        began = max((e.id for e in asked if not e.payload.get("joined")), default=0)
        replies = trace.events_after(began, kinds=(MESSAGE_ASSISTANT,))
        if not (began and replies and trace.events_after(began, kinds=(schema.TOOL_CALL,))):
            return None
        said = [content_to_str(e.payload.get("content") or "") for e in [*asked, replies[-1]]]
        cards = trace.events_of(schema.NEXT_STEPS)
        offered = [request for e in cards for request in e.payload["requests"]]
        return self._start_behind(self._suggest_next(said, offered, self._turns, on_ready))

    async def _suggest_next(
        self, said: list[str], offered: list[str], turn: int, on_ready: Any
    ) -> None:
        from makker.agent.next_steps import propose

        *asked, reply = said
        with contextlib.suppress(Exception):  # the user can do without
            card = await propose(self._model, asked, reply, offered)
            if card is not None and self._turns == turn:
                self.session.trace.append(schema.NEXT_STEPS, card.model_dump())
                await _told(on_ready, card.model_dump())

    def _start_behind(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self._behind.add(task)
        task.add_done_callback(self._behind.discard)
        return task

    @property
    def runner(self) -> TurnRunner:
        """The turn runner for this session, built once and reused."""
        if self._runner is None:
            self._runner = TurnRunner(
                self.agent,
                thread_id=self.session.session_id,
                trace=self.session.trace,
                news=self._news,
            )
        return self._runner

    async def aclose(self) -> None:
        """Tear down the kernel and checkpointer, then close the session."""
        self.session.queue.clear()
        self.stop_rewarming()
        for task in (self._applying, self.study_task):
            if task is not None:
                task.cancel()
        if self.warmup_task is not None and not self.warmup_task.done():
            self.warmup_task.cancel()
            # Await the cancellation before closing the kernel: warm-up may be mid-eval,
            # whose shielded interrupt/restart recovery would otherwise race the kernel
            # teardown below (the CLI path awaits here too).
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.warmup_task
        stack, self._exit_stack = self._exit_stack, None
        try:
            if stack is not None:
                await stack.aclose()
        finally:
            with contextlib.suppress(Exception):
                self.session.finalize()

    @classmethod
    async def start(
        cls,
        *,
        surface: str,
        model: str | None = None,
        session_id: str | None = None,
        resume: bool = False,
        approval_mode: str | None = None,
        workspace: Path | None = None,
        state_root: Path | None = None,
        julia_project: Path | None = None,
        threads: str | None = None,
        add_dirs: Sequence[Path] = (),
        ephemeral_memory: bool = False,
        user_skills: bool = True,
        open_windows: bool = False,
        discover: bool = True,
        entry_points: bool = True,
        warmup: bool = True,
        virtual_display: bool = True,
        allow_missing_credential: bool = False,
        with_agent: bool = True,
        attended: bool = False,
        plugins: Sequence[Plugin] = (),
        sysimage: bool | None = None,
        mcp: bool = True,
        mcp_config: Sequence[Path] = (),
        julia: bool | None = None,
    ) -> SessionHost:
        """Stand up a real session: its REPLs, its plugins and its agent.

        The one bootstrap for every front end. ``surface`` names the front end
        driving the session (``tui``/``cli``/``web``) and selects which
        plugins and surface-tuned tools apply. What the session holds open (its
        REPLs, the SQLite checkpointer) is entered on an ``AsyncExitStack`` held
        by the host, so it stays open until ``aclose``.

        The session's plugins are those installed on the machine, ``plugins``
        (made in Python by the caller), and those of its list: what a resumed
        session had, else the project's. Each is a layer of the agent. The Julia
        and the Python REPL each make their environment and their process on
        their first call. Where a plugin brings Julia packages, Julia begins at
        once, behind the open session, and a call that comes early waits for
        it. The project's Julia environment is made from every plugin's
        packages; ``julia_project`` is one to use as it is instead.

        ``discover=False`` gives the session only what the call passes: no
        installed (entry-point) plugins, none of the project's list, no MCP
        servers. ``entry_points=False`` leaves out the installed ones alone, for
        a run that must not depend on what else the machine has (an eval
        sample, whose folder lists its plugins). ``warmup=False`` skips loading
        the plugins' warm-up packages and the plot stack once Julia is up.
        ``virtual_display=False`` skips the per-session Xvfb.
        ``allow_missing_credential=True`` lets an interactive front end come up
        with no agent when the model's provider key is missing, so the user can
        supply it in-app and rebuild via ``reconfigure``. ``with_agent=False``
        builds no agent at all, for a front end whose agent is someone else's and
        only calls the session's tools (the MCP server). ``attended`` says that a
        person can answer what the agent asks (``agent/ask.py``). ``sysimage`` overrides
        the workspace's own on/off setting for this session. ``mcp=False`` starts
        none of the user's MCP servers; ``mcp_config`` adds config files for this
        launch. Neither applies without an agent or with ``discover=False``.

        ``julia`` says whether the session has a Julia REPL (default: whether
        there is a Julia on the machine). It has a Python REPL unless the
        workspace turns it off (``[python] enabled``) and no plugin needs
        Python packages.
        """

        from contextlib import AsyncExitStack

        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        from makker import sysimage as sysimage_mod
        from makker.agent.builder import build_agent
        from makker.agent.subagent_repls import SubagentRepls
        from makker.credentials import missing_credential, withheld_env_vars
        from makker.julia.requirements import check_julia, julia_on_machine
        from makker.julia.threads import resolve_compute_threads, subagents_at_once
        from makker.models import resolve_model
        from makker.paths import workspace_root, workspace_state_dir
        from makker.plugins.base import discover_plugins
        from makker.session import Session, open_session_dir, session_dir
        from makker.user_config import load_user_config
        from makker.workspace import (
            load_workspace_config,
            user_owns_root_project,
            workspace_julia_env,
        )

        # Blocking work here runs off the event loop, which serves every session.
        ws = (workspace or workspace_root()).resolve()
        if state_root is None:
            # The folder's own record, which makes it a project a window lists.
            from makker import projects

            state_root = workspace_state_dir(ws)
            projects.record(ws)
        if julia is None:
            # Asked afresh for each session: a long-running server can outlive a
            # Julia update.
            check_julia.cache_clear()
            julia = julia_on_machine()
        if julia:
            # Makker's own Julia, where setup fetched one: first on this
            # process's PATH from here on, where the session's Julia and its
            # jobs look for it.
            from makker.julia.fetch import use_own

            use_own()
        workspace_config = load_workspace_config(ws)
        # The session's own plugin list: what it had when it is resumed, else
        # the project's.
        entries = None
        if resume and session_id:
            entries = listing.recorded(session_dir(session_id, state_root=state_root))
        if entries is None:
            entries = listing.project_list(ws, workspace_config)
        # Each plugin folder of the list is a layer of the agent below, with
        # what it needs; one that needs Python packages gives the session its
        # Python REPL.
        plugin_folders: list[tuple[Any, list[Any]]] = []
        plugin_problems: list[str] = []
        serves = mcp and with_agent and discover
        layers = listing.with_settings(tuple(entries)) if serves else tuple(entries)
        if discover:
            plugin_folders, problems = requirements.load_checked(
                layers, ws, workspace_config.executables, julia=bool(julia)
            )
            plugin_problems = list(problems)
            for problem in plugin_problems:
                print(f"note: {problem}", file=sys.stderr)
        python = workspace_config.python is not False or any(
            item.python_packages for item, _ in plugin_folders
        )
        # Those installed on the machine, then the caller's, then the list's.
        fixed = [*(discover_plugins() if discover and entry_points else ()), *plugins]
        all_plugins = [
            *fixed,
            *(plugin_folder.plugin(item, needs) for item, needs in plugin_folders),
        ]
        # Model precedence is resolved here, once, for every front end: explicit
        # request > the model a resumed session last ran > workspace config >
        # user config > env > default.
        if model is None and resume and session_id:
            from makker.session import recorded_model

            model = recorded_model(session_dir(session_id, state_root=state_root))
        resolved_model = resolve_model(
            model,
            workspace_model=workspace_config.model,
            user_model=load_user_config().model,
        )

        def julia_plugins(names: Sequence[str]) -> list[Plugin]:
            """The plugins whose Julia packages the project's environment is made
            with, for the list ``names``: the session's own and those a plugin
            asks for by name."""
            return environments.of_project(names if discover else (), ws, fixed)

        control = listing.PluginControl(ws, tuple(entries)) if discover else None
        # The environment a plugin added to the session brings its Julia
        # packages to: the one Makker makes for the project, not one given here
        # or a folder's own.
        julia_env = None
        if julia and julia_project is None and not user_owns_root_project(ws):
            julia_env = workspace_julia_env(ws)

        sid, sdir = open_session_dir(session_id, state_root=state_root)
        compute_threads = resolve_compute_threads(threads)
        env = _repl_env(ws, compute_threads)
        sysimage_enabled = sysimage_mod.resolve_enabled(
            sysimage, workspace_enabled=workspace_config.sysimage
        )

        stack = AsyncExitStack()
        session: Session | None = None
        try:
            # The MCP servers start now and connect while the rest starts.
            mcp_hub, mcp_statuses = None, []
            if serves:
                mcp_hub, mcp_statuses = await _begin_mcp(stack, ws, sdir, mcp_config, layers)

            julia_repl, julia_start = None, None
            if julia:
                julia_start = SessionJulia(
                    workspace=ws,
                    state_dir=sdir,
                    stack=stack,
                    env=env,
                    threads=compute_threads,
                    plugins=lambda: julia_plugins(control.entries() if control else entries),
                    project=julia_project,
                    own_env=julia_env,
                    sysimage=sysimage_enabled,
                    virtual_display=virtual_display,
                    warmup=warmup,
                    surface=surface,
                )
                julia_repl = julia_start.repl()
                stack.push_async_callback(julia_repl.aclose)

            def python_in(folder: Path) -> Any:
                # Nothing starts here: the REPL makes its environment and its
                # process on the first call, so a session that never runs Python
                # pays nothing.
                from makker.python.repl import PythonRepl

                return PythonRepl(
                    ws,
                    env=env,
                    env_remove=withheld_env_vars(),
                    stderr_file=folder / "python-startup.log",
                    figures_dir=folder / "python-figures",
                )

            def make_python() -> Any:
                repl = python_in(sdir)
                stack.push_async_callback(repl.aclose)
                return repl

            python_repl = make_python() if python else None
            jobs = None
            if os.environ.get("MAKKER_JOBS", "1") != "0":
                jobs = Jobs(
                    ws,
                    session_id=sid,
                    # As the REPLs have it: the same threads, display and
                    # Julia environment, which a reset may change.
                    env=env,
                    julia_project=lambda: (julia_repl and julia_repl.env_dir) or julia_project,
                    cores=load_user_config().job_cores,
                    # A session whose tools another agent calls (`with_agent` off)
                    # has that agent's own waits: its REPL calls are no jobs.
                    eval_wait=float(os.environ.get("MAKKER_EVAL_WAIT", "120"))
                    if with_agent
                    else None,
                )

            numbers = itertools.count(1)

            def own_repl(language: str, task: str) -> Any:
                folder = sdir / "subagents" / str(next(numbers))
                folder.mkdir(parents=True, exist_ok=True)
                if language == "julia":
                    repl = julia_start.subagent_repl(folder, task, subagent_repls)
                else:
                    repl = python_in(folder)
                host._follow(language.capitalize(), repl, task)
                return repl

            subagent_repls = SubagentRepls(own_repl, jobs=jobs, at_once=subagents_at_once())
            stack.push_async_callback(subagent_repls.aclose)
            if jobs is not None:
                # Pushed last, so closed first: its evals end before their REPLs do.
                stack.push_async_callback(jobs.aclose)
            opened = Session.resume if resume else Session.create
            session = opened(
                julia=julia_repl,
                plugins=list(dict.fromkeys(plugin.name for plugin in all_plugins)),
                session_id=sid,
                state_root=state_root,
                workspace=ws,
                ephemeral_memory=ephemeral_memory,
                open_windows=open_windows,
                surface=surface,
            )
            stack.callback(session.drop_empty_output)
            session.user_skills = user_skills
            session.label = _label(all_plugins)
            session.python = python_repl
            session.jobs = jobs
            if with_agent:
                session.subagent_repls = subagent_repls
            if jobs is not None:
                if with_agent:
                    from makker.agent.queued import message_for_this_agent

                    jobs.cut_short = partial(message_for_this_agent, session.queue)
                jobs.on_event = lambda event, job: session.trace.append(
                    JOB, trace_payload(event, job)
                )
            session.plugin_control = control
            ckpt_path = session.state_dir / "checkpoints.sqlite"
            checkpointer = await stack.enter_async_context(
                AsyncSqliteSaver.from_conn_string(str(ckpt_path))
            )
            if mcp_hub is not None:
                mcp_statuses = [*mcp_statuses, *await mcp_hub.ready()]
                all_plugins = [*all_plugins, *mcp_hub.plugins()]
            mcp_window = _record_mcp(session, mcp_statuses, resolved_model)
            # One policy for the graph and the host, so the front end's changes reach
            # the graph (an unknown mode fails here, before anything starts).
            approval = ApprovalPolicy(
                approval_mode,
                workspace=ws,
                store=session.state_dir / "approval-gate.json",
                allowed_servers=lasting_allows(mcp_statuses),
                attended=attended,
            )
            if not with_agent:
                agent, backend = None, None
            elif allow_missing_credential and missing_credential(resolved_model) is not None:
                # The provider key isn't set, so building the model would crash.
                # Come up without an agent; the front end collects the key and
                # rebuilds through ``reconfigure``.
                agent, backend = None, None
            else:
                await cls.measure_model(resolved_model)
                agent, backend = build_agent(
                    session,
                    model=resolved_model,
                    checkpointer=checkpointer,
                    approval_mode=approval,
                    surface=surface,
                    plugins=all_plugins,
                    added_dirs=add_dirs or None,
                )
        except BaseException:
            await stack.aclose()
            if session is not None:
                session.finalize()
            if not resume:
                # A new session that never started holds nothing of the user's; left
                # on disk it would be listed as an empty session to resume.
                shutil.rmtree(sdir, ignore_errors=True)
                if session is not None:
                    shutil.rmtree(session.output_dir, ignore_errors=True)
            raise

        host = cls(
            session=session,
            agent=agent,
            backend=backend,
            exit_stack=stack,
            checkpointer=checkpointer,
            model=resolved_model,
            approval_mode=approval,
            surface=surface,
            plugins=all_plugins,
            workspace=ws,
            add_dirs=add_dirs,
        )
        if julia_start is not None:
            julia_start.host = host
        host.mcp_servers = mcp_statuses
        host.plugin_entries = tuple(entries)
        host.plugin_folders = plugin_folders
        host.plugin_problems = plugin_problems
        host._served_plugins = layers
        host._make_python = make_python
        host.julia_env = julia_env
        host._env_plugins = julia_plugins
        host.julia_plugins = {p.name for p in in_environment(julia_plugins(entries), julia_env)}
        listing.record(session.state_dir, host.plugin_entries)
        if session.plugin_control is not None:
            session.plugin_control.host = host
        host._mcp_window = mcp_window
        host._mcp_hub = mcp_hub
        if mcp and with_agent and discover:
            host._mcp_launch = tuple(mcp_config)
        for name, repl in (("Julia", julia_repl), ("Python", python_repl)):
            if repl is not None:
                host._follow(name, repl)
        if julia_repl is not None and julia_plugins(entries):
            # A plugin brings Julia packages: Julia is made ready now, behind the
            # session. Its packages are compiled where they are not, then loaded.
            host._begin_julia = julia_repl.begin
            if not (resume and surface == "web"):
                host.wake_julia()
        return host


async def _told(on_message: Callable[[Any], Any], event: Any) -> None:
    outcome = on_message(event)
    if inspect.isawaitable(outcome):
        await outcome


def _repl_env(workspace: Path, compute_threads: int) -> dict[str, str]:
    """What a session's REPLs and jobs find in their environment."""
    from makker.julia.threads import HYPRE_THREADS_ENV_VAR, blas_thread_env, resolve_hypre_threads
    from makker.workspace import user_owns_root_project, workspace_dir

    env = {
        **blas_thread_env(compute_threads),
        HYPRE_THREADS_ENV_VAR: str(resolve_hypre_threads()),
    }
    if "PYTHONUSERBASE" not in os.environ and not user_owns_root_project(workspace):
        # A package's build script may install Python packages "for the
        # user" (`pip install --user`). In a session's REPLs that is the
        # project, not the home folder, where every project would share them.
        env["PYTHONUSERBASE"] = str(workspace_dir(workspace) / "python-user")
    return env


async def _begin_mcp(
    stack: AsyncExitStack,
    workspace: Path,
    session_dir: Path,
    launch: Sequence[Path],
    plugins: tuple[str, ...] | None = None,
) -> tuple[Any, list[Any]]:
    """Start connecting the configured MCP servers; the hub, or none to wait for.

    ``plugins`` is the session's plugin list, whose folders bring servers too;
    without one it is the project's.
    A config file that cannot be read is reported as a failed entry, never as a
    session that will not start. FastMCP is imported only when a server is on,
    and off the event loop (it takes about a second).
    """
    problems: list[str] = []
    extra = listing.servers(plugins, workspace) if plugins is not None else None
    entries = load_servers(workspace, launch=launch, extra=extra, problems=problems)
    unread = [ServerStatus("MCP config", "", "", FAILED, detail=p) for p in problems]
    if all(held_back(e) is not None for e in entries):
        return None, [*unread, *(status for e in entries if (status := held_back(e)) is not None)]
    module = await asyncio.to_thread(importlib.import_module, "makker.agent.mcp_tools")
    hub = module.McpHub(entries, workspace=workspace, log_dir=session_dir / "mcp")
    stack.push_async_callback(hub.aclose)
    hub.begin()
    return hub, unread


def _record_mcp(session: Session, statuses: list[Any], model: Any) -> int | None:
    """Record which MCP servers the session has and how each fared, with the model's
    context window when their tools take some of it (for the note on their size)."""
    if not statuses:
        return None
    window = None
    if any(s.tokens for s in statuses):
        with contextlib.suppress(Exception):  # a note is not worth a failed start
            window = context_budget(model).window if isinstance(model, str) else None
    payload = {"servers": [s.payload() for s in statuses], "window": window}
    session.trace.append(MCP_SERVERS, payload)
    return window
