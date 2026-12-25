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
import os
import shutil
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

from makker.agent.added_dirs import AddDirError, add_dir, added_dirs
from makker.agent.approval import ApprovalPolicy, build_resume_payload, parse_approval_mode
from makker.agent.job_tools import julia_busy, julia_jobs
from makker.agent.memory import ensure_memory_dir
from makker.agent.pictures import keep_linked_pictures
from makker.agent.turns import TurnRunner, TurnUserMessage
from makker.context_budget import context_budget
from makker.jobs.manager import duration, trace_payload
from makker.julia import prepared
from makker.julia.env_setup import (
    EnvSetupError,
    note_warm_load_failure,
    project_has_package,
    unsatisfiable,
    why_unsatisfiable,
)
from makker.julia.requirements import JuliaRequirementError
from makker.julia.warmup import (
    HYPRE_THREADS_SETUP,
    NO_WINDOWS,
    WEB_BACKEND_SETUP,
    WarmPackage,
)
from makker.mcp_servers import (
    FAILED,
    ServerStatus,
    held_back,
    lasting_allows,
    load_servers,
    start_notes,
)
from makker.models import DEFAULT_MODEL
from makker.paths import workspace_memory_dir
from makker.plugins import environments, listing
from makker.plugins import folder as plugin_folder
from makker.plugins.base import (
    collect_branding,
    collect_warm_code,
    replace_host_context,
    select_for_surface,
)
from makker.plugins.folder import AgentCanAdd, PluginError
from makker.surfaces import renders_in_browser
from makker.trace import schema
from makker.trace.schema import JOB, MCP_SERVERS, MESSAGE_ASSISTANT, PLUGINS
from makker.workspace import load_workspace_config, warm_failure_is_current

if TYPE_CHECKING:
    from contextlib import AsyncExitStack
    from pathlib import Path

    from makker.plugins.base import Plugin
    from makker.session import Session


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


def _in_environment(plugins: Sequence[Plugin], env: Path | None) -> list[Plugin]:
    """Those of ``plugins`` whose packages the Julia environment ``env`` lists.
    Every one before that environment is made, and in a project with an
    environment that is not Makker's to make (``env`` is ``None``)."""
    if env is None or not (env / "Project.toml").is_file():
        return list(plugins)
    return [plugin for plugin in plugins if project_has_package(env, plugin.julia.package)]


def _running(julia: Any) -> bool:
    """Whether a session's Julia has a process: a REPL that has not had its
    first call has none, and nothing loaded."""
    return getattr(julia, "kernel", julia) is not None


def _drop_staged(staging: asyncio.Future[Path | None]) -> None:
    """Remove the folder a staging that nobody waits for any more has made."""
    if not staging.cancelled() and staging.exception() is None and staging.result():
        shutil.rmtree(staging.result(), ignore_errors=True)


def _on_project(julia: Any) -> bool:
    """Whether a session's Julia is on the project's environment, not one the
    agent chose (``JuliaRepl.use``)."""
    return getattr(julia, "chosen", None) is None


def _reached(
    plugins: Sequence[Plugin], julia: Any, project_env: Path | None, runs_on: Path | None
) -> list[Plugin]:
    """Those of ``plugins`` whose packages the session's Julia finds: in the
    project's environment, or in the one the agent started it on (``runs_on``),
    with the project's behind a folder Makker did not make."""
    if _on_project(julia):
        return _in_environment(plugins, project_env)
    found = _in_environment(plugins, runs_on)
    if runs_on is not None and _behind(runs_on, julia.made):
        found += [p for p in _in_environment(plugins, project_env) if p not in found]
    return found


def _behind(env_dir: Path, made: Any) -> dict[str, str]:
    """What Julia on ``env_dir`` is started with so that it finds Makker's own
    packages (figures, plot helpers, the plot backends) where the folder does
    not have them: the project's environment, behind it on the load path.
    Nothing for an environment Makker made, which has them."""
    if made is None or env_dir in (made.path, *made.apart.values()) or prepared.is_copy(env_dir):
        return {}
    # An empty entry is Julia's own load path: the folder's packages come first.
    before = os.environ.get("JULIA_LOAD_PATH", "")
    return {"JULIA_LOAD_PATH": os.pathsep.join([before, str(made.path)])}


# What is refused while the agent is rebuilt around a change of its plugins or
# of the MCP servers.
CHANGING = "the session is changing its plugins or tools: try again when that is done"

# How often a change of plugins made while a turn ran looks for the turn's end.
_IDLE_POLL_S = 0.5

# How long the agent has to read a message once its waits have been let go of,
# before the turn is stopped for it: something else in the step still runs.
_LET_GO_S = 1.5

# What a Julia call is told when it arrives before the packages are built.
COMPILING = (
    "The Julia packages of {} are being compiled for this machine, which takes some "
    "minutes the first time."
)
# What a Julia call that comes meanwhile is told besides.
CALL_WAITS = " This call runs when they are ready."


def _label(plugins: Sequence[Plugin]) -> str:
    """What a session with ``plugins`` is called: their titles."""
    return ", ".join(dict.fromkeys(plugin.label for plugin in plugins if plugin.title))


def _warm_packages(
    known: WarmPackage, env: Path, plugins: Sequence[Plugin]
) -> tuple[WarmPackage, list[str]]:
    """The first warm-up package of ``plugins`` that the Julia environment ``env``
    has, ``known`` where it is that one, and the others, to load after it."""
    warm = [
        plugin
        for plugin in plugins
        if plugin.julia is not None
        and plugin.julia.warm_package
        and project_has_package(env, plugin.julia.warm_package)
    ]
    if not warm:
        return WarmPackage(""), []
    first = warm[0]
    if known.name != first.julia.warm_package:
        known = WarmPackage(
            first.julia.warm_package,
            first.julia.package,
            available=not warm_failure_is_current(env),
            on_unavailable=partial(note_warm_load_failure, env),
        )
    return known, list(dict.fromkeys(p.julia.warm_package for p in warm[1:]))


async def _load_warm_packages(
    session: Session, julia: Any, env: Path, plugins: Sequence[Plugin]
) -> None:
    """Load the warm-up packages of ``plugins`` into a running ``julia``, so
    what they compiled ahead is there for the first solve and the first plot."""
    session.warm, others = _warm_packages(session.warm, env, plugins)
    if not session.warm.name and not others:
        return
    with contextlib.suppress(Exception):  # an optimisation: the session works without
        await session.warm.load(julia, others)
        await julia.eval(HYPRE_THREADS_SETUP)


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
        # The change under way: the plugin as it was asked for, and whether it
        # is turned on.
        self.changing_plugin: dict[str, Any] | None = None
        # Applies a change of plugins made while a turn ran, once none runs.
        self._applying: asyncio.Task[None] | None = None
        # Told when such a change is applied: a page shows the plugins again.
        self.on_plugins_applied: Callable[[], Awaitable[None]] | None = None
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
        self._warmup_task: Any | None = None
        # Stops the warm-up from running again after a restart; set by ``start``.
        self._stop_rewarming: Callable[[], None] = lambda: None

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
        served = self.plugin_entries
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
            try:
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
            for plugin in borrowed if _running(julia) else ():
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
        if brought and _running(julia) and _on_project(julia):
            plugins = await asyncio.to_thread(self._env_plugins, entries)
            await _load_warm_packages(self.session, julia, self.julia_env, plugins)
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
        if _running(self.session.julia):
            _, lent = environments.asked(self.plugin_entries, workspace)
            there = {plugin.name for plugin in _in_environment(lent, self.julia_env)}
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
        """Have the agent told anew what its plugins need, once no turn runs: the
        user said where a program is."""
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
        on_project = _running(julia) and _on_project(julia)
        if on_project and julia_jobs(self.session, within_wait=True):
            # Julia is asked what it has loaded, which would wait for the code
            # it runs, with every other plugin change behind: even a call still
            # within its wait can run for hours.
            if by == "agent" and (busy := julia_busy(self.session)):
                raise PluginError(busy.removeprefix("ERROR: ").removesuffix("."))
            raise PluginError("Julia is busy with a run. Let it finish or stop it, then try again")
        try:
            # The environment of a Julia that runs is made. What that could not
            # take is not brought in under it here, unchecked.
            if not on_project:
                had = await asyncio.to_thread(self._env_plugins, self.plugin_entries)
                await asyncio.to_thread(prepared.project_env, workspace, had)
        except (EnvSetupError, JuliaRequirementError) as exc:
            raise PluginError(
                f"{name} was not added: this project's Julia environment could not be made: {exc}"
            ) from exc
        staging = asyncio.ensure_future(asyncio.to_thread(prepared.stage, workspace, plugin))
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
            if _running(julia) and _on_project(julia):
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
                plugin_folder.load_checked, self.plugin_entries, workspace, programs, julia=julia
            )
            had = {item.name for item, _ in self.plugin_folders}
            if julia:
                # The session has the Julia packages of those its environment lists.
                listed = await asyncio.to_thread(self._env_plugins, self.plugin_entries)
                listed = _reached(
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

    def _servers_changed(self) -> bool:
        from makker.paths import workspace_root

        workspace = self.workspace or workspace_root()
        before, now = (
            {(server.name, server.digest) for server in listing.servers(entries, workspace)}
            for entries in (self._served_plugins, self.plugin_entries)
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
        Raises ``HostBusy`` beside a turn, or before an approval is answered.
        """
        from makker.agent.summarization import (
            COMPACTION_NOTE,
            MANUAL_KEEP_MESSAGES,
            compact_thread,
        )

        if self._driving:
            raise HostBusy("wait for the turn to end, then try again")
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
        return COMPACTION_NOTE, result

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
        jobs = self.session.jobs
        for job in jobs.eval_jobs() if jobs is not None else ():
            if job.repl is repl and not job.task.done():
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

    @property
    def warmup_task(self) -> Any | None:
        """The background Julia warm-up, for a front end that shows warm status."""
        return self._warmup_task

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
                self._keep_linked_pictures(said)
            if not result.interrupts:
                await self._settle_turn()
                if self.plugins_waiting:
                    await self._apply_changed_plugins()
            return result
        finally:
            self._driving -= 1
            self.session.queue.on_joined = None

    def _keep_linked_pictures(self, since: int) -> None:
        """Keep a copy of the pictures the agent's replies since ``since`` link."""
        for event in self.session.trace.events_after(since, kinds=(MESSAGE_ASSISTANT,)):
            keep_linked_pictures(self.session, str(event.payload.get("content") or ""))

    async def _settle_turn(self) -> None:
        """End-of-turn duties once no approval is pending (best-effort).

        Rewrites any report's sidecar transcript so it includes the model's
        closing message (``write_report`` runs mid-turn).
        """
        self.approval.settled()
        with contextlib.suppress(Exception):
            # Off the event loop: it reads and renders the whole session.
            await asyncio.to_thread(self.session.refresh_report_transcripts)

    def maybe_title(self, on_titled: Any = None) -> asyncio.Task[None] | None:
        """After the first turn, upgrade the first-prompt title to an LLM one.

        Fire-and-forget and once per session: the first-prompt title already
        shows in listings, so this only improves it from what the exchange was
        actually about. Runs only when exactly one user message is recorded and
        is wholly best-effort. ``on_titled`` (sync or async) is called with the
        new title so a front end can refresh its display. Returns the task so
        the caller can hold a reference.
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
        return asyncio.create_task(self._retitle(conversation, on_titled))

    async def _retitle(self, conversation: str, on_titled: Any) -> None:
        from makker.agent.titling import generate_session_title

        before = self.session.title
        title = await generate_session_title(self._model, conversation)
        if not title or self.session.title != before:  # renamed by hand meanwhile
            return
        with contextlib.suppress(Exception):  # session may be closing; never raise here
            self.session.retitle(title)
        if on_titled is not None:
            outcome = on_titled(title)
            if inspect.isawaitable(outcome):
                await outcome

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
        self._stop_rewarming()
        if self._applying is not None:
            self._applying.cancel()
        if self._warmup_task is not None and not self._warmup_task.done():
            self._warmup_task.cancel()
            # Await the cancellation before closing the kernel: warm-up may be mid-eval,
            # whose shielded interrupt/restart recovery would otherwise race the kernel
            # teardown below (the CLI path awaits here too).
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._warmup_task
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
        only calls the session's tools (the MCP server). ``sysimage`` overrides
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
        from makker.agent.builder import resolve_package_sources as resolve_sources
        from makker.agent.subagent_repls import SubagentRepls
        from makker.credentials import missing_credential, withheld_env_vars
        from makker.julia.precompile import julia_defaults
        from makker.julia.repl import JuliaRepl
        from makker.julia.requirements import check_julia, julia_on_machine
        from makker.julia.session import FIGURES_JL
        from makker.julia.threads import (
            HYPRE_THREADS_ENV_VAR,
            SUBAGENT_THREADS,
            blas_thread_env,
            resolve_compute_threads,
            resolve_hypre_threads,
            subagents_at_once,
        )
        from makker.julia.warmup import YieldsToWork, past_loading
        from makker.kernel import JuliaKernel, KernelConfig
        from makker.models import resolve_model
        from makker.paths import workspace_root, workspace_state_dir
        from makker.plugins.base import discover_plugins
        from makker.session import Session, open_session_dir, session_dir
        from makker.user_config import load_user_config
        from makker.workspace import (
            load_workspace_config,
            user_owns_root_project,
            workspace_dir,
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
        if discover:
            plugin_folders, problems = plugin_folder.load_checked(
                entries, ws, workspace_config.executables, julia=bool(julia)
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

        def names_now() -> Sequence[str]:
            # The list as it is now, not at the start.
            return control.entries() if control is not None else entries

        control = listing.PluginControl(ws, tuple(entries)) if discover else None
        # The environment a plugin added to the session brings its Julia
        # packages to: the one Makker makes for the project, not one given here
        # or a folder's own.
        julia_env = None
        if julia and julia_project is None and not user_owns_root_project(ws):
            julia_env = workspace_julia_env(ws)

        sid, sdir = open_session_dir(session_id, state_root=state_root)
        compute_threads = resolve_compute_threads(threads)
        env = {
            **blas_thread_env(compute_threads),
            HYPRE_THREADS_ENV_VAR: str(resolve_hypre_threads()),
        }
        if "PYTHONUSERBASE" not in os.environ and not user_owns_root_project(ws):
            # A package's build script may install Python packages "for the
            # user" (`pip install --user`). In a session's REPLs that is the
            # project, not the home folder, where every project would share them.
            env["PYTHONUSERBASE"] = str(workspace_dir(ws) / "python-user")
        sysimage_enabled = sysimage_mod.resolve_enabled(
            sysimage, workspace_enabled=workspace_config.sysimage
        )

        stack = AsyncExitStack()
        session: Session | None = None
        try:
            # The MCP servers start now and connect while the rest starts.
            mcp_hub, mcp_statuses = None, []
            if mcp and with_agent and discover:
                mcp_hub, mcp_statuses = await _begin_mcp(stack, ws, sdir, mcp_config, entries)

            julia_repl: Any = None
            if julia:

                def make_env(folder: Path) -> prepared.Made:
                    if julia_project is not None:
                        return prepared.Made(julia_project)
                    return prepared.project_env(folder, julia_plugins(names_now()))

                def building() -> str | None:
                    # What a call that comes before Julia is up waits for, when
                    # that is long: packages compiled for this machine.
                    if julia_project is not None:
                        return None
                    wanted = julia_plugins(names_now())
                    if not prepared.due(ws, wanted):
                        return None
                    due = [p.label for p in prepared.unprepared(ws, wanted)]
                    said = COMPILING.format(" and ".join(due) or "this project")
                    if switched := prepared.julia_changed(ws):
                        said = f"{switched} {said}"
                    return said + CALL_WAITS

                display = asyncio.Lock()

                async def start_kernel(
                    repl: JuliaRepl,
                    env_dir: Path,
                    log: Path,
                    threads: int,
                    set_up: Callable[[Any, Path], Awaitable[Any]],
                    **own_env: str,
                ) -> Any:
                    """Julia on ``env_dir`` for ``repl``, as ``set_up`` gives it."""
                    # On a headless box GLMakie needs a virtual display just to
                    # load. Best-effort: without it the session still runs and
                    # plotting errors at first use. One for the session: a Julia
                    # that starts later is given the display the first one got.
                    async with display:
                        if virtual_display and "DISPLAY" not in env:
                            await asyncio.to_thread(_add_headless_display, stack, env)
                    image = await asyncio.to_thread(
                        sysimage_mod.decide, ws, env_dir, enabled=sysimage_enabled
                    )
                    if image.blocks:
                        said = sysimage_mod.not_used(image)
                        repl.env_note = " ".join(filter(None, [repl.env_note, said]))
                    config = KernelConfig(
                        julia_project=env_dir,
                        sysimage=image.path,
                        stderr_file=log,
                        cwd=ws,
                        env={
                            **julia_defaults(),
                            **env,
                            **own_env,
                            "MAKKER_FIGURES": str(repl.figures_dir),
                            **_behind(env_dir, repl.made),
                        },
                        env_remove=withheld_env_vars(),
                        threads=str(threads),
                        load=(FIGURES_JL,),
                    )
                    started = await JuliaKernel(config).__aenter__()
                    try:
                        return await set_up(started, env_dir)
                    except BaseException:
                        # Not the REPL's yet, so closed here: no process is left behind.
                        with contextlib.suppress(Exception):
                            await started.__aexit__(None, None, None)
                        raise

                async def start_julia(env_dir: Path) -> Any:
                    log = sdir / "julia-startup.log"
                    return await start_kernel(julia_repl, env_dir, log, compute_threads, set_up)

                async def set_up(started: Any, env_dir: Path) -> Any:
                    # The session's tools go through the wrapper, the warm-up gets
                    # the kernel itself. That is what tells the two apart: an eval
                    # arriving at the wrapper is real work, and drops whatever is
                    # left of the warm-up before taking the kernel, so a user who
                    # acts early never waits behind it.
                    yielding = YieldsToWork(started)
                    wanted = julia_plugins(names_now())
                    session.warm, others = _warm_packages(session.warm, env_dir, wanted)
                    # Julia is not on ``env_dir`` until it is set up: the REPL's own
                    # folder is still the one before, or none.
                    reached = _reached(wanted, julia_repl, julia_env, env_dir)
                    host.julia_plugins = {p.name for p in reached}
                    # Where the packages' sources are, for the prompt.
                    await host.julia_built(await asyncio.to_thread(resolve_sources, env_dir))
                    if warmup:
                        # What it loads goes first: a package's compiled code holds
                        # only in the order it was compiled in.
                        loading = begin_warmup(started, yielding, others)
                        if host._warmup_task is not None:
                            await past_loading(host._warmup_task, loading)
                    return yielding

                julia_repl = JuliaRepl(
                    ws,
                    start=start_julia,
                    prepare=make_env,
                    building=building,
                    figures_dir=sdir / "julia-figures",
                )
                stack.push_async_callback(julia_repl.aclose)

            def python_in(folder: Path) -> Any:
                # Nothing starts here: the REPL makes its environment and its
                # process on the first call, so a session that never runs Python
                # pays nothing.
                from makker.python.session import PythonRepl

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
                from makker.jobs.manager import Jobs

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

            def julia_in(folder: Path, task: str) -> Any:
                """A subagent's Julia: the packages the session's has, on fewer
                cores, with still pictures only."""
                threads = min(compute_threads, SUBAGENT_THREADS)
                hypre = str(min(resolve_hypre_threads(), threads))

                async def start(env_dir: Path) -> Any:
                    await subagent_repls.julia_turn(task)
                    log = folder / "julia-startup.log"
                    own = {HYPRE_THREADS_ENV_VAR: hypre}
                    return await start_kernel(repl, env_dir, log, threads, set_up, **own)

                async def set_up(started: Any, env_dir: Path) -> Any:
                    async def load(_restart: object = None) -> None:
                        wanted = julia_plugins(names_now())
                        warm, others = _warm_packages(WarmPackage(""), env_dir, wanted)
                        steps = [NO_WINDOWS]
                        with contextlib.suppress(Exception):  # it works without
                            if warm.name or others:
                                await warm.load(started, others)
                                # As in the browser: plotters that ask for a backend
                                # one can interact with run, and none opens a window.
                                steps += [HYPRE_THREADS_SETUP, WEB_BACKEND_SETUP]
                            for step in steps:
                                await started.eval(step)

                    await load()
                    started.on_restart(load)
                    return started

                def waiting() -> str | None:
                    if subagent_repls.waits(task):
                        return "Julia starts here when that of another subagent has ended."
                    return building()

                repl = JuliaRepl(
                    ws,
                    start=start,
                    prepare=make_env,
                    building=waiting,
                    figures_dir=folder / "julia-figures",
                )
                return repl

            numbers = itertools.count(1)

            def own_repl(language: str, task: str) -> Any:
                folder = sdir / "subagents" / str(next(numbers))
                folder.mkdir(parents=True, exist_ok=True)
                return julia_in(folder, task) if language == "julia" else python_in(folder)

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

        def begin_warmup(kernel: Any, yielding: Any, others: Sequence[str]) -> asyncio.Event:
            # Load the plugins' warm-up packages and prepare the surface's plot
            # backend. Only native capture needs an offscreen GL context. The
            # event is set once that is done.
            from makker.julia.warmup import start_warmup

            def warm() -> asyncio.Event:
                # Set once the warm-up is past loading; before that, cancelling it
                # would interrupt a `using` and take the kernel down with it.
                abandonable = asyncio.Event()
                host._warmup_task = start_warmup(
                    kernel,
                    session.warm,
                    others,
                    collect_warm_code(host.session_plugins),
                    abandonable=abandonable,
                    native_plotting=not renders_in_browser(surface),
                )
                yielding.set_warmup(host._warmup_task, abandonable)
                return abandonable

            def rewarm(_restart: object) -> Awaitable[None] | None:
                # A restart replaces the process and all the warm-up did in it (the
                # packages, HYPRE's threads, the `using GLMakie` plot code relies on),
                # so the new one is warmed the same way. What is left of the last
                # warm-up was meant for the old process. The kernel holds other
                # calls until the new one is past loading.
                stale = host._warmup_task
                if stale is not None and not stale.done():
                    stale.cancel()
                abandonable = warm()
                if host._warmup_task is None:
                    return None
                return past_loading(host._warmup_task, abandonable)

            loading = warm()
            # Removed first thing in ``aclose``, before the warm-up is cancelled: a
            # restart that cancel causes must not start another warm-up.
            host._stop_rewarming = kernel.on_restart(rewarm)
            return loading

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
        host.mcp_servers = mcp_statuses
        host.plugin_entries = tuple(entries)
        host.plugin_folders = plugin_folders
        host.plugin_problems = plugin_problems
        host._served_plugins = host.plugin_entries
        host._make_python = make_python
        host.julia_env = julia_env
        host._env_plugins = julia_plugins
        host.julia_plugins = {p.name for p in _in_environment(julia_plugins(entries), julia_env)}
        listing.record(session.state_dir, host.plugin_entries)
        if session.plugin_control is not None:
            session.plugin_control.host = host
        host._mcp_window = mcp_window
        host._mcp_hub = mcp_hub
        if mcp and with_agent and discover:
            host._mcp_launch = tuple(mcp_config)
        if julia_repl is not None and julia_plugins(entries):
            # A plugin brings Julia packages: Julia is made ready now, behind the
            # session. Its packages are compiled where they are not, then loaded.
            host._warmup_task = julia_repl.begin()
        return host


async def _told(on_message: Callable[[Any], Any], event: Any) -> None:
    outcome = on_message(event)
    if inspect.isawaitable(outcome):
        await outcome


class HostBusy(RuntimeError):
    """The session cannot take this change now; the message says what to wait for."""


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


def _add_headless_display(stack: AsyncExitStack, env: dict[str, str]) -> None:
    """Start an Xvfb for this session (headless boxes) and set ``DISPLAY`` in ``env``.

    The shared warm packages still load GLMakie for native capture and for
    packages that need it. On a machine with a real display this is a no-op;
    the Xvfb is tied to the session's exit stack.
    """
    from makker.display import managed_display, should_wrap_xvfb

    if not should_wrap_xvfb():
        return
    try:
        display = stack.enter_context(managed_display())
    except Exception as exc:  # missing/slow Xvfb must not break the session
        print(f"warning: could not start a virtual display for plotting ({exc}).", file=sys.stderr)
        return
    env["DISPLAY"] = display
