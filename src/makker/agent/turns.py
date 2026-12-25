"""Turn runner for streaming agent messages and HITL interrupts.

Consumes deepagents' v3 ``astream_events`` stream via the typed projections
(``run.messages`` / ``run.tool_calls`` / ``run.interrupts`` / ``run.output``).
Owns the trace contract for user messages and HITL requests/responses so
call sites don't have to remember.
"""

from __future__ import annotations

import asyncio
import inspect
import warnings
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.constants import END
from langgraph.types import Command

from makker.agent.skills import pinned_skill_names
from makker.agent.tool_output import is_interrupt_payload, normalize_tool_output
from makker.trace import TraceLog
from makker.trace.messages import content_to_str
from makker.trace.schema import (
    CONTEXT_COMPACTION,
    HITL_REQUEST,
    HITL_RESPONSE,
    MESSAGE_USER,
    MODEL_USAGE,
    NO_REPLY_NOTE,
    TOOL_CALL,
    TOOL_RESULT,
    TURN_NO_REPLY,
)

# The turn runs on langgraph's v3 event stream on purpose, which warns that it is
# experimental at every turn: nothing a user can act on. Filtered here, after the
# imports above, because importing langchain_core turns its beta warnings back on
# (``surface_langchain_beta_warnings``) ahead of any earlier filter.
warnings.filterwarnings("ignore", message="The v3 streaming protocol on Pregel is experimental")

MessageCallback = Callable[[Any], Awaitable[None] | None]
ResumePayload = dict[str, dict[str, list[dict[str, str]]]]

# langchain's ``create_agent`` (which deepagents builds on) runs the model in a
# graph node named ``"model"``, and middleware hooks in ``"{name}.before_model"`` /
# ``".after_model"``. The v3 ``run.messages`` projection leaves tool results out
# (they come on ``run.tool_calls``) but surfaces a whole message that any other
# node writes. Only the model node's streams are the assistant's visible turn, so
# we render text and reasoning from that node alone.
_MODEL_NODE = "model"


@dataclass(frozen=True)
class TurnInterrupt:
    """A pending human-in-the-loop approval request."""

    interrupt_id: str
    value: Any


@dataclass(frozen=True)
class TurnRunResult:
    """Messages and pending interrupts emitted by one agent run."""

    messages: list[BaseMessage]
    interrupts: list[TurnInterrupt]


@dataclass(frozen=True)
class TurnTextDelta:
    """Incremental assistant answer text."""

    text: str


@dataclass(frozen=True)
class TurnTextEnd:
    """The model finished one reply; buffered text can be flushed/finalized."""


@dataclass(frozen=True)
class TurnReasoningDelta:
    """Incremental assistant reasoning text surfaced separately from the answer."""

    text: str


@dataclass(frozen=True)
class TurnToolEvent:
    """Lifecycle event for one streamed tool call."""

    event: str
    tool_name: str
    tool_call_id: str | None = None
    args: dict[str, Any] | None = None
    content: str = ""


@dataclass(frozen=True)
class TurnCompaction:
    """The conversation was compacted during the turn.

    ``payload`` is the ``context_compaction`` trace event's; ``text`` is the note
    a front end shows for it.
    """

    text: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class TurnNote:
    """A line about the turn for the front end to show in the thread."""

    text: str


@dataclass(frozen=True)
class TurnUserMessage:
    """A message the user sent during the turn has joined it: the agent sees it at
    the model call that comes next. ``id`` is its id in the queue."""

    text: str
    id: str


@dataclass(frozen=True)
class TurnUsage:
    """A model call finished and its usage was recorded: the context size changed.

    ``payload`` is the trace's ``model_usage`` event. Front ends refresh their
    context meter from the trace on it.
    """

    payload: dict[str, Any]


class TurnRunner:
    """Run one agent turn over the v3 typed-projection stream."""

    def __init__(
        self,
        agent: Any,
        *,
        thread_id: str,
        trace: TraceLog | None = None,
        news: Callable[[], str | None] | None = None,
    ) -> None:
        self._agent = agent
        self._config = {"configurable": {"thread_id": thread_id}}
        self._trace = trace
        # What happened in the session since the last turn that the agent has not
        # been told (a job ended); asked for at the start of each turn.
        self._news = news

    async def run_prompt(
        self,
        prompt: str,
        *,
        cut_in: bool = False,
        on_message: MessageCallback | None = None,
    ) -> TurnRunResult:
        """Run a turn on what the user said. With ``cut_in`` the one before was stopped
        for it, and the agent is told to go on with that work after."""
        if self._news is not None and (news := self._news()):
            await self.add_user_action(news)
        if self._trace is not None:
            self._trace.append(MESSAGE_USER, {"content": prompt})
        note = ""
        if cut_in:
            from makker.agent.queued import CUT_IN as note
        # ``skills_metadata: None`` has the skills middleware list the skill
        # folders again, so a skill added or removed since the last message counts.
        # A message that starts with ``/name`` pins that skill: its instructions
        # join the conversation whether or not the model would have read them.
        stream_input: dict[str, Any] = {
            "messages": [{"role": "user", "content": prompt + note}],
            "skills_metadata": None,
        }
        if pinned := pinned_skill_names(prompt):
            stream_input["pinned_skills"] = pinned
        return await self._run(stream_input, on_message=on_message)

    async def resume(
        self,
        resume_payload: ResumePayload,
        *,
        on_message: MessageCallback | None = None,
    ) -> TurnRunResult:
        if self._trace is not None:
            for interrupt_id, payload in resume_payload.items():
                self._trace.append(
                    HITL_RESPONSE,
                    {"interrupt_id": interrupt_id, "payload": payload},
                )
        return await self._run(Command(resume=resume_payload), on_message=on_message)

    async def pending_interrupts(self) -> list[TurnInterrupt]:
        """Interrupts awaiting a decision in the persisted graph state, if any.

        A turn that pauses on an approval completes its task with the interrupt
        recorded in the checkpointer. Reading it back lets a fresh connection
        re-surface an approval that an earlier (dropped) connection left pending,
        instead of orphaning the paused turn. Returns ``[]`` when nothing is pending
        or the agent does not expose its state.
        """
        aget_state = getattr(self._agent, "aget_state", None)
        if aget_state is None:
            return []
        snapshot = await aget_state(self._config)
        raw = getattr(snapshot, "interrupts", None) or [
            interrupt
            for task in getattr(snapshot, "tasks", ()) or ()
            for interrupt in getattr(task, "interrupts", ()) or ()
        ]
        return _dedup_interrupts(raw)

    async def drop_interrupts(self) -> None:
        """End a turn that is paused on an approval, with the approval unanswered."""
        await self._agent.aupdate_state(self._config, None, as_node=END)

    async def messages(self) -> list[BaseMessage]:
        """The conversation as checkpointed, which is what a stopped turn leaves."""
        aget_state = getattr(self._agent, "aget_state", None)
        if aget_state is None:
            return []
        snapshot = await aget_state(self._config)
        return list((getattr(snapshot, "values", None) or {}).get("messages") or [])

    async def add_user_action(self, content: str) -> None:
        """Append a user-side action to the checkpointed conversation.

        Some UI actions change the shared runtime outside a normal agent turn
        (for example, replaying a plot's recorded Julia code). Recording the
        action as a human message lets the next turn reason from what actually
        happened without asking the model to answer the action itself. The
        trace marks it a ``note``: the user did not write it, so a reopened
        chat does not show it as theirs.
        """
        update_state = getattr(self._agent, "aupdate_state", None)
        if update_state is None:
            raise RuntimeError("the agent does not support checkpoint updates")
        await update_state(self._config, {"messages": [HumanMessage(content=content)]})
        if self._trace is not None:
            self._trace.append(MESSAGE_USER, {"content": content, "note": True})

    async def _run(
        self,
        stream_input: dict[str, Any] | Command,
        *,
        on_message: MessageCallback | None,
    ) -> TurnRunResult:
        notes = _ContextWatch(self._trace, on_message)
        run = await self._agent.astream_events(
            stream_input,
            config=self._config,
            version="v3",
        )

        # Drain the projection streams concurrently. Each owns its own
        # arrival-order iterator; ordering across projections is not strict,
        # but the TUI keys tool blocks by tool_call_id so that's fine.
        forward = notes.relay if on_message is not None else None
        await asyncio.gather(
            _drain_messages(run, forward),
            _drain_tool_calls(run, forward, self._trace),
        )
        await notes.surface()

        interrupts = await _collect_interrupts(run, self._trace)
        messages = await _final_messages(run)
        if not interrupts and ended_without_reply(messages):
            if self._trace is not None:
                self._trace.append(TURN_NO_REPLY, {})
            if on_message is not None:
                await _emit(on_message, TurnNote(text=NO_REPLY_NOTE))
        return TurnRunResult(messages=messages, interrupts=interrupts)


# ---------------------------------------------------------------------------
# Projection drains.


async def _drain_messages(run: Any, on_message: MessageCallback | None) -> None:
    """Stream text + reasoning + tool-call deltas from ``run.messages``.

    Each ``run.messages`` item is one node's message stream. Only the model
    node carries the assistant's visible turn; for every other stream (a
    message a middleware node wrote) we still drain the projections
    so the caller-driven pump advances, but emit nothing. See ``_MODEL_NODE``.
    """

    async for message_stream in run.messages:
        is_model = getattr(message_stream, "node", None) == _MODEL_NODE
        emit = on_message if is_model else None
        await asyncio.gather(
            _drain_text(message_stream, emit),
            _drain_reasoning(message_stream, emit),
            _drain_tool_call_chunks(message_stream, emit),
        )
        if on_message is not None and is_model:
            await _emit(on_message, TurnTextEnd())


async def _drain_text(message_stream: Any, on_message: MessageCallback | None) -> None:
    if on_message is None:
        async for _ in message_stream.text:
            pass
        return
    async for delta in message_stream.text:
        if delta:
            await _emit(on_message, TurnTextDelta(text=str(delta)))


async def _drain_reasoning(message_stream: Any, on_message: MessageCallback | None) -> None:
    if on_message is None:
        async for _ in message_stream.reasoning:
            pass
        return
    async for delta in message_stream.reasoning:
        if delta:
            await _emit(on_message, TurnReasoningDelta(text=delta))


async def _drain_tool_call_chunks(message_stream: Any, on_message: MessageCallback | None) -> None:
    """Surface each tool call: ``composing`` at its first chunk, ``requested``
    with its arguments once it is whole.

    The tool-call projection is both async-iterable (partial chunks) and
    awaitable (the finalized list); the iterator has to be exhausted before the
    awaitable resolves.
    """

    composing: set[str] = set()
    try:
        async for chunk in message_stream.tool_calls:
            # Name the call as soon as the model starts writing it: one with long
            # arguments (a file's contents) takes a while to arrive in full.
            call_id = chunk.get("id") if isinstance(chunk, dict) else None
            name = chunk.get("name") if isinstance(chunk, dict) else None
            if on_message is None or not call_id or not name or call_id in composing:
                continue
            composing.add(call_id)
            await _emit(
                on_message,
                TurnToolEvent(event="composing", tool_name=name, tool_call_id=str(call_id)),
            )
        finalized = await message_stream.tool_calls
    except (TypeError, AttributeError):
        return

    if on_message is None:
        return

    seen: set[str] = set()
    for call in finalized or ():
        tool_id = str(call.get("id") or "")
        if not tool_id or tool_id in seen:
            continue
        name = call.get("name")
        if not isinstance(name, str) or not name:
            continue
        seen.add(tool_id)
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        await _emit(
            on_message,
            TurnToolEvent(
                event="requested",
                tool_name=name,
                tool_call_id=tool_id,
                args=args,
            ),
        )


async def _drain_tool_calls(
    run: Any, on_message: MessageCallback | None, trace: TraceLog | None = None
) -> None:
    """Stream ``tool-started`` / ``tool-finished`` / ``tool-error`` lifecycle."""

    results = _ResultStatus(trace)
    async for call in run.tool_calls:
        tool_name = getattr(call, "tool_name", None) or "tool"
        tool_call_id = getattr(call, "tool_call_id", None)
        args = getattr(call, "input", None)
        args_dict = args if isinstance(args, dict) else None

        if on_message is not None:
            await _emit(
                on_message,
                TurnToolEvent(
                    event="started",
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    args=args_dict,
                ),
            )

        # Stream partial tool output when the graph exposes output deltas.
        try:
            async for delta in call.output_deltas:
                if on_message is not None and delta:
                    await _emit(
                        on_message,
                        TurnToolEvent(
                            event="delta",
                            tool_name=tool_name,
                            tool_call_id=tool_call_id,
                            content=str(delta),
                        ),
                    )
        except (TypeError, AttributeError):
            pass

        if on_message is None:
            continue
        # A tool paused by an interrupt ends the run with neither output nor
        # error; it finishes when the run resumes, so it isn't finished now.
        if call.error is None and call.output is None:
            continue
        if call.error is not None:
            if _should_skip_tool_error(call.error):
                continue
            await _emit(
                on_message,
                TurnToolEvent(
                    event="error",
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    content=_stringify_tool_output(call.error),
                ),
            )
        else:
            failed = await results.failed(tool_call_id)
            await _emit(
                on_message,
                TurnToolEvent(
                    event="error" if failed else "finished",
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    content=_stringify_tool_output(call.output),
                ),
            )


class _ResultStatus:
    """Whether a tool that returned says it failed, in its result's status.

    The stream hands over a result's text without its status. The trace has the
    whole result, written once the tool's middleware has run, which can be a
    little after the stream reports the end. The recorder writes a call before
    it runs, so a call on the trace waits for its result, up to ``RESULT_WAIT``
    seconds; one not on it (nothing records this run) has none coming. Each
    event is read once, from where the run began (calls made together run
    together, so a later call's result can be on the trace before this loop
    reaches it).
    """

    def __init__(self, trace: TraceLog | None) -> None:
        self._trace = trace
        self._mark = trace.max_id() if trace is not None else 0
        self._called: set[str] = set()
        self._seen: dict[str, bool] = {}

    async def failed(self, tool_call_id: str | None) -> bool:
        if self._trace is None or tool_call_id is None:
            return False
        cid = str(tool_call_id)
        deadline = asyncio.get_running_loop().time() + RESULT_WAIT
        while True:
            for event in self._trace.events_after(self._mark, kinds=(TOOL_CALL, TOOL_RESULT)):
                self._mark = event.id
                if event.kind == TOOL_CALL:
                    self._called.add(str(event.payload.get("id")))
                else:
                    failed = event.payload.get("status") == "error"
                    self._seen[str(event.payload.get("tool_call_id"))] = failed
            if cid in self._seen:
                self._called.discard(cid)
                return self._seen.pop(cid)
            if cid not in self._called or asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.005)


# How long a finished call's event waits for its result on the trace. The result
# lands in milliseconds unless the machine is busy (a simulation on every core),
# and a call the trace recorded always gets one, so this only bounds the wait.
RESULT_WAIT = 5.0


async def _collect_interrupts(run: Any, trace: TraceLog | None) -> list[TurnInterrupt]:
    """Read ``run.interrupts`` after the stream drains."""

    raw = await _maybe_await(getattr(run, "interrupts", []))
    interrupts = _dedup_interrupts(raw or ())
    if trace is not None:
        for interrupt in interrupts:
            trace.append(
                HITL_REQUEST,
                {"interrupt_id": interrupt.interrupt_id, "value": interrupt.value},
            )
    return interrupts


def _dedup_interrupts(raw: Any) -> list[TurnInterrupt]:
    """Unique ``TurnInterrupt``s (by id) from raw langgraph interrupt objects."""

    interrupts: list[TurnInterrupt] = []
    seen: set[str] = set()
    for itp in raw:
        interrupt_id = str(getattr(itp, "id", "") or "")
        if not interrupt_id or interrupt_id in seen:
            continue
        seen.add(interrupt_id)
        interrupts.append(
            TurnInterrupt(interrupt_id=interrupt_id, value=getattr(itp, "value", None))
        )
    return interrupts


async def _final_messages(run: Any) -> list[BaseMessage]:
    output = await _maybe_await(getattr(run, "output", None))
    if isinstance(output, dict):
        items = output.get("messages") or []
        return [m for m in items if isinstance(m, BaseMessage)]
    return []


# ---------------------------------------------------------------------------
# Shared views over a turn's final messages (used by every interface).


def final_assistant_text(messages: list[Any]) -> str:
    """Text of the turn's last *assistant* message (``""`` when there is none).

    Picks the last ``AIMessage``, not just the last message: a turn can end
    with a ``ToolMessage`` (e.g. a respond decision injects a synthetic one),
    and surfacing its content as prose would leak raw tool output.
    """

    last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    if last_ai is None:
        return ""
    content = getattr(last_ai, "content", "")
    if isinstance(content, str):
        return content
    return content_to_str(content)


def ended_without_reply(messages: list[Any]) -> bool:
    """Whether the turn ended on an assistant reply with no text and no tool call.

    A model can end on reasoning alone, or on tool calls that could not be parsed,
    after the recovery middleware's retries have run out. The user would then see
    the agent stop with nothing to say why, so every front end notes it.
    """

    last = messages[-1] if messages else None
    if not isinstance(last, AIMessage) or last.tool_calls:
        return False
    return not final_assistant_text([last]).strip()


# ---------------------------------------------------------------------------
# Misc helpers.


async def _maybe_await(value: Any) -> Any:
    if callable(value):
        value = value()
    if inspect.isawaitable(value):
        return await value
    return value


def _stringify_tool_output(value: Any) -> str:
    return normalize_tool_output(value)


def _should_skip_tool_error(value: Any) -> bool:
    return is_interrupt_payload(_stringify_tool_output(value))


class _ContextWatch:
    """Tell the front end when the context changed during a turn.

    A model call's compaction and usage are both recorded once the call is done.
    The watch reads new events from the trace when the next tool starts and once
    more when the turn ends, and passes each on ahead of the event that revealed
    it: a ``TurnCompaction`` when the conversation was compacted, a ``TurnUsage``
    when a call measured it.
    """

    def __init__(self, trace: TraceLog | None, on_message: MessageCallback | None) -> None:
        self._trace = trace
        self._on_message = on_message
        self._mark = trace.max_id() if trace is not None else 0

    async def surface(self) -> None:
        if self._trace is None or self._on_message is None:
            return
        from makker.agent.summarization import COMPACTION_NOTE

        usage = None
        for event in self._trace.events_after(self._mark, kinds=(CONTEXT_COMPACTION, MODEL_USAGE)):
            self._mark = event.id
            if event.kind == MODEL_USAGE:
                usage = event.payload  # only the newest matters
            else:
                note = TurnCompaction(text=COMPACTION_NOTE, payload=event.payload)
                await _emit(self._on_message, note)
        if usage is not None:
            await _emit(self._on_message, TurnUsage(payload=usage))

    async def relay(self, message: Any) -> None:
        if isinstance(message, TurnToolEvent) and message.event == "started":
            await self.surface()
        if self._on_message is not None:
            await _emit(self._on_message, message)


async def _emit(callback: MessageCallback, message: Any) -> None:
    result = callback(message)
    if inspect.isawaitable(result):
        await result
