"""Tests for the turn runner and HITL trace recording."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Annotated, Any

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, interrupt

from makker.agent.tool_events import ToolEvents
from makker.agent.tools import live_output_writer
from makker.agent.turns import (
    TurnReasoningDelta,
    TurnRunner,
    TurnTextDelta,
    TurnTextEnd,
    TurnToolEvent,
)
from makker.lab.fakes import (
    ScriptedAgent,
    interrupt_agent,
    make_scripted_model,
    message_part,
    scripted_final,
    tool_call_parts,
    tool_part,
    values_part,
)
from makker.trace import TraceLog
from makker.trace.recorder import TraceRecorder


async def _seen(*parts: dict[str, Any]) -> list[Any]:
    """The turn's events for these parts of a stream."""
    seen: list[Any] = []
    await TurnRunner(ScriptedAgent(parts), thread_id="t").run_prompt("hi", on_message=seen.append)
    return seen


def _call_chunk(call_id: str, args: str, *, name: str | None = None) -> dict[str, Any]:
    """Part of a call as a provider streams it: named, with its id, in its first chunk."""
    chunk = {"index": 0, "args": args, "name": name, "id": call_id if name else None}
    return message_part(AIMessageChunk(content="", tool_call_chunks=[chunk]))


def _calling(*calls: tuple[str, str, dict[str, Any]]) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"id": i, "name": n, "args": a} for i, n, a in calls])


async def test_a_reply_is_text_deltas_closed_by_an_end() -> None:
    whole = AIMessage(content="hello")
    assert await _seen(message_part(whole), values_part([whole])) == [
        TurnTextDelta("hello"),
        TurnTextEnd(),
    ]
    assert await _seen(
        message_part(AIMessageChunk(content="hel")),
        message_part(AIMessageChunk(content="lo", chunk_position="last")),
        values_part([whole]),
    ) == [TurnTextDelta("hel"), TurnTextDelta("lo"), TurnTextEnd()]


async def test_the_result_is_the_conversation_the_stream_ends_with() -> None:
    human, reply = HumanMessage(content="hi"), AIMessage(content="hello")
    agent = ScriptedAgent([values_part([human]), message_part(reply), values_part([human, reply])])
    result = await TurnRunner(agent, thread_id="t").run_prompt("hi")
    assert result.messages == [human, reply]
    assert result.interrupts == []


async def test_reasoning_and_calls_come_in_the_order_the_model_writes_them() -> None:
    """A call with long arguments takes a while to arrive whole, so a front end
    hears of it at its first chunk and gets the arguments once it is complete."""

    assert await _seen(
        message_part(AIMessageChunk(content=[{"type": "reasoning", "reasoning": "checking"}])),
        message_part(AIMessageChunk(content=[{"type": "text", "text": "hello"}])),
        _call_chunk("c0", "", name="run_julia"),
        _call_chunk("c0", '{"code": '),
        _call_chunk("c0", '"1"}'),
        _call_chunk("c1", "{}", name="ls"),
        values_part([_calling(("c0", "run_julia", {"code": "1"}), ("c1", "ls", {}))]),
    ) == [
        TurnReasoningDelta("checking"),
        TurnTextDelta("hello"),
        TurnToolEvent("composing", "run_julia", "c0"),
        TurnToolEvent("composing", "ls", "c1"),
        TurnToolEvent("requested", "run_julia", "c0", {"code": "1"}),
        TurnToolEvent("requested", "ls", "c1", {}),
        TurnTextEnd(),
    ]


async def test_a_reply_that_broke_off_leaves_no_call_behind() -> None:
    seen = await _seen(
        _call_chunk("a", '{"path": ', name="ls"),
        _call_chunk("b", '{"path": "/"}', name="ls"),  # the retry
        values_part([_calling(("b", "ls", {"path": "/"}))]),
    )
    assert [e for e in seen if isinstance(e, TurnToolEvent) and e.event == "requested"] == [
        TurnToolEvent("requested", "ls", "b", {"path": "/"})
    ]


async def test_a_resumed_turn_does_not_announce_its_calls_again() -> None:
    pending = _calling(("c0", "ls", {}))
    seen = await _seen(values_part([pending]), tool_part("started", "ls", "c0", {}))
    assert seen == [TurnToolEvent("started", "ls", "c0", {})]


async def test_turn_runner_adds_user_action_to_checkpoint_and_trace(tmp_path: Path) -> None:
    class UpdatingAgent:
        def __init__(self) -> None:
            self.updates: list[tuple[dict, dict]] = []

        async def aupdate_state(self, config: dict, update: dict) -> None:
            self.updates.append((config, update))

    agent = UpdatingAgent()
    log = TraceLog(tmp_path / "trace.sqlite")
    try:
        runner = TurnRunner(agent, thread_id="thread-1", trace=log)
        await runner.add_user_action("I replayed the plot.")

        config, update = agent.updates[0]
        assert config == {"configurable": {"thread_id": "thread-1"}}
        assert len(update["messages"]) == 1
        assert isinstance(update["messages"][0], HumanMessage)
        assert update["messages"][0].content == "I replayed the plot."
        [event] = list(log.iter_events())
        assert event.kind == "message_user"
        assert event.payload == {"content": "I replayed the plot.", "note": True}
    finally:
        log.close()


async def test_tool_result_does_not_leak_into_assistant_text() -> None:
    """A tool result reaches the UI only as a tool event, never as assistant
    prose, so file reads and skill and memory text don't get dumped."""

    tool_output = "---\nname: battmo-overview\ndescription: workflow\n---\nLOTS OF SKILL TEXT"
    agent = ScriptedAgent(
        tool_call_parts(
            tool_name="read_file",
            tool_call_id="call_read_1",
            args={"file_path": "/skills/shared/battmo-overview/SKILL.md"},
            output=tool_output,
            final_text="Read the overview skill; ready to proceed.",
        )
    )
    runner = TurnRunner(agent, thread_id="thread-1")
    seen: list[object] = []

    await runner.run_prompt("read the skill", on_message=lambda msg: seen.append(msg))

    streamed_text = "".join(m.text for m in seen if isinstance(m, TurnTextDelta) and m.text)
    assert streamed_text == "Read the overview skill; ready to proceed."
    assert tool_output not in streamed_text
    assert "SKILL TEXT" not in streamed_text

    # The result still reaches the UI as a tool event (the tool card), not prose.
    finished = [m for m in seen if isinstance(m, TurnToolEvent) and m.event == "finished"]
    assert any(tool_output in (e.content or "") for e in finished)


async def test_a_message_another_node_writes_is_not_prose() -> None:
    note = AIMessage(content="MIDDLEWARE NOTE")
    seen = await _seen(
        message_part(note, node="SomeMiddleware.before_model"),
        message_part(AIMessage(content="hello")),
    )
    assert [m.text for m in seen if isinstance(m, TurnTextDelta)] == ["hello"]


async def test_turn_runner_records_user_message_and_hitl_round_trip(
    tmp_path: Path,
) -> None:
    agent = interrupt_agent()
    log = TraceLog(tmp_path / "trace.sqlite")
    runner = TurnRunner(agent, thread_id="thread-1", trace=log)

    try:
        first = await runner.run_prompt("need approval")
        assert len(first.interrupts) == 1
        assert first.interrupts[0].interrupt_id == "interrupt-1"

        second = await runner.resume(
            {"interrupt-1": {"decisions": [{"type": "approve"}]}},
        )

        assert hasattr(agent.inputs[1], "resume")
        assert second.messages[-1].content == "approval handled"

        kinds = [event.kind for event in log.iter_events()]
        assert kinds == ["message_user", "hitl_request", "hitl_response"]
    finally:
        log.close()


# ---- tool calls, on the real graph ---------------------------------------------


@tool
async def slow() -> str:
    """Take a while, saying so."""
    say = live_output_writer()
    say("working\n")
    await asyncio.sleep(0.4)
    return "slow done"


@tool
async def broken() -> str:
    """Fail at once."""
    raise ValueError("no such well")


def _tool_runner(tmp_path: Path, tools: list[Any], *names: str) -> TurnRunner:
    """A turn in which the model calls these tools together, then answers."""
    calls = [{"id": name, "name": name, "args": {}} for name in names]
    trace = TraceLog(tmp_path / "trace.sqlite")
    agent = create_agent(
        make_scripted_model([AIMessage(content="", tool_calls=calls), scripted_final("done")]),
        tools=tools,
        middleware=[ToolEvents(), TraceRecorder(trace)],
        checkpointer=InMemorySaver(),
    )
    return TurnRunner(agent, thread_id="t", trace=trace)


async def test_a_call_ends_when_it_ends_not_after_the_calls_beside_it(tmp_path: Path) -> None:
    for i, names in enumerate((("slow", "broken"), ("broken", "slow"))):
        (tmp_path / str(i)).mkdir()
        runner = _tool_runner(tmp_path / str(i), [slow, broken], *names)
        at: dict[tuple[str, str], float] = {}
        texts: dict[tuple[str, str], str] = {}

        def note(message: Any, at=at, texts=texts) -> None:
            if isinstance(message, TurnToolEvent):
                at[message.tool_name, message.event] = time.monotonic()
                texts[message.tool_name, message.event] = message.content

        await runner.run_prompt("go", on_message=note)
        assert at["slow", "finished"] - at["broken", "error"] > 0.2
        assert at["slow", "finished"] - at["slow", "delta"] > 0.2  # live, not at the end
        assert texts["slow", "delta"] == "working\n"
        assert texts["slow", "finished"] == "slow done"
        assert "no such well" in texts["broken", "error"]


async def test_output_is_live_from_a_task_that_began_before_the_turn(tmp_path: Path) -> None:
    """As a REPL's is: its kernel starts behind the session, and one task of its own
    reads what every later call prints."""
    printed: asyncio.Queue[Any] = asyncio.Queue()

    async def reader() -> None:
        while True:
            say, line = await printed.get()
            say(line)

    @tool
    async def evaluate() -> str:
        """Print as it runs."""
        printed.put_nowait((live_output_writer(), "step 1\n"))
        await asyncio.sleep(0.05)
        return "done"

    reading = asyncio.create_task(reader())
    await asyncio.sleep(0)
    seen: list[Any] = []
    await _tool_runner(tmp_path, [evaluate], "evaluate").run_prompt("go", on_message=seen.append)
    assert not reading.done(), reading.exception()
    reading.cancel()
    events = [(m.event, m.content) for m in seen if isinstance(m, TurnToolEvent)]
    assert events[-3:] == [("started", ""), ("delta", "step 1\n"), ("finished", "done")]


@pytest.mark.parametrize("ending", ["cancelled", "front end raised"])
async def test_a_turn_that_is_cut_short_leaves_no_tool_running(tmp_path: Path, ending: str) -> None:
    ran: list[str] = []

    @tool
    async def endless() -> str:
        """Run until stopped."""
        ran.append("started")
        try:
            await asyncio.sleep(30)
        finally:
            ran.append("stopped")
        return ""

    running = asyncio.Event()

    async def front_end(message: Any) -> None:
        if isinstance(message, TurnToolEvent) and message.event == "started":
            while not ran:
                await asyncio.sleep(0.01)
            running.set()
            if ending == "front end raised":
                raise RuntimeError(ending)

    runner = _tool_runner(tmp_path, [endless], "endless")
    turn = asyncio.create_task(runner.run_prompt("go", on_message=front_end))
    await running.wait()
    if ending == "cancelled":
        turn.cancel()
    with pytest.raises(asyncio.CancelledError if ending == "cancelled" else RuntimeError):
        await turn
    assert ran == ["started", "stopped"]


async def test_a_stopped_turn_keeps_the_calls_that_had_finished(tmp_path: Path) -> None:
    """The next turn reads their results, whatever a tool returns, and hears that
    the call it stopped did not complete."""
    from makker.agent.builder import build_agent
    from makker.lab.fakes import FakeJulia
    from makker.plugins.base import Plugin
    from makker.session import Session

    picture = [
        {"type": "text", "text": "a plot"},
        {"type": "image", "base64": "iVBORw0KGgo=", "mime_type": "image/png"},
    ]
    todos = [{"content": "compare", "status": "pending"}]

    @tool
    async def endless() -> str:
        """Run until stopped."""
        await asyncio.sleep(30)
        return ""

    @tool
    async def draw() -> list[dict[str, str]]:
        """Return a picture."""
        return picture

    @tool
    async def plan(tool_call_id: Annotated[str, InjectedToolCallId]) -> Command:
        """Change the state besides replying."""
        reply = ToolMessage("planned", tool_call_id=tool_call_id)
        return Command(update={"todos": todos, "messages": [reply]})

    tools = [endless, draw, plan]
    calls = [{"id": t.name, "name": t.name, "args": {}} for t in tools]
    script = [AIMessage(content="", tool_calls=calls), scripted_final("done")]
    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    try:
        agent, _ = build_agent(
            session,
            model=make_scripted_model(script),
            checkpointer=InMemorySaver(),
            approval_mode="auto",
            plugins=[Plugin(name="p", tools=tuple(lambda _session, t=t: t for t in tools))],
        )
        runner = TurnRunner(agent, thread_id="t", trace=session.trace)
        turn = asyncio.create_task(runner.run_prompt("go"))
        async with asyncio.timeout(20):
            while sum(isinstance(m, ToolMessage) for m in await runner.messages()) < 2:
                await asyncio.sleep(0.01)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        await runner.add_user_action("a job ended")
        messages = (await runner.run_prompt("again")).messages
        state = await agent.aget_state({"configurable": {"thread_id": "t"}})
    finally:
        session.finalize()

    assert [m.type for m in messages] == ["human", "ai", *["tool"] * 3, "human", "human", "ai"]
    results = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
    assert "did not complete" in results["endless"].text
    assert results["draw"].content == picture
    assert results["plan"].content == "planned"
    assert state.values["todos"] == todos


async def test_a_tool_paused_by_an_interrupt_ends_when_the_turn_resumes(tmp_path: Path) -> None:
    @tool
    async def ask() -> str:
        """Ask first."""
        return f"told {interrupt('which one?')}"

    runner = _tool_runner(tmp_path, [ask], "ask")
    seen: list[Any] = []

    def ran() -> list[str]:
        events = [m.event for m in seen if isinstance(m, TurnToolEvent)]
        seen.clear()
        return [event for event in events if event != "requested"]

    paused = await runner.run_prompt("go", on_message=seen.append)
    (pending,) = paused.interrupts
    assert pending.value == "which one?"
    assert ran() == ["started"]

    resumed = await runner.resume({pending.interrupt_id: "that one"}, on_message=seen.append)
    assert ran() == ["started", "finished"]
    assert resumed.interrupts == []
    assert "told that one" in [m.content for m in resumed.messages]


async def test_a_tool_that_fails_without_raising_reaches_the_stream_as_an_error(
    tmp_path: Path,
) -> None:
    """The call's end carries its result's status: for a Julia error that follows
    printed output, a refused plot argument, a file that is not there, and calls
    made together."""
    from makker.agent.builder import build_agent
    from makker.julia.session import EvalResult
    from makker.lab import fakes
    from makker.session import Session

    def julia(code: str) -> EvalResult:
        if "boom" in code:
            return EvalResult(output="printed first", error="UndefVarError: `boom` not defined")
        return EvalResult(output="2")

    def calls(*specs: tuple[str, str, dict]) -> AIMessage:
        return AIMessage(
            content="", tool_calls=[{"id": i, "name": n, "args": a} for i, n, a in specs]
        )

    script = [
        calls(("ok", "run_julia", {"code": "1 + 1", "description": "Add two numbers"})),
        calls(
            ("gone", "read_file", {"file_path": "/nonexistent/x.jl"}),
            ("boom", "run_julia", {"code": "boom"}),
            ("fine", "run_julia", {"code": "2"}),
        ),
        calls(("plot", "plot_julia", {"code": "lines(1:3)", "size": [1]})),
        fakes.scripted_final("done"),
    ]
    session = Session.create(julia=fakes.FakeJulia(eval_handler=julia), state_root=tmp_path)
    seen: list[TurnToolEvent] = []
    try:
        agent, _ = build_agent(session, model=fakes.make_scripted_model(script))
        runner = TurnRunner(agent, thread_id="t", trace=session.trace)
        await runner.run_prompt(
            "go", on_message=lambda m: seen.append(m) if isinstance(m, TurnToolEvent) else None
        )
    finally:
        session.finalize()

    ended = {e.tool_call_id: e for e in seen if e.event in ("finished", "error")}
    assert {cid: e.event for cid, e in ended.items()} == {
        "ok": "finished",
        "gone": "error",
        "boom": "error",
        "fine": "finished",
        "plot": "error",
    }
    # The model still reads the reply as the tool wrote it.
    assert ended["boom"].content == "printed first\nERROR: UndefVarError: `boom` not defined"
    assert ended["plot"].content.startswith("ERROR: size must be")
