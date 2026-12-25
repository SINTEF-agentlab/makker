"""Interactive TUI for Makker built on Textual.

The interface keeps the runtime seam in ``TurnRunner`` and focuses on local
presentation: a scrollable conversation log where the agent's work folds into
one line per stretch of steps (``tui.steps``), inline approval cards, and an
input bar with the status line and plan above it.

Slash commands typed into the input box:

- ``/transcript``: render the current session's trace to HTML on disk.
- ``/transcript md``: render the transcript as markdown instead.
- ``/add-dir <path>``: add an extra folder so the agent can read/edit it.
- ``/model [provider:model]``: open the model selector, or switch directly.
- ``/effort [level]``: show the model's effort levels, or set one for the model.
- ``/context``: show how much of the model's context window is used.
- ``/compact``: summarize older turns to free context space.
- ``/memory [note | edit [note]]``: view workspace memory, or open it in $EDITOR.
- ``/clear``: clear the visible log and restore the welcome card.
- ``/approval-mode [ask|workspace|auto]``: cycle or set permission mode (Shift+Tab cycles).
- ``/quit``: quit the app (same as Ctrl+C twice).
- ``/help``: list available commands.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Markdown, Static
from textual.worker import Worker, WorkerState

from makker.agent.added_dirs import AddDirError, add_dir, added_dirs
from makker.agent.approval import (
    ApprovalMode,
    ApprovalPolicy,
    always_allow_label,
    build_resume_payload,
    pending_allowed_decisions,
)
from makker.agent.skills import Skill, skill_index, skill_sources, skill_states
from makker.agent.turns import (
    TurnCompaction,
    TurnInterrupt,
    TurnNote,
    TurnReasoningDelta,
    TurnRunResult,
    TurnSubagentEvent,
    TurnTextDelta,
    TurnTextEnd,
    TurnToolEvent,
    TurnUsage,
    TurnUserMessage,
)
from makker.approval_preview import render_interrupt_cards
from makker.context_panel import (
    context_meter,
    context_report,
    render_context_markdown,
    status_label,
    usage_alert,
)
from makker.interfaces.tui.approval_menu import ApprovalMenu, build_approval_options
from makker.interfaces.tui.commands import (
    ALL_COMMANDS,
    InputHistory,
    SlashCommandSpec,
    find_command,
    looks_like_command,
    matching_specs,
    needs_rest,
)
from makker.interfaces.tui.model_menu import (
    ApiKeyModal,
    ModelChoice,
    ModelMenu,
    OllamaPullModal,
)
from makker.interfaces.tui.prompt import PromptTextArea
from makker.interfaces.tui.steps import (
    Activity,
    ArtifactLine,
    ConversationLog,
    LiveStatus,
    PlanView,
    QueueView,
    StepGroup,
    current_activity,
)
from makker.interfaces.tui.widgets import (
    ApprovalBlock,
    MessageBlock,
    PromptGuide,
    ReasoningBlock,
    StatusBar,
    ToolBlock,
    WelcomeBlock,
    display_session_id,
    parse_todos,
)
from makker.open_file import open_path, reveal_path
from makker.paths import workspace_root
from makker.plugins.base import collect_skill_dirs
from makker.preview import shorten_single_line, step_what
from makker.recent_models import record_recent_model
from makker.session import Session
from makker.session_host import HostBusy, SessionHost
from makker.tool_labels import tool_label
from makker.trace import TraceLog, schema
from makker.trace.subagents import subagent_tools_under_way, tasks_under_way
from makker.transcript import render_html, render_markdown

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from textual.timer import Timer

    from makker.message_queue import Command

_RESIZE_DEBOUNCE_SECONDS = 0.05
# Enter sends a message, and again has the agent read it now. A key held a little
# long, or pressed twice, is not meant as that.
_SECOND_ENTER_S = 0.7
# Most prior messages replayed into the log when resuming a session.
_REPLAY_MAX_MESSAGES = 40
# File types a clicked link opens in their viewer. Anything else is revealed in
# its folder: on macOS some types run when opened (a `.py`, a `.jar`).
_VIEWABLE_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
    | {".pdf", ".html", ".htm", ".csv", ".txt", ".md"}
)


def _resolve_editor() -> list[str] | None:
    """The editor command for ``/memory edit``: ``$VISUAL``/``$EDITOR``, else
    a platform default, so the command works out of the box."""
    import os
    import shlex
    import shutil

    for var in ("VISUAL", "EDITOR"):
        if value := os.environ.get(var):
            if shutil.which(value):  # one program, whose path may have spaces
                return [value]
            # Not as a POSIX shell where a backslash separates folders.
            return [part.strip("\"'") for part in shlex.split(value, posix=os.sep == "/")]
    found = next((name for name in ("nano", "vim", "vi", "notepad") if shutil.which(name)), None)
    return [found] if found else None


@dataclass
class _AssistantStream:
    """In-flight prose + reasoning blocks for one streamed assistant turn.

    Owns the two MessageBlocks the streaming path mounts so the call sites
    don't have to track them by hand. Call ``flush`` between
    streaming-eligible regions (e.g. before a tool call is mounted, after a
    ``message-finish`` event) to close the markdown stream and let a fresh
    block be mounted on the next chunk.

    Only genuine assistant text reaches here: the turn runner streams
    text/reasoning from the model node alone, so tool results and
    middleware-injected messages never arrive as prose (no content filtering
    is needed; see ``makker.agent.turns``).
    """

    prose: MessageBlock | None = None
    reasoning: ReasoningBlock | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def append_prose(self, log: VerticalScroll, text: str) -> None:
        if not text:
            return
        async with self._lock:
            block = self.prose
            if block is None:
                # The answer has started, so the thought before it is complete:
                # its line shows now, above the answer, not later above text
                # already on screen.
                if self.reasoning is not None and self.reasoning.under_way:
                    await self.reasoning.finish()
                block = MessageBlock("Assistant", "assistant", "", markdown=True)
                self.prose = block
                await log.mount(block)
            elif not block.is_mounted:
                await block._mounted_event.wait()
            await block.append_content(text)

    async def append_reasoning(
        self,
        text: str,
        group_for: Callable[[Any], Awaitable[StepGroup]],
        *,
        verbose: bool = False,
    ) -> None:
        """Add to the thought under way, a step in the current group of steps."""
        if not text:
            return
        async with self._lock:
            block = self.reasoning
            if block is None:
                block = ReasoningBlock(verbose=verbose)
                self.reasoning = block
                # A model can begin its answer and think after that. The answer
                # stays one block, so the thought goes above it.
                before = self.prose if self.prose is not None and self.prose.is_mounted else None
                group = await group_for(before)
                await group.add(block)
            await block.append_content(text)

    async def flush(self, *, reasoning_expanded: bool = False) -> None:
        async with self._lock:
            if self.prose is not None:
                await self.prose.stop_stream()
            if self.reasoning is not None:
                await self.reasoning.finish(expanded=reasoning_expanded)
            self.prose = None
            self.reasoning = None


class TUIApp(App[None]):
    CSS = """
    Screen {
        layout: vertical;
        background: $background;
    }
    #log {
        height: 1fr;
        padding: 0 1 0 1;
        background: $background;
        scrollbar-gutter: stable;
    }
    #input-panel {
        dock: bottom;
        height: auto;
        padding: 0 1 1 1;
        background: $background;
        border-top: solid $surface-lighten-1;
    }
    /* The prompt takes more of a high screen: see on_resize. */
    #input-row {
        height: auto;
        max-height: 10;
        border: solid $surface-lighten-1;
        padding: 0 1;
        background: $surface;
    }
    #prompt-glyph {
        width: 2;
        content-align: left top;
        color: $text-muted;
        padding-top: 0;
    }
    #prompt {
        width: 1fr;
        height: auto;
        min-height: 1;
        max-height: 8;
    }
    #prompt-help {
        height: auto;
        color: $text-muted;
        padding: 0 1;
    }
    """

    # Textual's own, Ctrl+P, is the prompt's key for the previous input.
    COMMAND_PALETTE_BINDING = "ctrl+backslash"
    BINDINGS: ClassVar[list[Binding]] = [
        Binding("ctrl+c", "interrupt", "Interrupt / Copy / Quit", priority=True),
        Binding("ctrl+g", "cancel_turn", "Cancel", priority=True),
        Binding("ctrl+l", "clear_visible_log", "Clear Log", priority=True),
        Binding("ctrl+o", "toggle_tool_output", "Toggle Tool Output", priority=True),
        Binding("tab", "complete_prompt", "Complete Prompt", show=False, priority=True),
        Binding(
            "shift+tab",
            "cycle_approval_mode",
            "Cycle Permission Mode",
            show=False,
            priority=True,
        ),
    ]

    def __init__(
        self,
        *,
        agent: Any,
        session: Session,
        backend: Any | None = None,
        model_label: str | None = None,
        approval_mode: ApprovalMode | str | None = None,
        warmup_task: Any | None = None,
        agent_factory: Callable[[str, Any], tuple[Any, Any]] | None = None,
        host: SessionHost | None = None,
    ) -> None:
        super().__init__()
        self._agent = agent
        self._session = session
        self._backend = backend
        self._model_label = model_label
        self._agent_factory = agent_factory
        self._warmup_task = warmup_task
        self._warming = warmup_task is not None and not warmup_task.done()
        self._skills_cache: tuple[float, list[Skill]] | None = None
        # All turn driving goes through the host (the shared policy loop and
        # settle hooks), and the host holds the approval policy. A caller that
        # only has the raw pieces (tests) gets a host wrapped around them.
        self._host = host or SessionHost(
            session=session,
            agent=agent,
            backend=backend,
            model=model_label,
            approval_mode=approval_mode,
            surface="tui",
        )
        if host is not None and approval_mode is not None:
            host.set_approval_mode(str(approval_mode))
        # Held so the fire-and-forget titling task isn't garbage-collected mid-run.
        self._title_task: Any | None = None
        self._turn_worker: Any = None
        # When a message was last put in the queue: see ``_SECOND_ENTER_S``.
        self._queued_at = 0.0
        self._cancel_requested = False
        self._cancel_rendered = False
        self._julia_running_on_cancel = False
        self._pending_interrupts: list[TurnInterrupt] = []
        self._tool_blocks: list[ToolBlock] = []
        self._tools_expanded = False
        # When the running turn started, for the clock on the status line.
        self._turn_started: float | None = None
        # The newest trace event whose artifact is on screen: what a tool makes
        # (a figure, a report) after it gets a line of its own.
        self._artifact_mark = session.trace.max_id()
        self._artifact_lock = asyncio.Lock()
        self._active_approval_blocks: list[ApprovalBlock] = []
        # The transient "approval is pending" log line, cleared on decision so
        # it never lingers as a stale instruction after the turn moves on.
        self._pending_approval_note: MessageBlock | None = None
        self._history = InputHistory()
        self._setting_prompt_value = False
        self._busy = False
        self._status_text = "ready"
        self._stream = _AssistantStream()
        self._resize_timer: Timer | None = None
        self._quit_armed = False
        self._quit_timer: Timer | None = None
        # Resolved in ``on_mount``; both widgets are always present.
        self._log: VerticalScroll = None  # type: ignore[assignment]
        self._prompt: PromptTextArea = None  # type: ignore[assignment]
        self._approval_menu: ApprovalMenu = None  # type: ignore[assignment]

    @property
    def _session_label(self) -> str:
        """What to call this session: the application a plugin declares, else its plugins."""
        branding = self._host.branding
        return (branding.display_name if branding else "") or self._session.display_name

    def compose(self) -> ComposeResult:
        yield StatusBar(
            label=self._session_label,
            session_id=self._session.session_id,
            model_label=self._model_label,
            id="status",
        )
        with ConversationLog(id="log"):
            yield WelcomeBlock(label=self._session_label)
        with Vertical(id="input-panel"):
            yield PlanView(id="plan")
            yield LiveStatus(self._live_activity, id="live-status")
            yield QueueView(id="queue")
            yield ApprovalMenu(id="approval-menu")
            with Horizontal(id="input-row"):
                yield Static(">", id="prompt-glyph", markup=False)
                yield PromptTextArea(
                    placeholder="Ask a question or describe a task",
                    id="prompt",
                )
            yield PromptGuide(id="prompt-guide")

    def on_mount(self) -> None:
        self.title = "Makker"
        self._refresh_subtitle()
        self._log = self.query_one("#log", VerticalScroll)
        # Streamed content grows the log continuously; an anchored container
        # follows it only while the user is at the bottom. Scrolling up releases
        # the anchor (reading is never interrupted) and returning to the bottom
        # re-engages it.
        self._log.anchor()
        self._prompt = self.query_one("#prompt", PromptTextArea)
        self._approval_menu = self.query_one("#approval-menu", ApprovalMenu)
        self._prompt.set_empty_key_handler(self._handle_empty_prompt_key)
        self._session.queue.on_change = self._show_queue
        self._set_status("ready")
        self._prompt.focus()
        self._refresh_prompt_guide()
        if self._model_label:
            record_recent_model(self._model_label)
        if self._session.resumed:
            self.run_worker(self._replay_history(), name="replay")
            self.run_worker(self._resync_pending(), name="pending-resync")
        if self._warming:
            self.query_one("#status", StatusBar).set_warming(True)
            self.run_worker(self._watch_warmup(), name="warmup-watch")
        if self._host.mcp_notes:
            self.run_worker(self._note_mcp_failures(), name="mcp-notes")
        self._refresh_context_status()

    def run_worker(self, work: Any, *args: Any, **kwargs: Any) -> Worker[Any]:
        """A worker whose error is shown in the log. Textual's own would end the app,
        and with it both REPLs."""
        kwargs.setdefault("exit_on_error", False)
        return super().run_worker(work, *args, **kwargs)

    async def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.state is WorkerState.ERROR and event.worker.error is not None:
            await self._render_error(event.worker.error)

    async def _render_error(self, exc: BaseException) -> None:
        await self._log.mount(MessageBlock("Error", "error", str(exc) or type(exc).__name__))
        self._jump_to_latest()

    async def _note_mcp_failures(self) -> None:
        """A line for each MCP server that did not start; the session goes on without it."""
        for note in self._host.mcp_notes:
            await self._note(note)

    async def _resync_pending(self) -> None:
        """Re-surface an approval the session was paused on when it was left.

        A turn that pauses on an approval persists the interrupt in the graph
        state. Without this, resuming that session would orphan the paused
        turn: nothing would show, and a new prompt would be refused.
        """
        try:
            pending = await self._host.pending_interrupts()
        except Exception:
            return
        if not pending or self._busy or self._pending_interrupts:
            return
        # The subagents the turn goes on with have their steps, as when it was left.
        for task, args in tasks_under_way(self._session.trace).items():
            call = {"name": schema.TASK_TOOL, "args": args, "id": task}
            await self._mount_tool_call(call, started=True)
        self._pending_interrupts = list(pending)
        await self._render_interrupts(self._pending_interrupts)
        self._set_status("approval required")
        self._refresh_prompt_guide()

    async def _watch_warmup(self) -> None:
        """Clear the 'warming up' indicator once the background warm-up ends.

        ``asyncio.shield`` keeps the warm-up running if this watcher is torn
        down; ``run.py`` owns the task's lifecycle and cancels it on exit.
        """
        task = self._warmup_task
        if task is None:
            return
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.shield(task)
        self._warming = False
        if self.is_mounted:
            self.query_one("#status", StatusBar).set_warming(False)

    def _refresh_context_status(self) -> None:
        """Show the context meter as the trace has it now."""
        if not self.is_mounted:
            return
        meter = context_meter(self._session.trace)
        self.query_one("#status", StatusBar).set_context(
            status_label(meter), alert=usage_alert(meter)
        )

    def _memory_dir(self) -> Path:
        from makker.agent.memory import ensure_memory_dir
        from makker.paths import workspace_memory_dir

        return ensure_memory_dir(self._session.memory_dir(workspace_memory=workspace_memory_dir()))

    async def _command_memory(self, arg: str) -> None:
        """View workspace memory, one note, or open it in $EDITOR."""
        from makker.agent.memory import (
            memory_note_path,
            render_memory_overview,
        )

        memory_dir = self._memory_dir()
        head, _, rest = arg.partition(" ")
        head = head.strip()

        if head == "edit":
            await self._memory_edit(memory_dir, rest.strip())
            return
        if not head:
            body = render_memory_overview(memory_dir)
            await self._log.mount(MessageBlock("Memory", "system", body, markdown=True))
            self._jump_to_latest()
            return

        target = memory_note_path(memory_dir, head)
        if not target.exists():
            await self._note(f"no memory note named `{target.name}`. /memory lists them.")
            return
        body = target.read_text(encoding="utf-8")
        await self._log.mount(MessageBlock(target.name, "system", body, markdown=True))
        self._jump_to_latest()

    async def _memory_edit(self, memory_dir: Path, name: str) -> None:
        """Suspend the TUI and open a memory file in the user's editor."""
        import subprocess

        from makker.agent.memory import MEMORY_INDEX_FILENAME, memory_note_path

        target = memory_note_path(memory_dir, name) if name else memory_dir / MEMORY_INDEX_FILENAME
        if not target.exists():
            await self._note(f"no memory note named `{target.name}`. /memory lists them.")
            return
        editor = _resolve_editor()
        if not editor:
            await self._note(f"no editor found. Set $EDITOR, or open the file directly: {target}")
            return
        try:
            with self.suspend():
                subprocess.run([*editor, str(target)], check=False)
        except OSError as exc:
            await self._note(f"could not start `{editor[0]}` ({exc}). The file is {target}")
            return
        await self._note(f"edited `{target.name}`; the agent sees it from its next turn.")

    async def _command_compact(self, _arg: str) -> None:
        """Summarize older turns of the live thread on request."""
        if not self._model_label or self._agent is None:
            await self._note("compacting needs an active model.")
            return
        self._busy = True
        self._cancel_requested = False
        self._cancel_rendered = False
        self._turn_worker = self.run_worker(
            self._run_compaction(), exclusive=True, group="turn", name="turn"
        )

    async def _run_compaction(self) -> None:
        self._set_status("compacting…")
        try:
            note, result = await self._host.compact()
        except asyncio.CancelledError:
            await self._note("Compaction cancelled.")
            raise
        except Exception as exc:
            await self._note(f"compaction failed: {exc}")
        else:
            if result is not None:
                self._refresh_context_status()
            await self._note(note)
        finally:
            await self._finish_turn()

    async def _command_context(self, _arg: str) -> None:
        body = render_context_markdown(context_report(self._session.trace))
        await self._log.mount(MessageBlock("Context", "system", body, markdown=True))
        self._jump_to_latest()

    async def _replay_history(self) -> None:
        """Mount the resumed conversation's prior exchanges from the trace.

        Only the user/assistant prose is replayed; tool calls and reasoning
        stay in the trace (``/transcript`` renders everything). Long sessions
        replay just the newest messages so startup stays instant.
        """
        events = [
            event
            for event in self._session.trace.iter_events()
            if event.kind in (schema.MESSAGE_USER, schema.MESSAGE_ASSISTANT)
            and not event.payload.get("note")  # said to the agent for the user
        ]
        shown = events[-_REPLAY_MAX_MESSAGES:]

        note = [f"Resumed session: {self._session.title or self._session.session_id}."]
        if len(shown) < len(events):
            note.append(
                f"Showing the last {len(shown)} of {len(events)} messages; "
                "/transcript has the full record."
            )
        repls = [
            name
            for name, repl in (("Julia", self._session.julia), ("Python", self._session.python))
            if repl is not None
        ]
        if repls:
            which = f"{' and '.join(repls)} REPL{'s' if len(repls) > 1 else ''}"
            note.append(
                f"The {which} restarted with this session: variables and loaded "
                "packages from earlier turns are gone (files on disk remain)."
            )
        blocks: list[MessageBlock] = [MessageBlock("System", "system", "\n".join(note))]
        for event in shown:
            content = str(event.payload.get("content") or "")
            if not content.strip():
                continue
            if event.kind == schema.MESSAGE_USER:
                blocks.append(MessageBlock("You", "user", content, markdown="\n" in content))
            else:
                blocks.append(MessageBlock("Assistant", "assistant", content, markdown=True))
        await self._log.mount_all(blocks)
        self._jump_to_latest()

    async def _handle_empty_prompt_key(self, key: str) -> bool:
        """A key pressed in an empty prompt: it moves in the approval menu, or while
        something waits, up takes back the newest and enter has the agent read it now."""
        if not self._approval_menu.visible or self._busy:
            waiting = [item for item in self._session.queue.items if not item.running]
            messages = [item for item in waiting if item.run is None]
            if key == "up" and waiting:
                self._session.queue.remove(waiting[-1].id)
                self._put_back(waiting[-1].text)
                return True
            if key == "enter" and messages:
                if time.monotonic() - self._queued_at > _SECOND_ENTER_S:
                    now = self._host.send_now(messages[-1].id, self._stop_turn)
                    self.run_worker(now, name="send now")
                return True
            return False
        if key == "up":
            self._approval_menu.action_move_up()
            return True
        if key == "down":
            self._approval_menu.action_move_down()
            return True
        if key == "enter":
            self._approval_menu.action_confirm()
            return True
        if key == "escape":
            self._approval_menu.action_select_reject()
            return True
        return False

    @property
    def _approval(self) -> ApprovalPolicy:
        """The session's approval policy, held by the host and read by the agent."""
        return self._host.approval

    async def action_cycle_approval_mode(self) -> None:
        # Cycling never answers the card on screen: going from "accept edits" back
        # to "default" passes through "auto", which would approve it. The new mode
        # applies from the next tool call; `/approval-mode` resolves a pending card.
        self._host.set_approval_mode(self._approval.mode.cycle_next().value)
        label = self._approval.mode.display_label()
        pending = " (from the next tool call; answer the card above)"
        await self._note(f"Permission mode: {label}{pending if self._pending_interrupts else ''}")
        self._refresh_prompt_guide()

    async def action_interrupt(self) -> None:
        """Ctrl+C: interrupt → copy → double-press to exit.

        Priority:
        1. A turn is running → interrupt it (same as Ctrl+G).
        2. Idle with a text selection → copy it (OSC 52). Textual turns mouse
           drags into a selection; this is what lets the user actually copy it
           instead of quitting. (No mouse? Use ``/copy`` for the last reply.)
        3. Idle, nothing selected → first press arms exit and shows a hint, a
           second press within the window quits.
        """
        if self._busy:
            self._disarm_quit()
            await self.action_cancel_turn()
            return

        selected: str | None = None
        with contextlib.suppress(Exception):
            selected = self.screen.get_selected_text()
        if selected:
            self.copy_to_clipboard(selected)
            with contextlib.suppress(Exception):
                self.screen.selections = {}
            self._disarm_quit()
            self.notify("Copied selection to clipboard.", timeout=2.0)
            return

        if self._quit_armed:
            self.exit()
            return
        self._arm_quit()

    def _arm_quit(self) -> None:
        self._quit_armed = True
        self.notify("Press Ctrl+C again to exit.", timeout=2.0)
        if self._quit_timer is not None:
            self._quit_timer.stop()
        self._quit_timer = self.set_timer(2.0, self._disarm_quit)

    def _disarm_quit(self) -> None:
        self._quit_armed = False
        if self._quit_timer is not None:
            self._quit_timer.stop()
            self._quit_timer = None

    async def _auto_approve_pending_if_allowed(self) -> None:
        """Resume an already-shown approval once `/approval-mode` sets a mode that allows it.

        Drops the transient approval cards first so nothing stale lingers in the log.
        """
        if not (self._pending_interrupts and self._should_auto_approve_pending()):
            return
        await self._clear_approval_blocks()
        # On the turn worker, like a menu choice, so Ctrl+C can cancel the turn.
        await self._resume_pending({"type": "approve"})

    async def on_approval_menu_selected(self, event: ApprovalMenu.Selected) -> None:
        if not self._pending_interrupts or self._busy:
            return
        option = event.option
        for category in option.allowlist_categories:
            self._approval.allow(category)
            await self._note(f"Always allow {always_allow_label([category])} for this session.")
        self._hide_approval_menu()
        await self._resume_pending(option.decision)

    def on_markdown_link_clicked(self, event: Markdown.LinkClicked) -> None:
        """Open file:// links in the OS default application (see ``_open_file``)."""
        href = event.href
        if href.startswith("file://"):
            self._open_file(Path(urllib.request.url2pathname(urllib.parse.urlparse(href).path)))
            event.prevent_default()

    def on_artifact_line_opened(self, event: ArtifactLine.Opened) -> None:
        self._open_file(event.path)

    def _open_file(self, path: Path) -> None:
        """Open a document (an image, PDF, page, table or text) inside the
        workspace or the session's output in the OS default application. The
        model writes these links and the files they point at, so anything else
        is revealed in its folder instead: a click never launches a program."""
        target = path.resolve()
        roots = (workspace_root(), self._session.output_dir)
        inside = any(target.is_relative_to(root.resolve()) for root in roots)
        if inside and target.suffix.lower() in _VIEWABLE_SUFFIXES:
            open_path(target)
        else:
            reveal_path(target)

    def on_resize(self, event: events.Resize) -> None:
        # Not a share of the screen in the stylesheet: the panel around the prompt
        # would take its height from the text, not from what shows of it.
        lines = max(8, event.size.height // 3)
        for selector, height in (("#prompt", lines), ("#input-row", lines + 2)):
            for widget in self.query(selector):
                widget.styles.max_height = height
        if self._resize_timer is not None:
            self._resize_timer.stop()
        self._resize_timer = self.set_timer(
            _RESIZE_DEBOUNCE_SECONDS,
            self._refresh_after_resize,
        )

    def _refresh_after_resize(self) -> None:
        # Textual handles widget layout on its own, but our markdown bodies
        # don't re-wrap until their content is re-rendered, so nudge each
        # wrapping widget explicitly. A whole-screen refresh covers the rest.
        self._resize_timer = None
        # This is a debounced timer callback; it can fire while the app is tearing
        # down (e.g. the test harness exiting), when there is no active screen.
        # Touching `self.screen` then raises ScreenStackError, so bail out.
        if not self.screen_stack:
            return
        for widget in (
            *self.query(MessageBlock),
            *self.query(ApprovalBlock),
            *self.query(ToolBlock),
        ):
            widget.refresh_for_width()
        self.screen.refresh(layout=True, repaint=True)

    def _jump_to_latest(self) -> None:
        """Scroll to the newest content and re-engage the bottom anchor.

        For user-initiated events (a submitted prompt, a command's response, a
        pending approval) the newest content is what the user acted for, so it
        jumps even if they had scrolled up. Streamed deltas never call this;
        they rely on the anchor alone, which respects a reader's position.
        """
        if not self.is_mounted:
            return
        self._log.scroll_end(animate=False)

    def _set_status(self, text: str) -> None:
        self._status_text = text
        self.query_one("#status", StatusBar).set_state(
            pending_count=len(self._pending_interrupts),
            tool_toggle_available=any(block.expandable for block in self._tool_blocks),
            tools_expanded=self._tools_expanded,
            approval_mode_label=self._approval.mode.display_label(),
        )
        self._refresh_prompt_guide()

    def on_text_area_changed(self, event) -> None:
        if event.text_area.id != "prompt":
            return
        if getattr(event.text_area, "consume_changed_suppression", lambda: False)():
            return
        if self._setting_prompt_value:
            self._setting_prompt_value = False
        elif self._history.is_navigating:
            self._history.reset()
        self._refresh_prompt_guide()
        if self._pending_interrupts and self._approval_menu.visible:
            self._approval_menu.set_reply_preview(self._prompt.value)

    async def on_prompt_text_area_submitted(self, event: PromptTextArea.Submitted) -> None:
        await self._submit(event.value)

    async def _submit(self, shown: str, *, after: bool = False) -> None:
        """Take what the user sent, as the prompt showed it. While a turn runs a
        message waits for the agent's next step, or with ``after`` for the turn to
        end."""
        shown = shown.strip()
        text = self._prompt.full_text(shown)
        if not shown:
            return

        self._history.record(shown)
        self._history.reset()
        self._prompt.clear()

        if looks_like_command(shown) and not self._calls_skill(shown):
            await self._handle_command(shown)
            return

        if self._pending_interrupts and not after:
            # Typing a message while approval is pending is the "No, and tell the
            # agent what to do differently" path: decline the action and send the
            # text as the reason the model sees. (respond is a synthetic success,
            # used only as a fallback when the request disallows reject.)
            allowed = self._pending_allowed_decisions()
            if "reject" in allowed:
                await self._resume_pending({"type": "reject", "message": text})
            elif "respond" in allowed:
                await self._resume_pending({"type": "respond", "message": text})
            else:
                await self._note("This request can't take a reply. Choose an option above.")
            return

        if self._agent is None:
            await self._note(
                "No model is ready yet. Open the selector with `/model` to choose one and "
                "add the provider's API key (or pick a local Ollama model that does not need one)."
            )
            return

        if self._under_way:
            self._session.queue.add(text, after=after)
            self._queued_at = time.monotonic()
            return
        await self._begin_turn(text)

    @property
    def _under_way(self) -> bool:
        """Whether a turn runs or has stopped at an approval, or a command that
        waited for one is being carried out."""
        return self._busy or bool(self._pending_interrupts) or self._session.queue.busy

    async def _at_rest(self, text: str, run: Command) -> None:
        """Carry out a command that no turn may run under: now, or once it has
        ended. In the queue either way, so a message sent meanwhile waits for it."""
        queue = self._session.queue
        waits = self._under_way or bool(queue.items)
        queue.add(text, run=partial(self._attempt, run), brief=not waits)
        await self._go_on()

    async def _attempt(self, run: Command) -> bool:
        """Carry out a command, showing an error of its in the log. Whether it was done."""
        try:
            return await run() is not False
        except Exception as exc:
            await self._render_error(exc)
            return False

    async def _go_on(self) -> None:
        """Take up what waited for a turn to end: the commands, up to the next
        message, which starts a turn. That turn's end comes back here. What waits
        behind a command that could not be done goes back to the user."""
        while not self._under_way and (item := self._session.queue.next()) is not None:
            if item.run is None:
                self._session.queue.remove(item.id)
                await self._begin_turn(item.text, cut_in=item.cut_in)
            elif not await self._session.queue.carry_out(item):
                self._hand_back()

    def _show_queue(self) -> None:
        if not self.screen_stack:  # the app is closing
            return
        self.query_one("#queue", QueueView).set_items(
            [
                replace(item, text=self._prompt.with_marks(item.text))
                for item in self._session.queue.listed
            ]
        )
        self._refresh_prompt_guide()

    def _hand_back(self) -> None:
        """Put the messages that wait back in the prompt."""
        if text := self._session.queue.give_back():
            self._put_back(text)

    def _put_back(self, text: str) -> None:
        """Put a message that was not sent in the prompt, ahead of any draft."""
        text, draft = self._prompt.with_marks(text), self._prompt.value
        self._set_prompt_value(f"{text}\n\n{draft}" if draft.strip() else text)
        self._refresh_prompt_guide()

    async def _begin_turn(self, text: str, *, cut_in: bool = False) -> None:
        self._session.adopt_title(text)
        self._busy = True
        self._turn_started = time.monotonic()
        self.query_one("#plan", PlanView).set_plan(None)
        self._cancel_requested = False
        self._cancel_rendered = False
        self._julia_running_on_cancel = False

        await self._mount_welcome_if_empty()
        await self._mount_user_message(text)
        self._jump_to_latest()
        self._set_status("thinking…")

        # Its own group: `exclusive` cancels every worker in the group, and the
        # warm-up watch, model switch and the like run in the default one.
        self._turn_worker = self.run_worker(
            self._run_turn(text, cut_in), exclusive=True, group="turn", name="turn"
        )

    async def _mount_user_message(self, text: str) -> None:
        shown = self._prompt.with_marks(text)
        await self._log.mount(MessageBlock("You", "user", shown, markdown="\n" in shown))

    def on_prompt_text_area_history_previous(self, event: PromptTextArea.HistoryPrevious) -> None:
        new_value = self._history.up(event.current_text)
        if new_value is None:
            return
        self._set_prompt_value(new_value)
        self._refresh_prompt_guide()

    def on_prompt_text_area_history_next(self, event: PromptTextArea.HistoryNext) -> None:
        new_value = self._history.down()
        if new_value is None:
            return
        self._set_prompt_value(new_value)
        self._refresh_prompt_guide()

    async def action_complete_prompt(self) -> None:
        """Tab: complete a command, or while a turn runs send the message for later."""
        prompt_input = self._prompt
        if self.focused is not prompt_input:
            return
        value = prompt_input.value
        if self._under_way and (not looks_like_command(value) or self._calls_skill(value)):
            await self._submit(value, after=True)
            return

        command, separator, rest = prompt_input.value.partition(" ")
        if not command.startswith("/") or (separator and rest):
            return

        matches = matching_specs(command, self._command_specs())
        if len(matches) != 1:
            self._refresh_prompt_guide()
            return

        completed = matches[0].name
        if not separator and matches[0].argument_hint:
            completed += " "
        self._set_prompt_value(completed)
        self._refresh_prompt_guide()

    async def _handle_command(self, command: str) -> None:
        """Dispatch a slash command to its ``_command_<name>`` handler.

        The handler method is named by the spec (``SlashCommandSpec.handler_attr``),
        so declaring a spec in ``commands.py`` and defining the method here is all
        it takes to add a command.
        """
        head, _, tail = command.partition(" ")
        spec = find_command(head.lower())
        if spec is None:
            await self._note(f"unknown command: {head}. Try /help.")
            return
        arg = tail.strip()
        run = partial(getattr(self, spec.handler_attr), arg)
        if needs_rest(spec.name, arg):
            await self._at_rest(command, run)
        else:
            await self._attempt(run)

    async def _command_transcript(self, arg: str) -> None:
        fmt = arg.lower()
        if fmt not in ("", "html", "md", "markdown"):
            await self._note("usage: /transcript [md]")
            return
        out = self._session.output_dir
        with TraceLog.open_readonly(self._session.state_dir / "trace.sqlite") as trace:
            events = trace.iter_events()
        if fmt in ("", "html"):
            target = out / "transcript.html"
            content = render_html(events, artifact_dirs=[out, out / "artifacts"])
        else:
            target = out / "transcript.md"
            content = render_markdown(events)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        open_path(target)
        await self._note(f"transcript written to {target}")

    async def _command_copy(self, _arg: str) -> None:
        await self._copy_last_assistant_message()

    async def _command_clear(self, _arg: str) -> None:
        await self._clear_visible_log()

    async def _command_quit(self, _arg: str) -> None:
        self.exit()

    async def _command_help(self, _arg: str) -> None:
        # Commands only; /skills lists the skills a message can call up.
        lines = [f"{spec.name:<16}{spec.description}" for spec in ALL_COMMANDS]
        await self._note("\n".join(lines))

    async def _command_approval_mode(self, arg: str) -> None:
        if not arg:
            await self._note(
                f"approval mode is `{self._approval.mode.value}`. "
                "Usage: /approval-mode ask|workspace|auto"
            )
            return
        try:
            self._host.set_approval_mode(arg)
        except ValueError as exc:
            await self._note(str(exc))
            return
        await self._note(f"approval mode set to `{self._approval.mode.value}` for this session.")
        await self._auto_approve_pending_if_allowed()
        self._refresh_prompt_guide()

    async def _command_key(self, arg: str) -> None:
        """View provider API keys, or set one (``/key openai``).

        Setting a key here works even when the provider's key is already present,
        so it is the way to replace a wrong or expired one without leaving the app.
        """
        from makker.credentials import key_status, provider_by_name, user_env_path

        if not arg:
            lines = [f"API keys are saved in {user_env_path()}", ""]
            for st in key_status():
                if not st.is_set:
                    detail = "not set"
                elif st.source == "environment":
                    detail = f"set in your environment ({st.masked})"
                elif st.shadowed:
                    detail = f"saved, overridden by your environment ({st.masked})"
                else:
                    detail = f"saved ({st.masked})"
                lines.append(f"  {st.label:<10} {st.env_var:<20} {detail}")
            lines.append("")
            lines.append("Set or replace one with `/key <provider>`, e.g. `/key openai`.")
            await self._note("\n".join(lines))
            return

        info = provider_by_name(arg)
        if info is None or info.key_env_var is None:
            from makker.credentials import key_providers

            known = ", ".join(p.name for p in key_providers())
            await self._note(f"unknown provider `{arg}`. Known: {known}.")
            return

        env_var = info.key_env_var

        def _on_key(key: str | None) -> None:
            if not key:
                self.run_worker(self._note(f"`{info.label}` key unchanged."), name="key-note")
                return
            from makker.credentials import store_credential

            store_credential(env_var, key)
            saved = partial(self._key_saved, env_var)
            self.run_worker(self._at_rest(f"/key {info.name}", saved), name="key-note")

        self.push_screen(ApiKeyModal(env_var=env_var, provider_label=info.label), _on_key)

    async def _key_saved(self, env_var: str) -> None:
        """Say where a key was saved, and rebuild the agent if its model uses it.

        The model client reads its key when it is built, so without the rebuild
        the running agent keeps the old one.
        """
        from makker.credentials import user_env_path
        from makker.models import key_env_var

        note = f"Saved {env_var} to {user_env_path()}."
        model = self._model_label
        uses_it = model and self._agent_factory is not None and key_env_var(model) == env_var
        if uses_it and await self._rebuild_agent(model):
            note += f" `{model}` uses it from the next turn."
        await self._note(note)

    async def _note(self, text: str) -> None:
        await self._log.mount(MessageBlock("System", "system", text))
        self._jump_to_latest()

    async def _copy_last_assistant_message(self) -> None:
        """Copy the most recent assistant reply to the clipboard (OSC 52).

        A reliable alternative to mouse-selection when the terminal doesn't
        cooperate with Textual's text selection.
        """
        assistant_blocks = [
            block for block in self._log.query(MessageBlock) if block.has_class("assistant")
        ]
        if not assistant_blocks:
            await self._note("no assistant message to copy yet")
            return
        self.copy_to_clipboard(assistant_blocks[-1].content_text)
        await self._note("copied the last assistant message to the clipboard")

    async def _command_add_dir(self, raw: str) -> bool | None:
        """Add a folder to the agent filesystem, or list the folders already added.

        With no argument, lists the folders added this session; with a path,
        records it so the file tools reach it. The real-path backend already
        reaches any absolute path, so the folder is usable on the next tool call.
        """
        if self._backend is None:
            await self._note("adding folders isn't available in this session.")
            return

        path = raw.strip().strip("\"'")
        if not path:
            dirs = added_dirs(self._backend)
            if dirs:
                lines = ["Added folders:"]
                lines += [f"  `{entry.path}`" for entry in dirs]
                await self._note("\n".join(lines))
            else:
                await self._note(
                    "usage: /add-dir <path>. Adds a folder the agent can read and edit."
                )
            return

        try:
            entry = add_dir(self._backend, path, workspace=workspace_root())
        except AddDirError as exc:
            await self._note(f"could not add folder: {exc}")
            return False

        await self._note(
            f"Added `{entry.path}`. The agent reads, greps, writes, and edits it "
            f"by its real absolute path in every tool."
        )

    async def _command_model(self, raw: str) -> None:
        """Open the selector, or switch directly to a given ``provider:model``."""
        target = raw.strip().strip("\"'")
        if not target:
            self.push_screen(ModelMenu(current=self._model_label), self._after_model_menu)
            return
        await self._switch_model(target)

    def _after_model_menu(self, choice: ModelChoice | None) -> None:
        if choice is None:
            return
        model_id, scope = choice
        self.run_worker(self._switch_model(model_id, scope=scope), name="model-switch")

    async def _switch_model(self, model_id: str, *, scope: str = "workspace") -> None:
        """Switch to ``model_id``, prompting for a missing provider key first.

        What there is to ask or refuse comes at once; the switch itself waits for a
        running turn to end. Local models go through ``_prepare_local_model``
        instead of the key prompt.
        """
        if self._agent_factory is None:
            await self._note("switching models isn't available in this session.")
            return
        waits = any(item.run is not None for item in self._session.queue.items)
        if model_id == self._model_label and self._agent is not None and not waits:
            await self._note(f"already using `{model_id}`.")
            return

        from makker.models import is_local, missing_provider_error

        # A prefix-less free-text spec would skip every check below and fail
        # opaquely on the next turn instead.
        problem = missing_provider_error(model_id)
        if problem is not None:
            await self._note(problem)
            return

        if is_local(model_id):
            await self._prepare_local_model(model_id, scope)
            return

        from makker.credentials import missing_credential

        env_var = missing_credential(model_id)
        if env_var is not None:
            self._prompt_api_key(model_id, scope, env_var)
            return
        await self._apply_at_rest(model_id, scope)

    async def _prepare_local_model(self, model_id: str, scope: str) -> None:
        """Check a local (Ollama) model is reachable, pulled, and tool-capable,
        then switch. Reports if the server is down; pulls the model if missing.
        """
        from makker import ollama_client
        from makker.models import is_ollama_cloud

        if not await ollama_client.is_reachable():
            await self._note(
                f"Ollama isn't reachable at {ollama_client.host()}. "
                f"{ollama_client.how_to_start()}, then try again."
            )
            return
        if is_ollama_cloud(model_id):
            # Hosted by Ollama (needs `ollama signin`); nothing to pull locally.
            await self._apply_at_rest(model_id, scope)
            return
        name = ollama_client.model_name(model_id)
        if await ollama_client.is_installed(name):
            await self._apply_local_if_tool_capable(model_id, scope, name)
            return

        def _after_pull(ok: bool | None) -> None:
            if ok:
                self.run_worker(
                    self._apply_local_if_tool_capable(model_id, scope, name), name="model-switch"
                )
            else:
                self.run_worker(
                    self._note(f"`{name}` was not pulled; switch cancelled."),
                    name="model-note",
                )

        self.push_screen(OllamaPullModal(model_name=name), _after_pull)

    async def _apply_local_if_tool_capable(self, model_id: str, scope: str, name: str) -> None:
        """Switch only if the daemon exposes tool calling for the model; the
        agent is tool-driven, so a tool-less model can't run here."""
        from makker import ollama_client

        if not await ollama_client.supports_tools(name):
            await self._note(
                f"`{model_id}` doesn't support tool calling, which this agent requires. "
                "Pick a tool-capable model, or update Ollama and re-pull if it should "
                "support tools."
            )
            return
        await self._apply_at_rest(model_id, scope)

    def _prompt_api_key(self, model_id: str, scope: str, env_var: str) -> None:
        """Collect the provider key in a modal, store it, then resume the switch."""
        from makker.models import provider_info

        info = provider_info(model_id)
        label = info.label if info else model_id

        def _on_key(key: str | None) -> None:
            if not key:
                self.run_worker(
                    self._note(f"`{model_id}` needs {env_var}; switch cancelled."),
                    name="model-note",
                )
                return
            from makker.credentials import store_credential

            store_credential(env_var, key)
            self.run_worker(self._apply_at_rest(model_id, scope), name="model-switch")

        self.push_screen(ApiKeyModal(env_var=env_var, provider_label=label), _on_key)

    async def _apply_at_rest(self, model_id: str, scope: str) -> None:
        await self._at_rest(f"/model {model_id}", partial(self._apply_model, model_id, scope))

    async def _apply_model(self, model_id: str, scope: str) -> bool:
        """Rebuild the agent on the new model and persist the choice."""
        if not await self._rebuild_agent(model_id):
            return False
        from makker.model_choices import remember_model

        where = remember_model(model_id, scope=scope, workspace=workspace_root())
        await self._note(f"model changed to `{model_id}` (saved to {where}).")
        return True

    async def _rebuild_agent(self, model_id: str) -> bool:
        """Build the agent on ``model_id``; ``False`` (with a note) if that fails.

        The rebuilt agent shares the session's checkpointer and thread id, so
        the conversation continues; ``/add-dir`` folders are re-applied.
        """
        dirs = [entry.path for entry in added_dirs(self._backend)] if self._backend else []
        # A local model not used here before is loaded to see what fits this
        # machine; off the event loop, so the screen stays alive meanwhile.
        name = model_id.partition(":")[2] or model_id
        await self._host.measure_model(
            model_id,
            on_wait=lambda: self._note(
                f"Measuring what context size `{name}` can run with on this machine…"
            ),
        )
        try:
            agent, backend = self._agent_factory(model_id, dirs)
        except Exception as exc:
            await self._note(f"could not switch to `{model_id}`: {exc}")
            return False

        self._agent = agent
        self._backend = backend
        self._model_label = model_id
        self._host.adopt_agent(agent, backend, model=model_id)
        self.query_one("#status", StatusBar).set_model(model_id)
        self._refresh_context_status()
        self._refresh_subtitle()
        return True

    async def _command_effort(self, arg: str) -> None:
        """Show the current model's effort and its levels, or set one. The level is
        saved for the model (``model_settings``) and applies from the next turn."""
        from dataclasses import replace

        from makker.model_settings import effort, effort_levels, load_settings, save_settings

        model_id = self._model_label
        levels, default = effort_levels(model_id) if model_id else ([], None)
        if not levels:
            await self._note(f"`{model_id or 'this model'}` has no effort levels to choose from.")
            return
        level = arg.strip().lower()
        if not level:
            await self._note(
                f"effort is `{effort(model_id)}`. Levels: {', '.join(levels)}. "
                "Usage: /effort <level>"
            )
            return
        if level not in levels:
            await self._note(f"`{model_id}` offers these levels: {', '.join(levels)}.")
            return
        if self._agent_factory is None:
            await self._note("changing the effort isn't available in this session.")
            return
        chosen = None if level == default else level
        save_settings(model_id, replace(load_settings(model_id), effort=chosen))
        if await self._rebuild_agent(model_id):
            await self._note(f"effort set to `{level}` for `{model_id}`.")

    def _refresh_subtitle(self) -> None:
        parts = [self._session_label]
        if self._model_label:
            parts.append(self._model_label)
        parts.append(display_session_id(self._session.session_id))
        self.sub_title = " · ".join(parts)

    async def _run_turn(self, prompt: str, cut_in: bool) -> None:
        self._set_status("thinking…")
        try:
            result = await self._host.drive_turn(
                lambda: self._host.runner.run_prompt(
                    prompt, cut_in=cut_in, on_message=self._render_message
                ),
                on_message=self._render_message,
            )
            await self._apply_turn_result(result)
        except asyncio.CancelledError:
            await self._render_turn_cancelled()
            raise
        except Exception as exc:
            await self._render_turn_error(exc)
        finally:
            await self._finish_turn()

    async def _resume_turn(
        self,
        resume_payload: dict[str, dict[str, list[dict[str, str]]]],
    ) -> None:
        self._set_status("resuming…")
        try:
            result = await self._host.drive_turn(
                lambda: self._host.runner.resume(resume_payload, on_message=self._render_message),
                on_message=self._render_message,
            )
            await self._apply_turn_result(result)
        except asyncio.CancelledError:
            await self._render_turn_cancelled()
            raise
        except Exception as exc:
            await self._render_turn_error(exc)
        finally:
            await self._finish_turn()

    async def _render_turn_cancelled(self) -> None:
        # One cancel propagates CancelledError up through every nested
        # _resume_turn/_run_turn in an auto-approve chain, and each would render.
        # Render only the first (it carries the Julia-running detail, before the
        # inner _finish_turn clears the flag); swallow the rest.
        if self._cancel_rendered:
            return
        self._cancel_rendered = True
        await self._flush_stream()
        await self._mark_running_tools_cancelled()
        self._reset_approval_state()
        await self._clear_approval_note()
        if any(item.cut_in for item in self._session.queue.items):
            return  # stopped for a message, which says so by coming next
        if self._julia_running_on_cancel:
            # The kernel interrupts the running eval (SIGINT) and keeps the session,
            # unless the eval was wedged and had to be restarted.
            preserved = getattr(self._session.julia, "cancel_preserved_state", True)
            message = (
                "Turn cancelled. Interrupted the running Julia command; loaded "
                "packages and variables are intact."
                if preserved
                else "Turn cancelled. The Julia command wouldn't interrupt, so the "
                "session was restarted and its state cleared."
            )
        else:
            message = "Turn cancelled."
        await self._log.mount(MessageBlock("System", "system", message))
        self._jump_to_latest()

    async def action_cancel_turn(self) -> None:
        if self._busy and not self._cancel_requested:
            self._hand_back()
            await self._stop_turn()

    async def _stop_turn(self) -> bool:
        """Stop the running turn; whether there is one."""
        if not self._busy or self._cancel_requested:
            return False
        self._cancel_requested = True
        self._julia_running_on_cancel = self._has_running_julia_tool()
        self._set_status(
            "cancelling… (interrupting Julia)" if self._julia_running_on_cancel else "cancelling…"
        )
        worker = self._turn_worker
        if worker is not None:
            with contextlib.suppress(Exception):
                worker.cancel()
        return True

    def _has_running_julia_tool(self) -> bool:
        # A call the model is still writing has not reached Julia.
        running = {b.tool_name for b in self._tool_blocks if b.status == "running" and b.started}
        if schema.TASK_TOOL in running:
            running |= subagent_tools_under_way(self._session.trace)
        return not running.isdisjoint({"run_julia", "plot_julia"})

    async def _mark_running_tools_cancelled(self) -> None:
        for block in self._tool_blocks:
            if block.status == "running":
                await block.set_cancelled("turn cancelled")

    def _reset_approval_state(self) -> None:
        self._pending_interrupts = []
        self._active_approval_blocks = []
        self._hide_approval_menu()

    async def _apply_turn_result(self, result: TurnRunResult) -> None:
        await self._flush_stream()
        await self._show_new_artifacts()  # the pictures the reply links
        self._refresh_context_status()
        self._pending_interrupts = result.interrupts
        if self._pending_interrupts:
            await self._render_interrupts(result.interrupts)
            return
        self._active_approval_blocks = []

    def _should_auto_approve_pending(self) -> bool:
        return self._approval.approves(self._pending_interrupts)

    async def action_approve_pending(self) -> None:
        if not self._pending_interrupts or self._busy:
            return
        if "approve" not in self._pending_allowed_decisions():
            return
        await self._resume_pending({"type": "approve"})

    async def action_reject_pending(self) -> None:
        if not self._pending_interrupts or self._busy:
            return
        if "reject" not in self._pending_allowed_decisions():
            return
        await self._resume_pending({"type": "reject"})

    async def _render_turn_error(self, exc: Exception) -> None:
        await self._flush_stream()
        await self._mark_running_tools_cancelled()
        self._reset_approval_state()
        await self._clear_approval_note()
        self._hand_back()
        await self._render_error(exc)
        await self._note(
            "The turn stopped early. You can retry your last message or continue from here."
        )

    async def _finish_turn(self) -> None:
        # The kernel self-heals a cancelled eval (SIGINT + drain, keeping state), so
        # there's no force-restart here anymore; see ``JuliaKernel.eval``.
        self._cancel_requested = False
        self._julia_running_on_cancel = False
        self._busy = False
        self._turn_started = None
        if not self._pending_interrupts:
            # A step that never heard its end (the stream dropped it) has ended
            # with the turn; under way, it would stay out of sight for good.
            for block in self._tool_blocks:
                if block.under_way:
                    await block.set_result("")
        for group in self._log.query(StepGroup):
            if group.live:
                group.settle()
        self._set_status("approval required" if self._pending_interrupts else "ready")
        if not self._pending_interrupts:
            self.query_one("#plan", PlanView).set_plan(None)
            # Settle duties (report sidecar refresh) run in the host's turn
            # loop; here only the UI reset and the one-time title upgrade.
            task = self._host.maybe_title()
            if task is not None:
                self._title_task = task
            self._hide_approval_menu()
            self._prompt.focus()
        self._refresh_prompt_guide()
        # A worker of its own: the next turn's worker cancels this one.
        self.run_worker(self._go_on(), name="queue")

    def _show_approval_menu(self) -> None:
        allowed = self._pending_allowed_decisions()
        offers = [self._approval.always_allow_offer(i.value) for i in self._pending_interrupts]
        options = build_approval_options(
            allowed_decisions=allowed,
            always_allow=frozenset.intersection(*offers) if offers else frozenset(),
        )
        self._approval_menu.set_options(options)
        self._approval_menu.show_menu()
        self._prompt.focus()
        self._refresh_prompt_guide()

    def _hide_approval_menu(self) -> None:
        if self._approval_menu is not None:
            self._approval_menu.hide_menu()

    async def _render_message(self, msg: Any) -> None:
        # TurnRunner emits exactly these event types (see agent/turns.py);
        # tool results arrive as TurnToolEvents, never as raw ToolMessages.
        if isinstance(msg, TurnTextDelta):
            if msg.text:
                await self._stream.append_prose(self._log, msg.text)
            return

        if isinstance(msg, TurnTextEnd):
            await self._flush_stream()
            return

        if isinstance(msg, TurnReasoningDelta):
            await self._render_reasoning_delta(msg)
            return

        if isinstance(msg, TurnToolEvent):
            await self._render_tool_event(msg)
            # A step ending moves into the log at once; the status line follows
            # in the same frame rather than on its next tick.
            self.query_one("#live-status", LiveStatus).refresh_activity()
            return

        if isinstance(msg, TurnUserMessage):
            await self._flush_stream()
            await self._mount_user_message(msg.text)
            return

        if isinstance(msg, TurnSubagentEvent):
            await self._render_subagent_event(msg)
            return

        if isinstance(msg, TurnCompaction | TurnNote):
            await self._flush_stream()
            await self._note(msg.text)
            return

        if isinstance(msg, TurnUsage):
            self._refresh_context_status()

    async def _render_reasoning_delta(self, msg: TurnReasoningDelta) -> None:
        await self._stream.append_reasoning(
            msg.text, self._step_group, verbose=self._tools_expanded
        )
        if msg.text:
            self._set_status("thinking…")

    async def _render_tool_event(self, msg: TurnToolEvent) -> None:
        if msg.tool_name == "write_todos":
            # The plan is shown as the plan, above the status line, not as a step.
            todos = parse_todos((msg.args or {}).get("todos"))
            if todos is not None:
                self.query_one("#plan", PlanView).set_plan(todos)
            return
        if msg.event != "composing":
            # The message is whole: what the model thought or said before the
            # call is complete. While it still writes the call, more of that may
            # be arriving, and belongs where it started.
            await self._flush_stream()
        if msg.event == "delta":
            block = self._matching_tool_block(
                tool_call_id=msg.tool_call_id,
                tool_name=msg.tool_name,
            )
            if block is None:
                block = await self._add_tool_block(msg.tool_name, tool_call_id=msg.tool_call_id)
            await block.append_output(msg.content)
            return

        if msg.event in {"composing", "requested", "started"}:
            # Announced while the model writes it (``composing``), complete with
            # its arguments (``requested``), then run (``started``): one step.
            await self._mount_tool_call(
                {"name": msg.tool_name, "args": msg.args or {}, "id": msg.tool_call_id},
                started=msg.event == "started",
            )
            return

        block = self._matching_tool_block(
            tool_call_id=msg.tool_call_id,
            tool_name=msg.tool_name,
        )
        if block is None:
            block = await self._add_tool_block(msg.tool_name, tool_call_id=msg.tool_call_id)
        await block.set_result(msg.content, is_error=msg.event == "error")
        await self._show_new_artifacts()
        self._set_status("thinking…")

    async def _render_subagent_event(self, msg: TurnSubagentEvent) -> None:
        """Each call a subagent makes is a line its own step prints."""
        payload = msg.event.payload
        if msg.event.kind == schema.TOOL_CALL:
            block = self._matching_tool_block(tool_call_id=msg.task, tool_name=schema.TASK_TOOL)
            if block is not None:
                what = shorten_single_line(step_what(payload.get("args")), 200)
                await block.append_output(f"{tool_label(str(payload.get('name')))}  {what}\n")
        elif msg.event.kind == schema.TOOL_RESULT:
            await self._show_new_artifacts()

    async def _show_new_artifacts(self) -> None:
        """Give each figure, image or report a tool has just made a line of its
        own in the log, as the web UI gives it a card."""
        async with self._artifact_lock:  # two calls can end at the same time
            for event in self._session.trace.events_after(
                self._artifact_mark, kinds=(schema.ARTIFACT,)
            ):
                self._artifact_mark = event.id
                payload = event.payload
                if not payload.get("path"):
                    continue
                await self._log.mount(
                    ArtifactLine(
                        self._session.output_dir / str(payload["path"]),
                        kind=payload.get("kind"),
                        mime=payload.get("mime"),
                        caption=str(payload.get("caption") or ""),
                    )
                )

    async def _flush_stream(self) -> None:
        await self._stream.flush(reasoning_expanded=self._tools_expanded)

    async def _mount_tool_call(self, call: dict[str, Any], *, started: bool = False) -> None:
        name = call.get("name") or "tool"
        tool_call_id = str(call.get("id")) if call.get("id") else None
        args = call.get("args") if isinstance(call.get("args"), dict) else None
        existing = self._matching_tool_block(tool_call_id=tool_call_id, tool_name=name)
        if existing is not None:
            existing.set_args(args)
            if started and existing.status == "running":
                existing.mark_started()
            return
        block = await self._add_tool_block(name, args, tool_call_id=tool_call_id)
        if started:
            block.mark_started()
        self._set_status(f"running {tool_label(name)}…")

    async def _add_tool_block(
        self,
        name: str,
        args: dict[str, Any] | None = None,
        *,
        tool_call_id: str | None = None,
    ) -> ToolBlock:
        block = self._new_tool_block(name, args, tool_call_id=tool_call_id)
        # Listed before awaiting the mount, so whatever looks for the call's block
        # meanwhile finds this one.
        self._tool_blocks.append(block)
        group = await self._step_group()
        await group.add(block)
        return block

    async def _step_group(self, before: Any = None) -> StepGroup:
        """The group the next step joins: the one it follows directly in the log
        (just above ``before``, else at the end), or a new one."""
        children = list(self._log.children)
        at = children.index(before) if before in children else len(children)
        previous = children[at - 1] if at else None
        if isinstance(previous, StepGroup):
            return previous
        group = StepGroup(verbose=self._tools_expanded)
        await self._log.mount(group, before=before)
        return group

    def _live_activity(self) -> Activity | None:
        """What the status line above the prompt says, while a turn runs."""
        if not self._busy:
            return None
        return current_activity(
            self._tool_blocks,
            self._stream.reasoning,
            since=self._turn_started,
            cancelling=self._cancel_requested,
        )

    async def _render_interrupts(self, interrupts: list[TurnInterrupt]) -> None:
        self._active_approval_blocks = []
        rendered_cards = 0
        for interrupt in interrupts:
            await self._mark_tool_blocks_pending_approval(interrupt)
            for card in render_interrupt_cards(
                interrupt.interrupt_id,
                interrupt.value,
                workspace_root=workspace_root(),
            ):
                block = ApprovalBlock(card)
                await self._log.mount(block)
                self._active_approval_blocks.append(block)
                rendered_cards += 1

        # The card shows the request and the menu below shows the options, so no
        # extra "approval is pending" line is needed, only a note for the rare
        # request the TUI can't resolve at all.
        if self._pending_allowed_decisions():
            await self._clear_approval_note()
        else:
            await self._set_approval_note(
                "This request needs a decision the TUI can't make; resolve it elsewhere."
            )
        self._show_approval_menu()
        self._set_status("approval required")
        self._refresh_prompt_guide()
        self._jump_to_latest()

    async def _resume_pending(self, decision: dict[str, str]) -> None:
        if not self._pending_interrupts:
            await self._note("no approval is pending")
            return

        allowed = self._pending_allowed_decisions()
        decision_type = decision["type"]
        if decision_type not in allowed:
            rendered = ", ".join(sorted(allowed)) or "(none)"
            await self._note(f"`{decision_type}` is not allowed here. Allowed: {rendered}.")
            return

        self._hide_approval_menu()
        resume_payload = self._build_resume_payload(decision)
        # Decided: the interrupts are consumed by the payload. Clearing now
        # keeps the status bar and activity label from reporting an approval
        # as pending for the whole resumed turn.
        self._pending_interrupts = []
        self._busy = True
        self._turn_started = time.monotonic()
        self._cancel_requested = False
        self._cancel_rendered = False
        self._julia_running_on_cancel = False
        await self._preview_pending_decision(decision)
        self._set_status("resuming…")
        self._turn_worker = self.run_worker(
            self._resume_turn(resume_payload), exclusive=True, group="turn", name="turn"
        )

    async def action_clear_visible_log(self) -> None:
        await self._clear_visible_log()

    async def action_toggle_tool_output(self) -> None:
        """Ctrl+O: every step and what it showed, in full; again to condense."""
        self._tools_expanded = not self._tools_expanded
        for group in list(self._log.query(StepGroup)):
            await group.set_open(self._tools_expanded, verbose=self._tools_expanded)
        self._set_status(self._status_text)

    async def _clear_visible_log(self) -> None:
        if self._busy:
            await self._note("cannot clear the log while a turn is running")
            return
        if self._pending_interrupts:
            await self._note("cannot clear the log while approval is pending")
            return

        await self._log.remove_children()
        self._stream = _AssistantStream()
        self._tool_blocks.clear()
        self._active_approval_blocks.clear()
        self._pending_approval_note = None
        await self._mount_welcome_if_empty()
        self._set_status("ready")
        self._refresh_prompt_guide()

    async def _mount_welcome_if_empty(self) -> None:
        if self._log.children:
            return
        await self._log.mount(WelcomeBlock(label=self._session_label))
        self._jump_to_latest()

    def _command_specs(self) -> list[SlashCommandSpec]:
        # A skill is called up as /<name>; a command of the same name wins.
        skills = [
            SlashCommandSpec(f"/{skill.name}", _clip(skill.description, 80), "[message]")
            for skill in self._skills()
            if find_command(f"/{skill.name}") is None
        ]
        return list(ALL_COMMANDS) + skills

    def _skills(self) -> list[Skill]:
        # The prompt guide asks on every keystroke of a slash command: read the
        # skill folders at most every few seconds.
        cached = self._skills_cache
        now = time.monotonic()
        if cached is None or now - cached[0] > _SKILLS_FRESH_FOR:
            skills = skill_index(
                plugins=collect_skill_dirs(self._host.session_plugins),
                user_skills=self._session.user_skills,
            )
            cached = self._skills_cache = (now, skills)
        return cached[1]

    def _calls_skill(self, text: str) -> bool:
        head = text.split(maxsplit=1)[0]
        if find_command(head.lower()) is not None:
            return False
        return head[1:] in {skill.name for skill in self._skills()}

    async def _command_mcp(self, _arg: str) -> None:
        statuses = self._host.mcp_servers
        lines = [f"- {status.line()}" for status in statuses] or [
            "None yet. Add one with `makker mcp add <name> -- <command>`."
        ]
        lines += ["", "Change them with `makker mcp`; a change counts from the next session."]
        await self._log.mount(
            MessageBlock("MCP servers", "system", "\n".join(lines), markdown=True)
        )
        self._jump_to_latest()

    async def _command_plugins(self, arg: str) -> None:
        action, _, target = arg.strip().partition(" ")
        target = target.strip()
        if action in ("add", "remove") and target:
            # Preparing a plugin can take minutes: the chat goes on meanwhile.
            await self._note(f"{'Adding' if action == 'add' else 'Removing'} {target}…")
            self.run_worker(self._change_plugins(action, target), name="plugins")
            return
        await self._show_plugins([])

    async def _change_plugins(self, action: str, target: str) -> None:
        from makker.plugins.folder import PluginError

        try:
            await self._host.change_plugins(**{action: target})
        except (PluginError, HostBusy) as exc:
            lines = [f"{str(exc)[:1].upper()}{str(exc)[1:]}.", ""]
        else:
            lines = [f"{'Added' if action == 'add' else 'Removed'} {target}.", ""]
        await self._show_plugins(lines)

    async def _show_plugins(self, lines: list[str]) -> None:
        from makker.plugins import listing

        entries = self._host.plugin_entries
        offers = {o.name: o for o in listing.offers(workspace_root(), entries)}

        def line(name: str) -> str:
            offer = offers.get(name)
            about = f"{offer.label}. {offer.description}" if offer else "not found"
            return f"- `{name}` {_clip(about, 100)}"

        lines += [line(name) for name in entries] or ["None in this session."]
        more = [name for name in offers if name not in entries]
        if more:
            lines += ["", "**Can be added**", *(line(name) for name in more)]
        lines += ["", "`/plugins add <name or folder>` and `/plugins remove <name>` change them."]
        await self._log.mount(MessageBlock("Plugins", "system", "\n".join(lines), markdown=True))
        self._jump_to_latest()

    async def _command_jobs(self, arg: str) -> None:
        from makker.jobs.manager import describe, read_jobs, request_stop

        workspace = workspace_root()
        action, _, job_id = arg.strip().partition(" ")
        if action == "stop" and job_id.strip():
            found = request_stop(workspace, job_id.strip())
            text = (
                f"Stopping {job_id.strip()}." if found else f"There is no job `{job_id.strip()}`."
            )
        else:
            jobs = read_jobs(workspace)
            mine = self._session.session_id
            shown = [job for job in jobs if job.running or job.session == mine]
            text = "\n".join(f"- {describe(job, workspace)}" for job in shown) or "No jobs."
        await self._log.mount(MessageBlock("Jobs", "system", text, markdown=True))
        self._jump_to_latest()

    async def _command_skills(self, _arg: str) -> None:
        sources = skill_sources(
            plugins=collect_skill_dirs(self._host.session_plugins),
            workspace=workspace_root(),
            user_skills=self._session.user_skills,
        )
        states = skill_states(sources)
        lines: list[str] = []
        for folder, label in reversed(sources):
            here = [state for state in states if state.skill.source == label]
            if not here and label not in ("User", "Project"):
                continue
            lines.append(f"**{label}** · `{folder}`")
            lines += [
                f"- `/{state.skill.name}` {_clip(state.skill.description, 90)}"
                + (f" *({state.note})*" if state.note else "")
                for state in here
            ] or ["- none yet"]
            lines.append("")
        lines.append(
            "Call one up with `/<name>`. Add your own with `makker skills add <folder>`, "
            "or ask Makker to turn this chat into a skill."
        )
        await self._log.mount(MessageBlock("Skills", "system", "\n".join(lines), markdown=True))
        self._jump_to_latest()

    def _refresh_prompt_guide(self) -> None:
        guide = self.query_one("#prompt-guide", PromptGuide)
        guide.set_message(self._compute_prompt_guide())
        guide.set_activity(self._activity_label())

    def _activity_label(self) -> str:
        # Lives in the bottom bar next to the input. The Julia warm-up state
        # is a separate chip in the top status bar, so neither line ever
        # replaces the other.
        if self._pending_interrupts:
            return "approval required"
        if self._busy:
            # The status line above the prompt says what the agent is doing.
            return ""
        return "ready"

    def _compute_prompt_guide(self) -> str:
        position = self._history.position
        if position is not None:
            idx, total = position
            return f"History {idx}/{total} · Ctrl+P prev · Ctrl+N next"
        if self._pending_interrupts:
            value = self._prompt.value
            if looks_like_command(value):
                return self._command_guide(value)
            if value.strip():
                return "Enter sends this to the agent as what to do instead"
            # The approval menu beneath the prompt owns the key map (↑/↓ move,
            # enter confirm, type to reply); don't repeat it in the footer.
            return ""
        value = self._prompt.value
        if looks_like_command(value):
            return self._command_guide(value)
        if self._busy:
            if value.strip():
                return "Enter send at the agent's next step · Tab send after this turn"
            waiting = [item for item in self._session.queue.items if not item.running]
            now = " · Enter send it now" if any(item.run is None for item in waiting) else ""
            return "Ctrl+G cancel" + (f"{now} · ↑ edit what waits" if waiting else "")
        if self._tools_expanded:
            tool_hint = " · Ctrl+O condense steps"
        elif any(block.expandable for block in self._tool_blocks):
            tool_hint = " · Ctrl+O show all steps"
        else:
            tool_hint = ""
        # The current mode lives in the top status bar (always visible); the
        # footer only needs to say how to change it, not repeat its value.
        return (
            f"Enter send · Shift+Enter newline · Ctrl+P history · Shift+Tab cycle mode{tool_hint}"
        )

    def _command_guide(self, value: str) -> str:
        command, separator, rest = value.partition(" ")
        specs = self._command_specs()
        exact = next((spec for spec in specs if spec.name == command), None)

        if separator and not rest and exact and exact.argument_hint:
            return f"{exact.name} {exact.argument_hint} · Enter send · Ctrl+P history"

        matches = matching_specs(command, specs)
        if len(matches) == 1 and exact is not None:
            detail = exact.description
            if exact.argument_hint and not separator:
                detail += f" · {exact.argument_hint}"
            return f"{exact.name} · {detail}"

        if matches:
            rendered = " · ".join(spec.name for spec in matches[:5])
            if len(matches) > 5:
                rendered += " · ..."
            return f"Tab completes unique match · {rendered}"

        return "Unknown command · /help lists available commands"

    def _set_prompt_value(self, value: str) -> None:
        prompt_input = self._prompt
        self._setting_prompt_value = True
        prompt_input.suppress_next_changed()
        prompt_input.value = value

    def _pending_allowed_decisions(self) -> frozenset[str]:
        """Decisions every pending interrupt accepts, scoped to what the TUI can do."""
        return pending_allowed_decisions(self._pending_interrupts)

    def _build_resume_payload(
        self,
        decision: dict[str, str],
    ) -> dict[str, dict[str, list[dict[str, str]]]]:
        return build_resume_payload(self._pending_interrupts, decision)

    def _new_tool_block(
        self,
        name: str,
        args: dict[str, Any] | None = None,
        *,
        tool_call_id: str | None = None,
    ) -> ToolBlock:
        """A step for a tool call, open in full when Ctrl+O has shown every step."""
        return ToolBlock(name, args, tool_call_id=tool_call_id, expanded=self._tools_expanded)

    def _matching_tool_block(
        self,
        *,
        tool_call_id: str | None,
        tool_name: str,
    ) -> ToolBlock | None:
        if tool_call_id is not None:
            for block in reversed(self._tool_blocks):
                if block.tool_call_id == tool_call_id:
                    return block
        # By name only when an id is missing: parallel calls to one tool each
        # have their own id, and must keep their own card.
        for block in reversed(self._tool_blocks):
            if (
                block.tool_name == tool_name
                and not block.has_output
                and (tool_call_id is None or block.tool_call_id is None)
            ):
                return block
        return None

    async def _mark_tool_blocks_pending_approval(self, interrupt: TurnInterrupt) -> None:
        value = interrupt.value if isinstance(interrupt.value, dict) else {}
        action_requests = value.get("action_requests")
        if not isinstance(action_requests, list):
            return

        used: set[int] = set()
        for action in action_requests:
            if not isinstance(action, dict):
                continue
            tool_name = str(action.get("name") or "tool")
            for block in reversed(self._tool_blocks):
                if id(block) in used or block.tool_name != tool_name or not block.under_way:
                    continue
                await block.set_pending_approval()
                used.add(id(block))
                break

    async def _set_approval_note(self, text: str) -> None:
        """Mount the (single) transient "approval is pending" line, tracked so
        it can be removed once the user decides."""
        await self._clear_approval_note()
        block = MessageBlock("System", "system", text)
        self._pending_approval_note = block
        await self._log.mount(block)
        self._jump_to_latest()

    async def _clear_approval_note(self) -> None:
        if self._pending_approval_note is not None:
            with contextlib.suppress(Exception):
                await self._pending_approval_note.remove()
            self._pending_approval_note = None

    async def _clear_approval_blocks(self) -> None:
        """Remove the pending approval cards and the pending note from the log.

        Both are transient: their only job is to show the diff/command and the
        instruction while the user decides. Once decided, the outcome is
        carried by the tool card (running / rejected / responded) and the
        durable record lives in the SQLite trace, so leaving a stale colored
        card or a "approval is pending" line in the log just misleads.
        """
        for block in self._active_approval_blocks:
            with contextlib.suppress(Exception):
                await block.remove()
        self._active_approval_blocks = []
        await self._clear_approval_note()

    async def _preview_pending_decision(self, decision: dict[str, str]) -> None:
        decision_type = decision.get("type") or "pending"
        reason = decision.get("message")

        await self._clear_approval_blocks()

        # Not a call an earlier turn left without output, which was cancelled there, nor
        # a subagent whose call was asked about, which goes on whatever the answer.
        for block in self._tool_blocks:
            if block.status != "approval":
                continue
            if decision_type == "approve":
                await block.set_running()
            elif decision_type == "reject":
                await block.set_rejected(reason)
            elif decision_type == "respond":
                # The tool does not run; the user's message goes back as its result.
                await block.set_responded(reason)


_SKILLS_FRESH_FOR = 3.0  # seconds


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"
