"""Turn runner for streaming agent messages and HITL interrupts.

Reads the graph's stream (``astream``) as one ordered sequence and turns each part
into the ``Turn*`` events every front end renders (``_TurnReader``). Owns the trace
contract for user messages and HITL requests/responses so call sites don't have
to remember.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Container, Iterator
from contextlib import aclosing, suppress
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.constants import END
from langgraph.types import Command

from makker.agent.ask import ASK_USER
from makker.agent.recovery import is_nudge
from makker.agent.skills import pinned_skill_names
from makker.trace import Event, TraceLog
from makker.trace.messages import content_to_str
from makker.trace.schema import (
    COMPACTION_NOTE,
    CONTEXT_COMPACTION,
    HITL_REQUEST,
    HITL_RESPONSE,
    MESSAGE_USER,
    MODEL_USAGE,
    NO_REPLY_NOTE,
    TOOL_CALL,
    TURN_NO_REPLY,
    tool_call_payload,
)
from makker.trace.subagents import task_of, tasks_under_way, unwrapped

MessageCallback = Callable[[Any], Awaitable[None] | None]
ResumePayload = dict[str, dict[str, list[dict[str, str]]]]

# langchain's ``create_agent`` (which deepagents builds on) runs the model in a
# graph node named ``"model"``, and middleware hooks in ``"{name}.before_model"`` /
# ``".after_model"``. The stream also carries tool results and whole messages that
# other nodes write. Only the model node's messages are the assistant's visible
# turn, so we render text and reasoning from that node alone.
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
    """What happened to one tool call: ``composing`` when the model starts writing
    it and ``requested`` once it is whole, then ``started``, ``delta`` for live
    output, and ``finished`` or ``error`` (see ``agent/tool_events.py``)."""

    event: str
    tool_name: str
    tool_call_id: str | None = None
    args: dict[str, Any] | None = None
    content: str = ""


@dataclass(frozen=True)
class TurnSubagentEvent:
    """A subagent said something, made a call, or got its result.

    ``task`` is the id of the ``task`` call it works for, and ``event`` the trace
    event, as the agent's own would be.
    """

    task: str
    event: Event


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
    """Run one agent turn over the graph's stream."""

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

        One answered inside a subagent stays in that state until the subagent ends,
        also when the turn was stopped before it did: the trace says it was answered.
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
        pending = _dedup_interrupts(raw)
        if not pending or self._trace is None:
            return pending
        answered = {e.payload.get("interrupt_id") for e in self._trace.events_of(HITL_RESPONSE)}
        return [i for i in pending if i.interrupt_id not in answered]

    async def drop_interrupts(self) -> None:
        """End a turn that is paused on an approval or a question, with it unanswered."""
        pending = await self.pending_interrupts()
        last = (await self.messages())[-1:] if pending else []
        await self._agent.aupdate_state(self._config, None, as_node=END)
        if self._trace is not None:
            # Else a subagent that asked would still be waiting, as the trace has it.
            stopped = {"decisions": [{"type": "stopped"}]}
            for interrupt in pending:
                self._trace.append(
                    HITL_RESPONSE, {"interrupt_id": interrupt.interrupt_id, "payload": stopped}
                )
            # A call is recorded when it runs, which these never will. What the user was
            # asked is part of the session all the same.
            for call in [c for m in last for c in getattr(m, "tool_calls", ())]:
                if call["name"] == ASK_USER:
                    self._trace.append(
                        TOOL_CALL,
                        tool_call_payload(id=call["id"], name=ASK_USER, args=call["args"]),
                    )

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

    async def _keep_finished_calls(self) -> None:
        """Keep the results of the calls that had finished when a turn was cut short.

        Calls made together are one step of the graph, and new input drops what an
        open step has done. An update as ``END`` closes the step with the results it
        has. The other calls are answered when the next turn starts
        (``PatchToolCallsMiddleware``).
        """
        # Whatever fails here must not hide what ended the turn.
        with suppress(Exception):
            snapshot = await self._agent.aget_state(self._config)
            if any(task.result for task in snapshot.tasks):
                await self._agent.aupdate_state(self._config, None, as_node=END)

    async def _run(
        self,
        stream_input: dict[str, Any] | Command,
        *,
        on_message: MessageCallback | None,
    ) -> TurnRunResult:
        notes = _ContextWatch(self._trace, on_message)
        # A subagent that goes on after an approval has started already.
        reader = _TurnReader(tasks_under_way(self._trace) if self._trace is not None else ())
        stream = self._agent.astream(
            stream_input,
            self._config,
            stream_mode=["messages", "custom", "values"],
            version="v2",
        )
        try:
            # Closed on the way out: a front end's callback that raises would otherwise
            # leave the graph, and the tool it is in, running on its own.
            async with aclosing(stream):
                async for part in stream:
                    for event in reader.read(part):
                        await notes.relay(event)
        except BaseException:
            await self._keep_finished_calls()
            raise
        await notes.surface()

        interrupts = _dedup_interrupts(reader.interrupts)
        if self._trace is not None:
            for interrupt in interrupts:
                self._trace.append(
                    HITL_REQUEST,
                    {"interrupt_id": interrupt.interrupt_id, "value": interrupt.value},
                )
        messages = reader.messages
        if not interrupts and ended_without_reply(messages):
            if self._trace is not None:
                self._trace.append(TURN_NO_REPLY, {})
            if on_message is not None:
                await _emit(on_message, TurnNote(text=NO_REPLY_NOTE))
        return TurnRunResult(messages=messages, interrupts=interrupts)


# ---------------------------------------------------------------------------
# From the graph's stream to the turn's events.


class _TurnReader:
    """Reads the graph's stream, part by part, as the turn's events.

    The one place that knows what the graph streams: ``messages`` parts carry the
    model's reply as it is written, ``custom`` parts the tool calls as they run
    (``ToolEvents``), what subagents do (``SubagentRecorder``), the end of a reply
    that broke off (``Replies``) and what the user is told meanwhile
    (``RateLimitRetryMiddleware``), and ``values`` parts the conversation so far and any
    approval the turn waits for.
    """

    def __init__(self, started: Container[str | None] = ()) -> None:
        self._started = started  # the calls whose start was told in an earlier run
        self.messages: list[BaseMessage] = []
        self.interrupts: list[Any] = []
        self._replying = False  # a reply has begun and is not in the conversation yet
        self._composing: set[str] = set()  # the calls it has named so far

    def read(self, part: dict[str, Any]) -> Iterator[Any]:
        data = part["data"]
        if part["type"] == "messages":
            message, metadata = data
            if metadata.get("langgraph_node") == _MODEL_NODE and isinstance(message, AIMessage):
                yield from self._reply(message)
        elif part["type"] == "custom":
            if isinstance(data, TurnToolEvent):
                if data.event != "started" or data.tool_call_id not in self._started:
                    yield data
            elif isinstance(data, Event):
                yield TurnSubagentEvent(str(task_of(data)), unwrapped(data))
            elif isinstance(data, TurnTextEnd) and self._replying:
                yield from self._reply_ends()
            elif isinstance(data, TurnNote):
                yield data
        elif part["type"] == "values":
            self.messages = [m for m in data.get("messages") or () if isinstance(m, BaseMessage)]
            self.interrupts.extend(part.get("interrupts") or ())
            if self._replying:
                yield from self._calls_requested()
                yield from self._reply_ends()

    def _reply(self, message: AIMessage) -> Iterator[Any]:
        """The model's reply: a chunk of it, or all of it from a model that does not stream."""
        self._replying = True
        for block in message.content_blocks:
            if block["type"] == "text" and block.get("text"):
                yield TurnTextDelta(text=block["text"])
            elif block["type"] == "reasoning" and block.get("reasoning"):
                yield TurnReasoningDelta(text=block["reasoning"])
        for call in getattr(message, "tool_call_chunks", ()):
            # Name the call as soon as the model starts writing it: one with long
            # arguments (a file's contents) takes a while to arrive in full.
            call_id, name = call.get("id"), call.get("name")
            if call_id and name and call_id not in self._composing:
                self._composing.add(call_id)
                yield TurnToolEvent("composing", name, call_id)

    def _calls_requested(self) -> Iterator[Any]:
        """The calls as the conversation has them, rather than put together from
        chunks: a reply that broke off and was tried again has chunks of both."""
        last = self.messages[-1] if self.messages else None
        for call in last.tool_calls if isinstance(last, AIMessage) else ():
            if call["id"] and call["name"]:
                yield TurnToolEvent("requested", call["name"], call["id"], call["args"])

    def _reply_ends(self) -> Iterator[Any]:
        self._replying = False
        self._composing.clear()
        yield TurnTextEnd()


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


# ---------------------------------------------------------------------------
# Shared views over a turn's final messages (used by every interface).


def final_assistant_text(messages: list[Any]) -> str:
    """Text of the turn's last *assistant* reply (``""`` when there is none).

    Picks the last ``AIMessage``, not just the last message: a turn can end
    with a ``ToolMessage`` (e.g. a respond decision injects a synthetic one),
    and surfacing its content as prose would leak raw tool output. A reply cut
    off at the output limit went on in a message of its own (``recovery.py``),
    so it is read with the parts before it.
    """

    rest = list(messages)
    while rest and not isinstance(rest[-1], AIMessage):
        rest.pop()
    parts: list[str] = []
    while rest and isinstance(rest[-1], AIMessage):
        parts.insert(0, content_to_str(rest.pop().content))
        if not rest or not is_nudge(rest.pop()):
            break
    return "".join(parts)


def ended_without_reply(messages: list[Any]) -> bool:
    """Whether the turn ended on an assistant reply that neither answers nor calls a tool.

    A model can end on reasoning alone, or on tool calls that could not be parsed
    (whatever it wrote beside them), after the recovery middleware's retries have
    run out. The user would then see the agent stop with nothing to say why, so
    every front end notes it.
    """

    last = messages[-1] if messages else None
    if not isinstance(last, AIMessage) or last.tool_calls:
        return False
    if last.invalid_tool_calls:
        return True
    return not final_assistant_text([last]).strip()


# ---------------------------------------------------------------------------
# Misc helpers.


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
