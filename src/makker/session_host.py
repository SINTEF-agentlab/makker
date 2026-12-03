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
import os
import shutil
import sys
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

from makker.agent.approval import ApprovalPolicy, parse_approval_mode
from makker.agent.turns import TurnRunner
from makker.surfaces import renders_in_browser

if TYPE_CHECKING:
    from contextlib import AsyncExitStack
    from pathlib import Path

    from makker.plugins.base import Plugin
    from makker.session import Session


# Sizing a local model is worth a note once it has taken this long: a model
# measured before, or any other model, is through in milliseconds.
_MEASURE_NOTE_AFTER_S = 1.5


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
        package_sources: Sequence[Any] = (),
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
        self._plugins = list(plugins)
        # The MCP servers this session started with, and how each fared; what
        # ``restart_mcp`` needs to start them again.
        self.mcp_servers: list[Any] = []
        # The project's plugin folders with what each needs, and the entries
        # of its list that named nothing.
        self.plugin_folders: list[tuple[Any, list[Any]]] = []
        self.plugin_problems: list[str] = []
        # Set while ``restart_mcp`` rebuilds the agent: no turn starts on it.
        self._rebuilding = False
        self._mcp_window: int | None = None
        self._mcp_hub: Any | None = None
        self._mcp_launch: tuple[Path, ...] | None = None
        # The resolved env package sources: kept so an in-place rebuild keeps the
        # read-only depot guard and the simulator's source-path prompt note.
        self._package_sources = list(package_sources)
        # Set once a content-aware (LLM) title has been generated for this session,
        # so the server only attempts it on the first turn.
        self.titled = False
        # At most one live WebSocket drives a session at a time: two would run
        # turns against the one kernel concurrently and corrupt its state. ``attach``
        # claims the session for a connection; ``detach`` releases it on disconnect.
        self._attached = False
        # Whether a turn is running; see the ``busy`` property.
        self._busy = False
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

    def set_busy(self, busy: bool) -> None:
        """Mark whether a turn is running, whoever is (or is no longer) watching."""
        self._busy = busy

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
        return self._busy or (self._active_turn is not None and not self._active_turn.done())

    @property
    def rebuilding(self) -> bool:
        """Whether ``restart_mcp`` is rebuilding the agent (no turn starts meanwhile)."""
        return self._rebuilding

    @property
    def mcp_notes(self) -> list[str]:
        """What to tell the user about the MCP servers at start: one that did not
        start, or tools that take much of the model's context."""
        from makker.mcp_servers import start_notes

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

        Raises ``ValueError`` for an unknown mode, leaving the current one.
        """
        self.approval.mode = parse_approval_mode(mode)

    @property
    def branding(self):
        """What this session's plugins call it, or ``None`` when unbranded.

        Only the layers that reach this surface count, so a plugin that
        renames the web UI does not rename a TUI it never runs in.
        """
        from makker.plugins.base import collect_branding, select_for_surface

        return collect_branding(select_for_surface(self._plugins, self._surface))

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
        from makker.agent.added_dirs import added_dirs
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
            plugins=self._plugins,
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
        from makker.plugins.base import replace_host_context

        changed = self.session.adopt_host_context(context)
        # Rewritten even when nothing changed, so the stored layer is the one
        # invariant that always holds: what the agent is told matches what the
        # session knows. Only the rebuild is conditional, because that is the
        # expensive half.
        self._plugins = replace_host_context(self._plugins, context)
        if changed and rebuild and self.agent is not None:
            self.reconfigure()
        return changed

    async def restart_mcp(self, change: Callable[[], Any] | None = None) -> list[Any]:
        """Make ``change`` (an edit of the config, run in a thread), then start the MCP
        servers again from their config as it is now and rebuild the agent.

        For a change made while the session runs: a server added, removed, turned
        on or off, or trusted. Raises ``HostBusy`` while a turn runs or waits on an
        approval, or another restart is under way; the check and the flag that
        keeps turns out are one step. A session started without them
        (``mcp=False``) only makes the change.
        """
        if self.agent is not None and await self.pending_interrupts():
            raise HostBusy("answer the pending approval first")
        if self.busy or self._rebuilding:
            raise HostBusy("wait for the turn to end, then try again")
        from makker.mcp_servers import lasting_allows

        self._rebuilding = True
        try:
            if change is not None:
                await asyncio.to_thread(change)
            stack = self._exit_stack
            if self._mcp_launch is None or self.workspace is None or stack is None:
                return self.mcp_servers
            if self._mcp_hub is not None:
                await self._mcp_hub.aclose()
                self._mcp_hub = None
            hub, statuses = await _begin_mcp(
                stack, self.workspace, self.session.state_dir, self._mcp_launch
            )
            if hub is not None:
                statuses = [*statuses, *await hub.ready()]
                if self._exit_stack is not stack:  # the session closed meanwhile
                    await hub.aclose()
                    return statuses
            self._mcp_hub = hub
            layers = hub.plugins() if hub is not None else []
            self._plugins = [c for c in self._plugins if not c.name.startswith("mcp:")]
            self._plugins += layers
            # An "always allow" was given to a program: it holds while the entry does.
            before = {s.name: (s.origin, s.digest) for s in self.mcp_servers}
            same = [s.name for s in statuses if before.get(s.name) == (s.origin, s.digest)]
            self.approval.reset_servers(keep=same, lasting=lasting_allows(statuses))
            self.mcp_servers = statuses
            self._mcp_window = _record_mcp(self.session, statuses, self._model)
            if self.agent is not None:
                self.reconfigure()
        finally:
            self._rebuilding = False
        return statuses

    @property
    def memory_dir(self):
        """The workspace memory directory for this session (created if needed)."""
        from makker.agent.memory import ensure_memory_dir
        from makker.paths import workspace_memory_dir

        return ensure_memory_dir(self.session.memory_dir(workspace_memory=workspace_memory_dir()))

    async def compact(self) -> tuple[str, Any | None]:
        """Summarize older turns to free context now.

        Returns the note to show and the ``CompactResult`` (``None`` when there
        was nothing to compact).
        """
        from makker.agent.summarization import (
            COMPACTION_NOTE,
            MANUAL_KEEP_MESSAGES,
            compact_thread,
        )
        from makker.models import DEFAULT_MODEL

        result = await compact_thread(
            self.agent,
            thread_id=self.session.session_id,
            model=self._model or DEFAULT_MODEL,
            backend=self.backend,
            trace=self.session.trace,
        )
        if result is None:
            return (
                f"Nothing to compact yet: the newest {MANUAL_KEEP_MESSAGES} messages are kept.",
                None,
            )
        return COMPACTION_NOTE, result

    def add_dir(self, path: str) -> str:
        """Give the agent read/write access to another folder; return a result note."""
        from makker.agent.added_dirs import AddDirError, add_dir, added_dirs
        from makker.paths import workspace_root

        if not path:
            dirs = added_dirs(self.backend)
            if not dirs:
                return "Usage: /add-dir <path>. Adds a folder the agent can read and edit."
            return "Added folders:\n" + "\n".join(f"  {e.path}" for e in dirs)
        try:
            entry = add_dir(self.backend, path, workspace=workspace_root())
        except AddDirError as exc:
            return f"Could not add folder: {exc}"
        return f"Added folder: {entry.path}. The agent can read and edit it from its next turn."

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
        from makker.agent.approval import build_resume_payload

        result = await start_turn()
        while result.interrupts and self.approval.approves(result.interrupts):
            payload = build_resume_payload(result.interrupts, {"type": "approve"})
            result = await self.runner.resume(payload, on_message=on_message)
        if not result.interrupts:
            self.turn_settled()
        return result

    def turn_settled(self) -> None:
        """End-of-turn duties once no approval is pending (best-effort).

        Rewrites any report's sidecar transcript so it includes the model's
        closing message (``write_report`` runs mid-turn).
        """
        self.approval.settled()
        with contextlib.suppress(Exception):
            self.session.refresh_report_transcripts()

    def maybe_title(self, on_titled: Any = None) -> asyncio.Task[None] | None:
        """After the first turn, upgrade the first-prompt title to an LLM one.

        Fire-and-forget and once per session: the first-prompt title already
        shows in listings, so this only improves it from what the exchange was
        actually about. Runs only when exactly one user message is recorded and
        is wholly best-effort. ``on_titled`` (sync or async) is called with the
        new title so a front end can refresh its display. Returns the task so
        the caller can hold a reference.
        """
        from makker.trace import schema

        if self.titled:
            return None
        events = self.session.trace.iter_events()
        user_msgs = [e for e in events if e.kind == schema.MESSAGE_USER]
        if len(user_msgs) != 1:
            return None
        self.titled = True
        first_user = str(user_msgs[0].payload.get("content", "")).strip()
        if not first_user:
            return None
        first_reply = next(
            (
                str(e.payload.get("content", "")).strip()
                for e in events
                if e.kind == schema.MESSAGE_ASSISTANT
            ),
            "",
        )
        conversation = f"User: {first_user}\n\nAssistant: {first_reply}"
        return asyncio.create_task(self._retitle(conversation, on_titled))

    async def _retitle(self, conversation: str, on_titled: Any) -> None:
        import inspect

        from makker.agent.titling import generate_session_title

        title = await generate_session_title(self._model, conversation)
        if not title:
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
            jobs = self.session.jobs
            self._runner = TurnRunner(
                self.agent,
                thread_id=self.session.session_id,
                trace=self.session.trace,
                news=jobs.news_note if jobs is not None else None,
            )
        return self._runner

    async def aclose(self) -> None:
        """Tear down the kernel and checkpointer, then close the session."""
        self._stop_rewarming()
        if self._warmup_task is not None and not self._warmup_task.done():
            self._warmup_task.cancel()
            # Await the cancellation before closing the kernel: warm-up may be mid-eval,
            # whose shielded interrupt/restart recovery would otherwise race the kernel
            # teardown below (the CLI path awaits here too).
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._warmup_task
        if self._exit_stack is not None:
            await self._exit_stack.aclose()
            self._exit_stack = None
        with contextlib.suppress(Exception):
            self.session.finalize()

    @classmethod
    async def start(
        cls,
        *,
        simulator: Plugin | None,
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
        prepare_env: bool = True,
        discover: bool = True,
        warmup: bool = True,
        virtual_display: bool = True,
        allow_missing_credential: bool = False,
        with_agent: bool = True,
        plugins: Sequence[Plugin] = (),
        sysimage: bool | None = None,
        mcp: bool = True,
        mcp_config: Sequence[Path] = (),
        python: bool | None = None,
    ) -> SessionHost:
        """Stand up a real session: prepare the env, start the kernel, build the agent.

        The one bootstrap for every front end. ``surface`` names the front end
        driving the session (``tui``/``cli``/``web``) and selects which
        plugins and surface-tuned tools apply. The Julia kernel and the
        SQLite checkpointer are entered on an ``AsyncExitStack`` held by the
        host, so they stay open until ``aclose``.

        ``discover=False`` keeps a run hermetic (the bench must not compose
        ambient entry-point plugins). ``warmup=False`` skips the background
        Julia warm-up. ``virtual_display=False`` skips the per-session Xvfb.
        ``allow_missing_credential=True`` lets an interactive front end come up
        with no agent when the model's provider key is missing, so the user can
        supply it in-app and rebuild via ``reconfigure``. ``with_agent=False``
        builds no agent at all, for a front end whose agent is someone else's and
        only calls the session's tools (the MCP server). ``sysimage`` overrides
        the workspace's own on/off setting for this session, and ``python`` does
        the same for the Python REPL (``[python] enabled``). ``mcp=False`` starts
        none of the user's MCP servers; ``mcp_config`` adds config files for this
        launch. Neither applies without an agent or with ``discover=False``.

        ``simulator=None`` is a project without one: no Julia is checked for,
        prepared or started, and the session has a Python REPL unless the
        workspace turns it off.
        """

        from contextlib import AsyncExitStack

        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        from makker import sysimage as sysimage_mod
        from makker.agent.builder import build_agent
        from makker.credentials import missing_credential, withheld_env_vars
        from makker.julia.requirements import check_julia, require_julia
        from makker.julia.threads import (
            HYPRE_THREADS_ENV_VAR,
            blas_thread_env,
            resolve_compute_threads,
            resolve_hypre_threads,
        )
        from makker.juliakernel import JuliaKernel, KernelConfig
        from makker.models import resolve_model
        from makker.paths import workspace_root
        from makker.plugins.base import collect_dependency_paths, discover_plugins
        from makker.session import Session, open_session_dir, session_dir
        from makker.simulators.env_setup import note_warm_load_failure, prepare_workspace_env
        from makker.user_config import load_user_config
        from makker.workspace import (
            load_workspace_config,
            resolve_julia_project,
            warm_failure_is_current,
        )

        # Asked afresh for each session: a long-running server can outlive a Julia update.
        # Blocking work here runs off the event loop, which serves every session.
        ws = workspace or workspace_root()
        project = None
        if simulator is not None:
            check_julia.cache_clear()
            await asyncio.to_thread(require_julia)
            project = julia_project or resolve_julia_project(ws)
        # Plugins are composed before the env is prepared, because their Julia
        # dependencies have to be in the project the kernel starts against. Every
        # plugin contributes them, not just the ones this surface ends up
        # offering tools from: the env is per workspace, not per surface, and it
        # would otherwise be re-resolved each time the workspace is opened
        # differently.
        # The simulator leads the list, so what it adds as a plugin (tools,
        # subagents, Julia dependencies) is read like any other's.
        all_plugins = [
            *([simulator] if simulator is not None else ()),
            *(discover_plugins() if discover else ()),
            *plugins,
        ]
        dependency_paths = collect_dependency_paths(all_plugins)
        workspace_config = load_workspace_config(ws)
        # The project's plugin folders. Each is a layer of the agent, and one
        # that needs Python packages gives the session its Python REPL.
        plugin_folders: list[tuple[Any, list[Any]]] = []
        plugin_problems: list[str] = []
        if discover:
            from makker.plugins import folder as plugin_folder
            from makker.simulators import registry

            found = plugin_folder.load(workspace_config.plugins, ws, skip=registry.names())
            plugin_problems = list(found.problems)
            for item in found.folders:
                needs = plugin_folder.requirements(
                    item, ws, workspace_config.executables, julia=simulator is not None
                )
                plugin_folders.append((item, needs))
                all_plugins.append(plugin_folder.plugin(item, needs))
            if python is None and any(item.python_packages for item, _ in plugin_folders):
                python = True
            for problem in plugin_problems:
                print(f"note: {problem}", file=sys.stderr)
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
        # A caller can supply a pre-provisioned env (and skip preparation); the
        # default path prepares the workspace env from the simulator template.
        # Run it off the event loop: the first session for a simulator can spend
        # minutes precompiling, and a blocking call here would freeze the whole
        # server (it serves every session from one event loop) so even the page
        # would stop loading. Threaded, the server stays responsive while the
        # creating request waits.
        # The project's other simulators share the primary's Julia environment
        # when their packages fit in it. One that does not is left out and said so.
        others = []
        if discover and simulator is not None:
            others = [
                registry.get(name)
                for name in workspace_config.plugins
                if name in registry.names() and name != simulator.name
            ]
        if prepare_env and simulator is not None:
            left_out = await asyncio.to_thread(
                prepare_workspace_env,
                simulator,
                workspace=ws,
                julia_project=project,
                sim_name=simulator.name,
                dependencies=dependency_paths,
                also=others,
            )
            for name, reason in (left_out or {}).items():
                problem = f"{registry.get(name).display_name} is left out: {reason}"
                plugin_problems.append(problem)
                print(f"note: {problem}", file=sys.stderr)
            others = [other for other in others if other.name not in (left_out or {})]
        from makker.plugins.base import simulator_layer

        all_plugins += [simulator_layer(other) for other in others]

        # After the env is prepared, never before: preparation is what re-copies the
        # in-env Makker runtime after an upgrade and installs anything a
        # plugin added, so asking earlier would compare the image against an
        # environment that is about to change.
        sysimage_path = None
        if simulator is not None:
            sysimage_decision = await asyncio.to_thread(
                sysimage_mod.decide,
                ws,
                project,
                enabled=sysimage_mod.resolve_enabled(
                    sysimage, workspace_enabled=workspace_config.sysimage
                ),
            )
            if sysimage_decision.blocks:
                raise sysimage_mod.SysimageUnavailable(
                    sysimage_decision,
                    command=sysimage_mod.SURFACE_COMMANDS.get(surface, "makker"),
                )
            for note in sysimage_decision.notes:
                print(f"note: {note}", file=sys.stderr)
            sysimage_path = sysimage_decision.path

        sid, sdir = open_session_dir(session_id, state_root=state_root)

        compute_threads = resolve_compute_threads(threads)
        env = {
            **blas_thread_env(compute_threads),
            HYPRE_THREADS_ENV_VAR: str(resolve_hypre_threads()),
        }

        stack = AsyncExitStack()
        session: Session | None = None
        try:
            # The MCP servers start now and connect while Julia starts.
            mcp_hub, mcp_statuses = None, []
            if mcp and with_agent and discover:
                mcp_hub, mcp_statuses = await _begin_mcp(stack, ws, sdir, mcp_config)
            # On a headless box GLMakie needs a virtual display just to load, on
            # every surface (the TUI renders PNGs, the web serves WGLMakie, and
            # both go through the native plotters). Best-effort: without it the
            # session still runs and plotting errors at first use. WGLMakie and
            # Bonito need nothing further here; they are ordinary deps of the
            # workspace env, resolved together with the simulator's own.
            kernel = julia = None
            if simulator is not None:
                if virtual_display:
                    await asyncio.to_thread(_add_headless_display, stack, env)

                kernel_config = KernelConfig(
                    julia_project=project,
                    sysimage=sysimage_path,
                    stderr_file=sdir / "julia-startup.log",
                    cwd=ws,
                    env=env,
                    env_remove=withheld_env_vars(),
                    threads=str(compute_threads),
                )
                kernel = await stack.enter_async_context(JuliaKernel(kernel_config))
                # The session's tools go through the wrapper, the warm-up gets the
                # kernel itself. That is what tells the two apart: an eval arriving at
                # the wrapper is real work, and drops whatever is left of the warm-up
                # before taking the kernel, so a user who acts early never waits
                # behind it.
                from makker.simulators.warmup import YieldsToWork

                julia = YieldsToWork(kernel)
            python_repl = None
            if python is None:
                # A session has a REPL: without Julia it is the Python one.
                python = workspace_config.python
                python = simulator is None if python is None else python
            if python:
                # Nothing starts here: the REPL makes its environment and its
                # process on the first call, so a session that never runs Python
                # pays nothing.
                from makker.python.session import PythonRepl

                python_repl = PythonRepl(
                    ws,
                    env=env,
                    env_remove=withheld_env_vars(),
                    stderr_file=sdir / "python-startup.log",
                )
                stack.push_async_callback(python_repl.aclose)
            jobs = None
            if os.environ.get("MAKKER_JOBS"):
                # Behind a switch until a benchmark run has shown how models take
                # to a REPL call that answers "still running".
                from makker.credentials import is_secret_env_var
                from makker.jobs.manager import Jobs

                jobs = Jobs(
                    ws,
                    session_id=sid,
                    env={k: v for k, v in os.environ.items() if not is_secret_env_var(k)},
                    eval_wait=float(os.environ.get("MAKKER_EVAL_WAIT", "120")),
                )
                # Pushed last, so closed first: its evals end before their REPLs do.
                stack.push_async_callback(jobs.aclose)
            if resume:
                session = Session.resume(
                    julia=julia,
                    simulator=simulator,
                    session_id=sid,
                    state_root=state_root,
                    ephemeral_memory=ephemeral_memory,
                    open_windows=open_windows,
                    surface=surface,
                )
            else:
                session = Session.create(
                    julia=julia,
                    simulator=simulator,
                    session_id=sid,
                    state_root=state_root,
                    ephemeral_memory=ephemeral_memory,
                    open_windows=open_windows,
                    surface=surface,
                )
            session.user_skills = user_skills
            session.label = ", ".join(item.label for item, _ in plugin_folders)
            session.python = python_repl
            session.jobs = jobs
            # An env that has it on record that the warm package does not build
            # starts the session without it. With no record the session tries, and
            # a failed build it finds is recorded for the next one.
            if project is not None:
                session.warm.available = not warm_failure_is_current(project)
                session.warm.on_unavailable = partial(note_warm_load_failure, project)
            ckpt_path = session.state_dir / "checkpoints.sqlite"
            checkpointer = await stack.enter_async_context(
                AsyncSqliteSaver.from_conn_string(str(ckpt_path))
            )
            # Resolve the env's package source dirs (one fast, no-compile call): it
            # gives the agent the simulator's source path up front, so it needn't
            # `using <Sim>; pkgdir(<Sim>)` to find it, and guards the read-only depot.
            from makker.agent.builder import resolve_package_sources

            package_sources = []
            if project is not None:
                package_sources = await asyncio.to_thread(resolve_package_sources, project)
            # One policy for the graph and the host, so the front end's changes reach
            # the graph (an unknown mode fails here, before anything starts).
            if mcp_hub is not None:
                mcp_statuses = [*mcp_statuses, *await mcp_hub.ready()]
                all_plugins = [*all_plugins, *mcp_hub.plugins()]
            mcp_window = _record_mcp(session, mcp_statuses, resolved_model)
            from makker.mcp_servers import lasting_allows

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
                    package_sources=package_sources,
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
            package_sources=package_sources,
            add_dirs=add_dirs,
        )
        host.mcp_servers = mcp_statuses
        host.plugin_folders = plugin_folders
        host.plugin_problems = plugin_problems
        host._mcp_window = mcp_window
        host._mcp_hub = mcp_hub
        if mcp and with_agent and discover:
            host._mcp_launch = tuple(mcp_config)
        if warmup and kernel is not None:
            # Load the warm packages and prepare the surface's plot backend.
            # Only native capture needs an offscreen GL context.
            #
            # Every discovered plugin's package is loaded, not just this
            # surface's, for the same reason their Julia dependencies are: the
            # kernel is per workspace, and a package left unloaded here would be
            # loaded by the first tool call that needs it, at the user's expense.
            from makker.plugins.base import collect_warm_code, collect_warm_packages
            from makker.simulators.warmup import past_loading, start_warmup

            def warm() -> asyncio.Event:
                # Set once the warm-up is past loading; before that, cancelling it
                # would interrupt a `using` and take the kernel down with it.
                abandonable = asyncio.Event()
                host._warmup_task = start_warmup(
                    kernel,
                    session.warm,
                    collect_warm_packages(all_plugins),
                    collect_warm_code(all_plugins),
                    abandonable=abandonable,
                    native_plotting=not renders_in_browser(surface),
                )
                julia.set_warmup(host._warmup_task, abandonable)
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

            warm()
            # Removed first thing in ``aclose``, before the warm-up is cancelled: a
            # restart that cancel causes must not start another warm-up.
            host._stop_rewarming = kernel.on_restart(rewarm)
        return host


class HostBusy(RuntimeError):
    """The session cannot take this change now; the message says what to wait for."""


async def _begin_mcp(
    stack: AsyncExitStack, workspace: Path, session_dir: Path, launch: Sequence[Path]
) -> tuple[Any, list[Any]]:
    """Start connecting the configured MCP servers; the hub, or none to wait for.

    A config file that cannot be read is reported as a failed entry, never as a
    session that will not start. FastMCP is imported only when a server is on,
    and off the event loop (it takes about a second).
    """
    from makker.mcp_servers import FAILED, ServerStatus, held_back, load_servers

    problems: list[str] = []
    entries = load_servers(workspace, launch=launch, problems=problems)
    unread = [ServerStatus("MCP config", "", "", FAILED, detail=p) for p in problems]
    if all(held_back(e) is not None for e in entries):
        return None, [*unread, *(status for e in entries if (status := held_back(e)) is not None)]
    import importlib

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
    from makker.trace.schema import MCP_SERVERS

    window = None
    if any(s.tokens for s in statuses):
        from makker.context_budget import context_budget

        with contextlib.suppress(Exception):  # a note is not worth a failed start
            window = context_budget(model).window if isinstance(model, str) else None
    payload = {"servers": [s.payload() for s in statuses], "window": window}
    session.trace.append(MCP_SERVERS, payload)
    return window


def _add_headless_display(stack: AsyncExitStack, env: dict[str, str]) -> None:
    """Start an Xvfb for this session (headless boxes) and set ``DISPLAY`` in ``env``.

    The shared warm packages still load GLMakie for native capture and simulator
    plugins that need it. On a machine with a real display this is a no-op;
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
