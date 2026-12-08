"""The session behind the MCP server, and how its tools are called.

One server process is one session: its REPLs, one trace, one workspace.
A client starts a server for every one of its own sessions, in whatever folder
that is, so nothing is started until Makker is first used: a session that never
uses it costs no Julia process.

A client also cuts a call off after a while (some after a minute), and tells the
server with the same cancel a user's stop would send. So no call holds the client
past ``wait`` seconds: one that needs longer answers "still running", keeps
going, and ``julia_wait`` collects it. A cancel therefore only stops the
waiting, never the work; ``julia_interrupt`` stops the work. The session's own
jobs (``start_job``) are another thing: commands that run beside the calls.

A call goes through the session's own tools (``session_tools``, the list the
bundled agent is given) and is recorded in the trace as the agent's calls are,
so a transcript or report of an MCP session reads like any other.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from makker.agent.skills import skill_sources, skills_in_use
from makker.interfaces.cli._helpers import not_a_project
from makker.interfaces.mcp import specs
from makker.interfaces.mcp.pages import Pages
from makker.interfaces.mcp.specs import FOLDER, GUIDE, INTERRUPT, WAIT
from makker.jobs.manager import LiveOutput
from makker.plugins import listing
from makker.plugins.base import collect_skill_dirs, select_for_surface

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from makker.plugins.base import Plugin
    from makker.session_host import SessionHost

SURFACE = "mcp"

# Session tools the server treats in a way of its own.
JOB_WAIT = "wait_job"
PLUGIN_TOOLS = ("add_plugin", "remove_plugin")
# These touch no REPL, so they take no turn: a job is listed and stopped while
# code runs.
JOB_TOOLS = ("start_job", "list_jobs", JOB_WAIT, "stop_job")

# How long a call may hold the client before it answers "still running": under
# the strictest tool time limit seen in a client (a minute).
DEFAULT_WAIT = 45.0

# Text longer than this reaches the client as its start and end, with all of it
# saved to a file the result names: a printed array or solver log can run to
# hundreds of thousands of characters, which would fill the other agent's context.
TEXT_LIMIT = 16_000
_TEXT_HEAD = 10_000
_TEXT_TAIL = 4_000

# How many finished calls wait for a `julia_wait` that may never come.
_RESULTS_KEPT = 20

# How long an interrupt waits for Julia to unwind. The kernel's own recovery is
# bounded (it restarts Julia when an interrupt is ignored).
_INTERRUPT_GRACE = 60.0


@dataclass(frozen=True)
class Launch:
    """What the server runs: a folder, and how its session is set up."""

    workspace: Path
    # The server was started in a plugin's own folder, as some clients start a
    # plugin's server: the folder to work in is the client's model's to name.
    unplaced: bool = False
    plugins: tuple[str, ...] = ()  # asked for at the launch, put on the folder's list
    # The plugin whose folder named this server in the client: the folder the
    # session works in gets it at the first call. ``None`` once it has.
    plugin: str | None = None
    julia_project: Path | None = None
    threads: str | None = None
    sysimage: bool | None = None
    wait: float = DEFAULT_WAIT


class StartupFailed(Exception):
    """The session could not start; the message says why, for the user."""


class UnknownTool(Exception):
    """A call named a tool this server does not have."""


@dataclass
class Outcome:
    """A finished call, or the news that it is still running."""

    content: str | list[Any]  # the tool's reply: text, or text and image blocks
    failed: bool = False
    heading: str | None = None  # said before the reply
    # Where the user can see what the call produced, and anything else to add.
    notes: list[str] = field(default_factory=list)


class Call(LiveOutput):
    """One call to a session tool, from when it is made until its result is collected."""

    def __init__(self, number: int, tool: str) -> None:
        super().__init__()
        self.name = f"call-{number}"
        self.tool = tool
        self.task: asyncio.Task[Outcome]
        self.started = time.monotonic()
        self.running = False  # False while it waits its turn
        self.beside = tool in JOB_TOOLS  # it takes no turn

    def seconds(self) -> int:
        return round(time.monotonic() - self.started)


def _import_agent_stack() -> None:
    """Import what a session is built from, off the event loop.

    It takes seconds, and the server must keep answering the client meanwhile.
    Nothing else may import any of it until this returns: two threads importing
    LangChain at once deadlock on each other's module locks. So the code that
    calls the tools imports them only once the session is up.
    """
    importlib.import_module("makker.session_host")
    importlib.import_module("makker.agent.builder")


class McpRuntime:
    """The one session a server process runs, started when Makker is first used."""

    def __init__(
        self,
        launch: Launch,
        *,
        start_host: Callable[[], Awaitable[SessionHost]] | None = None,
    ) -> None:
        """``start_host`` stands in for the real session start, so tests can wrap fakes."""
        self.launch = launch
        self._start_host = start_host
        self.host: SessionHost | None = None
        self._tools: dict[str, BaseTool] = {}  # the session's, once it is up
        self._startup: asyncio.Task[SessionHost] | None = None
        self._lock = asyncio.Lock()  # one call in the session at a time, but for JOB_TOOLS
        self._calls: dict[str, Call] = {}  # unfinished or uncollected, oldest first
        self._count = 0
        self._client: str | None = None  # what the client calls itself
        # Calls the server answered itself before there was a trace to record them in.
        self._unrecorded: list[tuple[datetime, str, dict[str, Any], Outcome]] = []
        self._plugins_wait = False  # a change of plugins that could not be applied yet
        self._pages = Pages(lambda: self.host)

    def entries(self) -> tuple[str, ...]:
        """The plugin list a session here starts with, asked afresh: the user may
        change it while connected. Those asked for at the launch are on it."""
        entries = listing.project_list(self.launch.workspace)
        return (*entries, *(name for name in self.launch.plugins if name not in entries))

    def layers(self) -> list[Plugin]:
        """What the session works with, as the layers its own agent would be
        built from. Before the session is up, they are what its list names."""
        if self.host is None:
            return listing.layers(self.launch.workspace, self.entries())
        return select_for_surface(self.host.session_plugins, SURFACE)

    def refusal(self) -> str | None:
        """Why no session starts in this folder, for the client's model; ``None``
        when one does. The home folder is not used as a project."""
        if self.launch.unplaced:
            return (
                "Makker does not know which folder you are working in: it was started "
                f"from a plugin's own folder. Call `{FOLDER}` with the full path of your "
                "folder, and the other tools work from then on."
            )
        if not_a_project(self.launch.workspace) is None:
            return None
        return (
            f"Makker works in a project folder, and {self.launch.workspace} is not used as "
            f"one, so this server's tools start no session. Call `{FOLDER}` with the full "
            "path of the folder to work in."
        )

    def _open_folder(self, path: Any) -> Outcome:
        """Work in the folder the client's model names."""
        from makker.paths import set_workspace_root

        folder = Path(str(path or "")).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            return Outcome(f"`path` is not the full path of a folder: {path!r}.", failed=True)
        folder = folder.resolve()
        if not_a_project(folder) is not None:
            return Outcome(
                f"Makker works in a project folder, and {folder} is not used as one.", failed=True
            )
        if folder == self.launch.workspace and not self.launch.unplaced:
            return Outcome(f"Makker works in {folder}.")
        if self._startup is not None:
            return Outcome(
                f"This session works in {self.launch.workspace} and stays there. A new "
                "session of your agent can work in another folder.",
                failed=True,
            )
        self.launch = replace(self.launch, workspace=folder, unplaced=False)
        set_workspace_root(folder)  # what `--workspace` would have set
        return Outcome(f"Makker works in {folder}.")

    def note_client(self, name: str | None) -> None:
        """Name the session after the client: there is no first prompt to take a title from."""
        self._client = name
        self._title()

    def _title(self) -> None:
        if self.host is not None and self._client and self.host.session.title is None:
            self.host.session.retitle(f"{self._client} session")

    def start(self) -> asyncio.Task[SessionHost]:
        """Begin starting the session, unless that has begun, without waiting for it."""
        if self._startup is None:
            # Imported here first, not in two threads at once.
            specs.tool_specs(self.launch.workspace)
            self._startup = asyncio.create_task(self._start_session())
        return self._startup

    async def _start_session(self) -> SessionHost:
        await asyncio.to_thread(_import_agent_stack)
        host = await (self._start_host or self._start_real_host)()
        host.session.base_path = self._pages.prefix
        self._bind_tools(host)
        self.host = host
        for at, name, arguments, outcome in self._unrecorded:
            self._trace_answered(name, arguments, outcome, at)
        self._unrecorded.clear()
        self._title()
        _note("the session is up")
        return host

    def _bind_tools(self, host: SessionHost) -> None:
        """Take the session's tools as they are now: a plugin can bring a REPL."""
        from makker.agent.tools import session_tools

        self._tools = {tool.name: tool for tool in session_tools(host.session, surface=SURFACE)}

    async def _apply_plugins(self, host: SessionHost) -> str | None:
        """Give the session its plugins as they are now. There is no turn to
        end here, so a call does it. Where that fails the call is not lost: its
        answer says what waits, and the next call tries again."""
        try:
            await host.apply_plugins()
        except Exception as exc:
            self._plugins_wait = True
            return (
                "The session's plugins changed, which its tools do not have yet: "
                f"{exc}. The next call tries again."
            )
        self._plugins_wait = False
        self._bind_tools(host)
        return None

    async def _start_real_host(self) -> SessionHost:
        from makker.session_host import SessionHost

        launch = self.launch
        if launch.plugins:
            await asyncio.to_thread(listing.put_on, launch.workspace, list(launch.plugins))
        _note(f"starting a session in {launch.workspace}")
        return await SessionHost.start(
            surface=SURFACE,
            workspace=launch.workspace,
            julia_project=launch.julia_project,
            threads=launch.threads,
            open_windows=False,
            with_agent=False,
            sysimage=launch.sysimage,
        )

    async def _session(self) -> SessionHost:
        """The running session, once it is up; ``StartupFailed`` if it cannot start.

        A failed start is reported to the call that finds it and then forgotten, so
        the next call tries again: the user may have fixed what was wrong.
        """
        startup = self.start()
        try:
            # Shielded: one caller giving up must not cancel the start others share.
            return await asyncio.shield(startup)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._startup is startup:
                self._startup = None
            if isinstance(exc, StartupFailed):
                raise
            raise StartupFailed(f"Makker could not start its session: {exc}") from exc

    async def call(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        on_output: Callable[[str], None] | None = None,
    ) -> Outcome:
        """Make one call, waiting at most ``wait`` seconds; ``on_output`` gets live output."""
        if name == FOLDER:
            return self._record(name, arguments, self._open_folder(arguments.get("path")))
        if (refusal := self.refusal()) is not None:
            return Outcome(refusal, failed=True)
        self._use_named_plugin()
        if name == GUIDE:
            return self._record(name, arguments, self._guide(arguments.get("name")))
        if name == INTERRUPT:
            return self._record(name, arguments, await self._interrupt())
        if name == WAIT:
            # The oldest call whose result has not been collected.
            call = next(iter(self._calls.values()), None)
            if call is None:
                return Outcome("No call is running, and every result has been collected.")
        elif name in specs.session_tool_names(self.launch.workspace):
            if name == JOB_WAIT:
                arguments = self._within_the_wait(arguments)
            # A result nobody collected goes once enough newer ones have come.
            finished = [call.name for call in self._calls.values() if call.task.done()]
            for stale in finished[:-_RESULTS_KEPT]:
                del self._calls[stale]
            self._count += 1
            call = Call(self._count, name)
            call.task = asyncio.create_task(self._run(call, arguments))
            self._calls[call.name] = call
        else:
            raise UnknownTool(name)
        outcome = await self._attend(call, on_output)
        if name == WAIT and call.name not in self._calls:
            # Say whose result this is: it need not be the call made last.
            outcome.heading = f"Result of {call.name} ({call.tool}):"
        return outcome

    def _use_named_plugin(self) -> None:
        """Put the plugin that named this server on the folder's list, as
        ``--plugin`` does: its user installed it in their agent to work with it.
        At the first call, not when the client connects, so a folder where
        Makker is never used is left as it is."""
        from makker.plugins.folder import PluginError

        name, workspace = self.launch.plugin, self.launch.workspace
        if name is None or self._startup is not None:
            return
        self.launch = replace(self.launch, plugin=None)
        try:
            entries = listing.project_list(workspace)
            if listing.put_on(workspace, [name]) != entries:
                _note(f"added the plugin {name} to {workspace}")
        except (PluginError, OSError, ValueError) as exc:
            _note(f"could not add the plugin {name}: {exc}")

    def _within_the_wait(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """``wait_job``'s arguments with its own wait cut to end before the
        client's, so the reply is how far the job is, not "still running"."""
        try:
            asked = float(arguments.get("seconds", self.launch.wait))
        except (TypeError, ValueError):
            return arguments  # the tool says what is wrong with it
        return {**arguments, "seconds": min(asked, 0.8 * self.launch.wait)}

    def _trace_call(
        self, call_id: str, name: str, arguments: dict[str, Any], at: datetime | None = None
    ) -> None:
        # Imported only once the session is up: see ``_import_agent_stack``.
        from makker.trace.schema import TOOL_CALL, tool_call_payload

        assert self.host is not None
        payload = tool_call_payload(id=call_id, name=name, args=arguments)
        self.host.session.trace.append(TOOL_CALL, payload, at=at)

    def _trace_result(
        self, call_id: str, name: str, content: Any, failed: bool, at: datetime | None = None
    ) -> None:
        from makker.trace.messages import content_to_str
        from makker.trace.schema import TOOL_RESULT, tool_result_payload

        assert self.host is not None
        status = "error" if failed else "success"
        payload = tool_result_payload(
            tool_call_id=call_id, name=name, content=content_to_str(content), status=status
        )
        self.host.session.trace.append(TOOL_RESULT, payload, at=at)

    def _trace_answered(
        self, name: str, arguments: dict[str, Any], outcome: Outcome, at: datetime | None = None
    ) -> None:
        """Trace a call the server answered itself, with its result."""
        call_id = _call_id()
        self._trace_call(call_id, name, arguments, at)
        self._trace_result(call_id, name, outcome.content, outcome.failed, at)

    def _record(self, name: str, arguments: dict[str, Any], outcome: Outcome) -> Outcome:
        """Trace a call the server answered itself; one made before the session is
        up (such as the guide read that starts it) is traced once it is."""
        if self.host is None:
            self._unrecorded.append((datetime.now(UTC), name, arguments, outcome))
        else:
            self._trace_answered(name, arguments, outcome)
        return outcome

    async def _attend(self, call: Call, on_output: Callable[[str], None] | None) -> Outcome:
        """Wait on ``call`` for at most ``wait`` seconds; its result, or how far it is.

        ``asyncio.wait`` leaves the call running when the wait ends, or when the
        caller is cancelled: the call is then collected by a later ``julia_wait``.
        """
        if on_output is not None:
            call.listeners.append(on_output)
        try:
            done, _ = await asyncio.wait({call.task}, timeout=self.launch.wait)
        finally:
            if on_output is not None:
                call.listeners.remove(on_output)
        if not done:
            return Outcome(self._still_running(call))
        if self._calls.pop(call.name, None) is None:
            # Two calls waited on it, and the result goes to one.
            return Outcome(f"{call.name} ({call.tool}) finished; another call got its result.")
        try:
            outcome = call.task.result()
        except asyncio.CancelledError:
            outcome = Outcome(f"{call.name} ({call.tool}) was interrupted.", failed=True)
        except Exception as exc:
            outcome = Outcome(f"ERROR: {type(exc).__name__}: {exc}", failed=True)
        if waiting := ", ".join(f"{other.name} ({other.tool})" for other in self._calls.values()):
            outcome.notes.append(f"Not yet collected: {waiting}. `{WAIT}` returns the next.")
        return outcome

    def _still_running(self, call: Call) -> str:
        if self.host is None:
            state = (
                "Makker is still starting its session. In a folder used for the first "
                "time that can include installing its Julia environment, which takes "
                "several minutes."
            )
        elif not call.running:
            ahead = next((j for j in self._calls.values() if j.running and not j.beside), None)
            state = "Waiting for an earlier call to finish" + (
                f" ({ahead.name}: {ahead.tool}, {ahead.seconds()} s so far)." if ahead else "."
            )
        else:
            state = ""
        text = f"Still running after {call.seconds()} s ({call.name}: {call.tool}). {state}".strip()
        if output := call.output():
            text += f"\n\nOutput so far:\n{output}"
        return (
            f"{text}\n\nCall `{WAIT}` to keep waiting for the result, "
            f"or `{INTERRUPT}` to stop the running code."
        )

    async def _run(self, call: Call, arguments: dict[str, Any]) -> Outcome:
        """Run ``call`` when its turn comes (a job tool's at once), recorded in the trace."""
        async with contextlib.nullcontext() if call.beside else self._lock:
            try:
                host = await self._session()
            except StartupFailed as exc:
                return Outcome(f"ERROR: {exc}", failed=True)
            # Only now: see ``_import_agent_stack``.
            from makker.agent.tools import tool_output_writer
            from makker.trace.messages import content_to_str
            from makker.trace.schema import ARTIFACT

            waits = None
            if self._plugins_wait and not call.beside:
                waits = await self._apply_plugins(host)
            tool = self._tools.get(call.tool)
            if tool is None:
                return self._record(call.tool, arguments, Outcome(_lacking(call.tool), True))
            call.running = True
            trace, call_id = host.session.trace, _call_id()
            mark = trace.max_id()
            self._trace_call(call_id, call.tool, arguments)
            token = tool_output_writer.set(call.write)
            try:
                content, failed = await _invoke(tool, call_id, arguments)
            except asyncio.CancelledError:
                self._trace_result(call_id, call.tool, "Interrupted.", True)
                raise
            finally:
                tool_output_writer.reset(token)
            self._trace_result(call_id, call.tool, content, failed)  # the status, as the agent's
            if call.tool in PLUGIN_TOOLS:
                waits = await self._apply_plugins(host)
            # Calls take turns, so whatever was saved meanwhile is this call's; one
            # that took no turn saves nothing.
            saved_since = () if call.beside else trace.events_after(mark, kinds=(ARTIFACT,))
            artifacts = [event.payload for event in saved_since]
            saved = host.session.output_dir / "tool-results" / f"{call_id}.txt"
            notes = await self._links(host, artifacts)
            # A job that ended is said once, with whichever call comes next.
            jobs = getattr(host.session, "jobs", None)
            if jobs is not None and (news := jobs.news_note()):
                notes.append(news)
            if waits:
                notes.append(waits)
            return Outcome(
                content=shorten(content, saved),
                # The tools also report a failure as text that starts with "ERROR".
                failed=failed or content_to_str(content).startswith("ERROR"),
                notes=notes,
            )

    async def _links(self, host: SessionHost, artifacts: list[dict[str, Any]]) -> list[str]:
        """Where the user can see what a call produced: live figures and saved files."""
        from makker.agent.plot_julia import _plot_id_of

        session, links = host.session, []
        for payload in artifacts:
            if payload.get("live_url"):
                width, height = payload.get("authored_px") or payload.get("size_px") or (900, 600)
                try:
                    base = await self._pages.base_url()
                except Exception as exc:  # the plot still stands without its live view
                    links.append(f"The live figure could not be served ({exc}).")
                else:
                    # `follow`: nothing else refreshes this page, so it keeps up
                    # with the plot itself when the plot is drawn again.
                    links.append(
                        f"Live figure: {base}/popout/{session.session_id}"
                        f"?route={quote(_plot_id_of(payload))}&w={int(width)}&h={int(height)}"
                        "&follow=1"
                    )
            for key in ("poster", "path"):
                if payload.get(key):
                    links.append(f"Saved: {session.output_dir / payload[key]}")
                    break
        return links

    async def _interrupt(self) -> Outcome:
        """Stop the call that is running now.

        Cancelling its task is enough: a kernel answers a cancelled eval by
        interrupting its code and waiting for it to unwind, and starts again
        only if the interrupt is ignored.
        """
        call = next(
            (j for j in self._calls.values() if j.running and not j.beside and not j.task.done()),
            None,
        )
        if call is None:
            if self._startup is not None and not self._startup.done():
                return Outcome(
                    "Makker is still starting its session (in a folder used for the first "
                    "time that can include installing its Julia environment), which cannot "
                    "be interrupted. "
                    f"`{WAIT}` says when it is up."
                )
            return Outcome("No code is running.")
        output = call.output()
        call.task.cancel()
        done, _ = await asyncio.wait({call.task}, timeout=_INTERRUPT_GRACE)
        if not done:
            # Still the call that holds the session, so it stays where it can be collected.
            return Outcome(
                f"{call.name} ({call.tool}) has not stopped after {_INTERRUPT_GRACE:.0f} s. Its "
                f"REPL is being restarted to stop it; `{WAIT}` says when that is done.",
                failed=True,
            )
        self._calls.pop(call.name, None)
        session = self.host.session if self.host is not None else None
        python = "python" in call.tool and getattr(session, "python", None) is not None
        repl = session.python.kernel if python else getattr(session, "julia", None)
        kept = getattr(repl, "cancel_preserved_state", True)
        text = f"Interrupted {call.name} ({call.tool}) after {call.seconds()} s. " + (
            "Variables and loaded packages are intact."
            if kept
            else "Its REPL had to be restarted to stop it, so that is new: "
            "load the packages and rebuild the state again."
        )
        return Outcome(text + (f"\n\nOutput before the interrupt:\n{output}" if output else ""))

    def _guide(self, name: Any) -> Outcome:
        """The guides for what the session works with: their list, or one of them in full."""
        # An agent reads a guide before it writes code, so the session starts now
        # and is up, or nearly, when the code arrives.
        self.start()
        skills = skills_in_use(
            skill_sources(
                plugins=collect_skill_dirs(self.layers()),
                workspace=self.launch.workspace,
            )
        )
        skill = next((skill for skill in skills if skill.name == name), None)
        if skill is None:
            offered = [skill for skill in skills if skill.model_invocable]
            listed = "\n".join(f"- {skill.name}: {skill.description}" for skill in offered)
            unknown = f"There is no guide named {name!r}. " if name else ""
            return Outcome(f"{unknown}Guides:\n{listed}")
        text = skill.path.read_text(encoding="utf-8")
        return Outcome(f"{text}\n\n(Files this guide refers to are under {skill.path.parent})")

    async def aclose(self) -> None:
        startup, self._startup = self._startup, None
        calls, self._calls = list(self._calls.values()), {}
        pending = [call.task for call in calls if not call.task.done()]
        if startup is not None and not startup.done():
            pending.append(startup)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending)
        for task in (*[call.task for call in calls], startup):
            if task is not None and not task.cancelled():
                task.exception()  # retrieved; whoever waited was told
        host, self.host = self.host, None
        if host is not None:
            await host.aclose()
        await self._pages.aclose()


def _lacking(tool: str) -> str:
    """Why the session has no ``tool``, which the client's list shows all the same."""
    if "python" in tool:
        why = "the Python REPL is turned off in this folder's config (`[python] enabled`)"
    elif "job" in tool:
        why = "jobs are turned off (`MAKKER_JOBS=0`)"
    else:
        why = "there is no Julia on this machine; `makker setup` fetches one"
    return f"ERROR: this session has no `{tool}`: {why}."


def _call_id() -> str:
    return f"mcp-{uuid.uuid4().hex[:12]}"


async def _invoke(tool: BaseTool, call_id: str, arguments: dict[str, Any]) -> tuple[Any, bool]:
    """Call a tool as the agent would (as a tool call, so the id it files a figure
    under is the call's): its reply, and whether it failed."""
    call = {"type": "tool_call", "id": call_id, "name": tool.name, "args": arguments}
    try:
        message = await tool.ainvoke(call)
    except Exception as exc:  # bad arguments, or a tool that raised
        return f"ERROR: `{tool.name}` failed: {type(exc).__name__}: {exc}", True
    return message.content, getattr(message, "status", None) == "error"


def shorten(content: Any, path: Path) -> Any:
    """Cut a long text reply to its start and end, saving all of it to ``path``."""
    if isinstance(content, list):
        return [
            {**block, "text": shorten(block["text"], path)}
            if isinstance(block, dict) and isinstance(block.get("text"), str)
            else block
            for block in content
        ]
    if not isinstance(content, str) or len(content) <= TEXT_LIMIT:
        return content
    saved = f"all {len(content):,} characters are in {path}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        saved = f"the rest could not be saved ({exc})"
    cut = len(content) - _TEXT_HEAD - _TEXT_TAIL
    return (
        f"{content[:_TEXT_HEAD]}\n\n[... {cut:,} characters left out; {saved} ...]\n\n"
        f"{content[-_TEXT_TAIL:]}"
    )


def _note(message: str) -> None:
    """A line for the client's server log (stderr; stdout is the protocol)."""
    print(f"makker mcp serve: {message}", file=sys.stderr, flush=True)
