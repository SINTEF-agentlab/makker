"""Subagents: on in every session, recorded, followed live, and paused for approvals.

These drive the real agent graph, deepagents' ``task`` tool included, on a model
that answers by the conversation it is given, since the agent and its subagents
share one.
"""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver

from makker.agent import rate_limit
from makker.agent.approval import ApprovalPolicy, build_resume_payload
from makker.agent.builder import build_agent
from makker.agent.subagent_repls import SubagentRepls
from makker.agent.subagents import MAIN_AGENT_ONLY
from makker.agent.turns import TurnNote, TurnRunner, TurnSubagentEvent, TurnToolEvent
from makker.interfaces.server.replay import replay_events
from makker.interfaces.server.routes.jobs import _entry
from makker.jobs.manager import Jobs
from makker.julia.session import EvalResult
from makker.lab.fakes import FakeJulia
from makker.plugins.base import Plugin
from makker.python.repl import PythonRepl
from makker.session import Session
from makker.trace import schema
from makker.trace.subagents import by_task, with_subagents


class RoutedModel(BaseChatModel):
    """Answers with ``reply(task, results)``: the first message of the conversation
    it is called with, and the tool results that came back so far."""

    reply: Callable[[str, list[str]], AIMessage]
    offered: dict[str, set[str]]
    tools: frozenset[str] = frozenset()

    @property
    def _llm_type(self) -> str:
        return "routed"

    def bind_tools(self, tools: Any, **_kwargs: Any) -> Any:
        return self.model_copy(update={"tools": frozenset(tool.name for tool in tools)})

    def _generate(self, messages: Any, *_args: Any, **_kwargs: Any) -> ChatResult:
        task = next(m.text for m in messages if isinstance(m, HumanMessage))
        self.offered[task] = set(self.tools)
        results = [m.text for m in messages if isinstance(m, ToolMessage)]
        return ChatResult(generations=[ChatGeneration(message=self.reply(task, results))])


def call(cid: str, name: str, **args: Any) -> dict[str, Any]:
    return {"id": cid, "name": name, "args": args}


def calls(*tool_calls: dict[str, Any]) -> AIMessage:
    return AIMessage("", tool_calls=list(tool_calls))


def task(cid: str, description: str, kind: str = "general-purpose") -> dict[str, Any]:
    return call(cid, "task", description=description, subagent_type=kind)


@pytest.fixture
def session(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def julia(code: str) -> EvalResult:
        return EvalResult(output=f"ran {code}")

    made = Session.create(
        julia=FakeJulia(eval_handler=julia), state_root=tmp_path / "state", workspace=workspace
    )
    yield made
    made.finalize()


def make_runner(session: Session, reply: Any, **kwargs: Any) -> tuple[TurnRunner, RoutedModel]:
    model = RoutedModel(reply=reply, offered={})
    agent, _ = build_agent(session, model=model, checkpointer=InMemorySaver(), **kwargs)
    return TurnRunner(agent, thread_id="t", trace=session.trace), model


def two_at_once(asked: str, results: list[str]) -> AIMessage:
    """Two subagents, each with one call to Julia and a report."""
    if asked == "go":
        if not results:
            return calls(task("t1", "Alpha\nRun a."), task("t2", "Beta\nRun b."))
        return AIMessage(" and ".join(results))
    name = asked.partition("\n")[0]
    if not results:
        return calls(call(f"j-{name}", "run_julia", code=name.lower()))
    return AIMessage(f"{name} found: {results[0]}")


async def test_the_agent_hands_tasks_to_subagents_and_reads_their_reports(session) -> None:
    runner, model = make_runner(session, two_at_once)
    result = await runner.run_prompt("go")
    assert result.messages[-1].text == "Alpha found: ran alpha and Beta found: ran beta"

    # A subagent has the agent's tools, less those that are the agent's alone.
    agents, subagents = model.offered["go"], model.offered["Alpha\nRun a."]
    assert {"run_julia", "read_file", "execute"} <= subagents
    assert agents - subagents == (agents & MAIN_AGENT_ONLY) | {"task", "write_todos", "ask_user"}


async def test_what_a_subagent_does_is_recorded_with_its_call(session) -> None:
    runner, _ = make_runner(session, two_at_once)
    await runner.run_prompt("go")
    events = session.trace.iter_events()

    # The agent's own record holds its calls and nothing of the subagents'.
    own = [e.payload["name"] for e in events if e.kind == schema.TOOL_CALL]
    assert own == ["task", "task"]
    assert [e.payload["content"] for e in events if e.kind == schema.MESSAGE_ASSISTANT] == [
        "Alpha found: ran alpha and Beta found: ran beta"
    ]
    did = by_task(events)
    assert set(did) == {"t1", "t2"}
    assert [(e.kind, e.payload.get("name")) for e in did["t1"]] == [
        (schema.TOOL_CALL, "run_julia"),
        (schema.TOOL_RESULT, "run_julia"),
        (schema.MESSAGE_ASSISTANT, None),
    ]
    assert did["t2"][-1].payload == {"content": "Beta found: ran beta"}
    everything = [e.payload["name"] for e in with_subagents(events) if e.kind == schema.TOOL_CALL]
    assert sorted(everything) == ["run_julia", "run_julia", "task", "task"]


async def test_a_turn_tells_what_its_subagents_do_as_they_do_it(session) -> None:
    """Between a subagent's start and its end come its steps; one that ends first
    says so first."""

    async def slow(code: str) -> EvalResult:
        await asyncio.sleep(0.5 if code == "alpha" else 0)
        return EvalResult(output=f"ran {code}")

    session.julia = FakeJulia(eval_handler=slow, stream_chunks=["working\n"])
    runner, _ = make_runner(session, two_at_once)
    seen: list[tuple[str, str]] = []

    def note(message: Any) -> None:
        if isinstance(message, TurnSubagentEvent):
            seen.append((message.task, message.event.kind))
        elif isinstance(message, TurnToolEvent) and message.event not in ("composing", "requested"):
            seen.append((str(message.tool_call_id), message.event))

    await runner.run_prompt("go", on_message=note)
    steps = [schema.TOOL_CALL, schema.TOOL_RESULT, schema.MESSAGE_ASSISTANT]
    for cid in ("t1", "t2"):
        assert [what for who, what in seen if who == cid] == ["started", *steps, "finished"]
    assert seen.index(("t2", "started")) < seen.index(("t1", "finished"))


def writes_a_file(asked: str, results: list[str]) -> AIMessage:
    """A subagent that runs Julia, then writes a file, which needs approval."""
    if asked == "go":
        return AIMessage(results[0]) if results else calls(task("t1", "Save it\nWrite out.txt."))
    if not results:
        return calls(call("j", "run_julia", code="x"))
    if len(results) == 1:
        write = call("w", "write_file", file_path="out.txt", content="42")
        return AIMessage("It is 42, so I save that.", tool_calls=[write])
    return AIMessage(f"Reported: {results[-1]}")


async def test_an_approval_inside_a_subagent_pauses_the_turn_and_goes_on(session) -> None:
    runner, _ = make_runner(session, writes_a_file, approval_mode="ask")
    out = session.workspace / "out.txt"

    paused = await runner.run_prompt("go")
    (interrupt,) = paused.interrupts
    (action,) = interrupt.value["action_requests"]
    assert action["name"] == "write_file"
    assert action["description"] == 'Write a file. Asked by the subagent "Save it".'
    assert not out.exists()

    # A page that opens the chat now shows the subagent still at work, and why it asks.
    wires = replay_events(session.trace.iter_events(), session.session_id)
    assert [w["event"] for w in wires if w["type"] == "tool"] == ["requested"]
    said = [w["message"] for w in wires if w["type"] == "subagent"][-1]
    assert said == {"type": "assistant", "text": "It is 42, so I save that."}

    seen: list[Any] = []
    done = await runner.resume(
        build_resume_payload(paused.interrupts, {"type": "approve"}), on_message=seen.append
    )
    assert not done.interrupts
    assert out.read_text() == "42"
    # It went on from where it was: nothing it had done was done or recorded twice.
    events = session.trace.iter_events()
    names = [e.payload["name"] for e in with_subagents(events) if e.kind == schema.TOOL_CALL]
    assert names == ["task", "run_julia", "write_file"]
    relayed = [e.event for e in seen if isinstance(e, TurnSubagentEvent)]
    assert [e.payload.get("name") for e in relayed if e.kind == schema.TOOL_CALL] == ["write_file"]


async def test_a_declined_call_goes_back_to_the_subagent(session) -> None:
    runner, _ = make_runner(session, writes_a_file, approval_mode="ask")
    paused = await runner.run_prompt("go")
    decision = {"type": "reject", "message": "Not there."}
    done = await runner.resume(build_resume_payload(paused.interrupts, decision))
    assert not (session.workspace / "out.txt").exists()
    assert "Not there." in done.messages[-1].text


async def test_a_subagent_that_fails_is_reported_and_the_turn_goes_on(session) -> None:
    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked != "go":
            raise ValueError("the model broke")
        return AIMessage(f"Got: {results[0]}") if results else calls(task("t1", "Alpha"))

    runner, _ = make_runner(session, reply)
    seen: list[Any] = []
    result = await runner.run_prompt("go", on_message=seen.append)
    assert "the model broke" in result.messages[-1].text
    ended = [e for e in seen if isinstance(e, TurnToolEvent) and e.event in ("finished", "error")]
    assert [e.event for e in ended] == ["error"]


async def test_a_subagent_waits_out_a_rate_limit_and_reports_whole(session, monkeypatch) -> None:
    """The user hears of the wait, and the agent never gets the end of a cut-off report."""
    monkeypatch.setattr(rate_limit, "_WAITS", (0.0,))
    refused = RuntimeError("too many requests")
    refused.status_code = 429
    replies = iter(
        [
            refused,
            AIMessage("The report beg", response_metadata={"finish_reason": "length"}),
            AIMessage("The report"),
        ]
    )

    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "go":
            return AIMessage(results[0]) if results else calls(task("t1", "Look"))
        said = next(replies)
        if isinstance(said, Exception):
            raise said
        return said

    runner, _ = make_runner(session, reply)
    notes: list[str] = []

    def note(message: Any) -> None:
        if isinstance(message, TurnNote):
            notes.append(message.text)

    result = await runner.run_prompt("go", on_message=note)
    assert notes == ["The provider's rate limit is reached. Trying again in 0 s."]
    assert result.messages[-1].text == "The report"


async def test_stopping_the_turn_stops_its_subagents(session) -> None:
    started = asyncio.Event()

    async def forever(_code: str) -> EvalResult:
        started.set()
        await asyncio.sleep(60)
        return EvalResult(output="never")

    session.julia = FakeJulia(eval_handler=forever)
    runner, _ = make_runner(session, two_at_once)
    turn = asyncio.create_task(runner.run_prompt("go", on_message=lambda _m: None))
    await asyncio.wait_for(started.wait(), 20)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    # Reopened, they and their steps read as stopped, not as done or running.
    wires = replay_events(session.trace.iter_events(), session.session_id)
    ends = [w["event"] for w in wires if w["type"] == "tool" and w["event"] != "requested"]
    assert ends == ["stopped", "stopped"]
    inner = [w["message"]["event"] for w in wires if w["type"] == "subagent"]
    assert set(inner) == {"requested", "stopped"}


async def test_an_answered_approval_does_not_wait_again_after_a_stop(session) -> None:
    """The ``task`` call it paused has not ended, so the checkpoint still holds it."""
    writing = asyncio.Event()

    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked != "go":
            return writes_a_file(asked, results)
        return AIMessage("Hello") if results else calls(task("t1", "Save it"))

    async def slow(code: str) -> EvalResult:
        if code == "after":
            writing.set()
            await asyncio.sleep(60)
        return EvalResult(output="42")

    def then_runs_on(asked: str, results: list[str]) -> AIMessage:
        if asked != "go" and len(results) == 2:
            return calls(call("j2", "run_julia", code="after"))
        return reply(asked, results)

    session.julia = FakeJulia(eval_handler=slow)
    runner, _ = make_runner(session, then_runs_on, approval_mode="ask")
    paused = await runner.run_prompt("go")
    assert [i.interrupt_id for i in await runner.pending_interrupts()] == [
        i.interrupt_id for i in paused.interrupts
    ]
    turn = asyncio.create_task(
        runner.resume(build_resume_payload(paused.interrupts, {"type": "approve"}))
    )
    await asyncio.wait_for(writing.wait(), 20)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert await runner.pending_interrupts() == []
    # And the chat goes on.
    result = await runner.run_prompt("Still there?")
    assert result.messages[-1].text == "Hello"


async def test_a_turn_stopped_at_a_subagents_card_is_over(session) -> None:
    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "Write it.":
            return calls(call("w1", "write_file", file_path="a.txt", content="x"))
        return AIMessage("all right") if results else calls(task("t1", "Write it."))

    runner, _ = make_runner(session, reply, approval_mode="ask")
    assert (await runner.run_prompt("go")).interrupts
    await runner.drop_interrupts()
    assert await runner.pending_interrupts() == []

    # A page that opens the chat now shows the subagent as stopped, not as waiting.
    (*_, last) = replay_events(session.trace.iter_events(), session.session_id)
    assert (last["tool_call_id"], last["event"]) == ("t1", "stopped")

    done = await runner.run_prompt("never mind")
    assert (done.interrupts, done.messages[-1].text) == ([], "all right")


async def test_a_message_waits_until_the_subagents_have_ended(session) -> None:
    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "Alpha\nRun a." and not results:
            session.queue.add("in metres")
        return two_at_once(asked, results)

    runner, _ = make_runner(session, reply)
    messages = (await runner.run_prompt("go")).messages
    assert [m.type for m in messages] == ["human", "ai", "tool", "tool", "human", "ai"]
    assert messages[-2].text.startswith("in metres")
    said = [e.payload for e in session.trace.events_of(schema.MESSAGE_USER)]
    assert said == [{"content": "go"}, {"content": "in metres", "joined": True}]


async def test_the_agent_hears_once_of_what_a_subagent_left_running(session) -> None:
    """Stopped, it reports nothing, and the agent would start the same run again."""
    release = asyncio.Event()

    async def simulate(*_args: Any, **_kwargs: Any) -> EvalResult:
        await release.wait()
        return EvalResult(output="done")

    session.julia.eval = simulate
    jobs = session.jobs = Jobs(session.workspace, session_id="s", eval_wait=0.05)
    runner, _ = make_runner(session, two_at_once)
    try:
        await runner.run_prompt("go")
        note = jobs.news_note()
        assert note is not None and "eval-1  running" in note and "eval-2  running" in note
        assert jobs.news_note() is None
    finally:
        release.set()
        await jobs.aclose()


async def test_a_plugins_subagent_works_with_the_sessions_tools(session) -> None:
    """A plugin says what its subagent is for; the rest it gets as the stock one does."""
    spec = {"name": "reviewer", "description": "Reviews.", "system_prompt": "You review."}
    plugin = Plugin(name="review", subagents=(lambda _s: spec,))

    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "go":
            return AIMessage(results[0]) if results else calls(task("t1", "Look", "reviewer"))
        return AIMessage("Fine") if results else calls(call("j", "run_julia", code="y"))

    runner, model = make_runner(session, reply, plugins=[plugin])
    result = await runner.run_prompt("go")
    assert result.messages[-1].text == "Fine"
    assert "run_julia" in model.offered["Look"]
    assert not model.offered["Look"] & MAIN_AGENT_ONLY
    assert [e.kind for e in by_task(session.trace.iter_events())["t1"]] == [
        schema.TOOL_CALL,
        schema.TOOL_RESULT,
        schema.MESSAGE_ASSISTANT,
    ]


def numbered(name: str, **args: dict[str, Any]) -> Any:
    """Two subagents in one reply, on a model that numbers each conversation's calls
    from 0: both call ``name`` with the same id, each with the arguments under its
    task's name."""

    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "go":
            return AIMessage("ok") if results else calls(*(task(f"t-{t}", t) for t in args))
        if results:
            return AIMessage(results[-1])
        return calls(call(f"functions.{name}:0", name, **args[asked]))

    return reply


async def test_an_approval_not_needed_for_one_call_is_not_passed_to_another(session) -> None:
    outside = session.workspace.parent / "outside.txt"
    writes = numbered(
        "write_file",
        inside={"file_path": "in.txt", "content": "1"},
        outside={"file_path": str(outside), "content": "1"},
    )
    policy = ApprovalPolicy("workspace", workspace=session.workspace)
    runner, _ = make_runner(session, writes, approval_mode=policy)
    paused = await runner.run_prompt("go")
    asked = [i.value["action_requests"][0]["args"]["file_path"] for i in paused.interrupts]
    assert asked == [str(outside)]
    assert (session.workspace / "in.txt").exists() and not outside.exists()


async def test_each_subagent_finds_its_own_large_result(session) -> None:
    session.julia = FakeJulia(eval_handler=lambda code: EvalResult(output=f"{code}\n" * 100_000))
    runner, _ = make_runner(session, numbered("run_julia", a={"code": "one"}, b={"code": "two"}))
    await runner.run_prompt("go")
    for name, code in (("t-a", "one"), ("t-b", "two")):
        report = by_task(session.trace.iter_events())[name][-1].payload["content"]
        [path] = re.findall(r"at this path: (\S+)", report)
        assert Path(path).read_text().startswith(code)


async def test_a_picture_is_recorded_with_the_subagent_that_made_it(session) -> None:
    for name in ("a", "b"):
        (session.workspace / f"{name}.svg").write_text("<svg/>")
    shows = numbered("show", a={"path": "a.svg"}, b={"path": "b.svg"})
    runner, _ = make_runner(session, shows)
    await runner.run_prompt("go")
    shown = [e.payload for e in session.trace.events_of(schema.ARTIFACT)]
    assert {(p["task"], Path(p["linked_from"]).name) for p in shown} == {
        ("t-a", "a.svg"),
        ("t-b", "b.svg"),
    }
    assert {p["tool_call_id"] for p in shown} == {"functions.show:0"}


def test_a_stopped_call_is_not_ended_by_anothers_result(session) -> None:
    def did(task_id: str, kind: str, payload: dict[str, Any]) -> None:
        event = schema.subagent_payload(task=task_id, kind=kind, payload=payload)
        session.trace.append(schema.SUBAGENT, event)

    for name in ("t1", "t2"):
        did(name, schema.TOOL_CALL, {"id": "read_file:0", "name": "read_file", "args": {}})
    did("t1", schema.TOOL_RESULT, {"tool_call_id": "read_file:0", "name": "read_file"})
    wires = replay_events(session.trace.iter_events(), session.session_id)
    ends = [(w["task"], w["message"]["event"]) for w in wires if w["type"] == "subagent"]
    assert ends == [
        ("t1", "requested"),
        ("t2", "requested"),
        ("t2", "stopped"),
        ("t1", "finished"),
    ]


def test_a_forked_subagent_is_refused(session) -> None:
    spec = {"name": "aside", "description": "Goes on.", "system_prompt": "", "mode": "fork"}
    plugin = Plugin(name="aside", subagents=(lambda _s: spec,))
    with pytest.raises(ValueError, match="'aside' has mode 'fork'"):
        make_runner(session, two_at_once, plugins=[plugin])


def _this_python(_workspace: Path) -> tuple[Path, None]:
    return Path(sys.executable), None


@pytest.fixture
async def own(session, tmp_path):
    """A session whose subagents have their own REPLs, real Python processes. The
    REPLs made, by task."""
    made: dict[str, PythonRepl] = {}

    def make(_language: str, name: str) -> PythonRepl:
        figures = tmp_path / "figures" / name
        made[name] = PythonRepl(session.workspace, prepare=_this_python, figures_dir=figures)
        return made[name]

    session.python = PythonRepl(session.workspace, prepare=_this_python)
    session.jobs = Jobs(session.workspace, session_id="s", eval_wait=20)
    session.subagent_repls = SubagentRepls(make, jobs=session.jobs)
    yield made
    await session.jobs.aclose()
    await session.subagent_repls.aclose()
    await session.python.aclose()


async def _ended(repl: PythonRepl) -> None:
    async with asyncio.timeout(20):
        while repl.kernel is not None:
            await asyncio.sleep(0.02)


def python(cid: str, code: str) -> AIMessage:
    return calls(call(cid, "run_python", code=code))


async def test_subagents_run_code_at_once_and_keep_their_variables_apart(session, own) -> None:
    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked != "go":
            if results:
                return AIMessage(results[0])
            # Each waits for the other to have begun, so both must run at once.
            other = {"one": "two", "two": "one"}[asked]
            return python(
                "p",
                f"import os, time\nx = '{asked}'\nopen(x, 'w').close()\n"
                f"while not os.path.exists('{other}'): time.sleep(0.01)\nx",
            )
        return {
            0: python("p1", "x = 'the agent'"),
            1: calls(task("t1", "one"), task("t2", "two")),
            3: python("p2", "x"),
        }.get(len(results), AIMessage("done"))

    runner, _ = make_runner(session, reply)
    messages = (await runner.run_prompt("go")).messages
    said = [m.text for m in messages if isinstance(m, ToolMessage)]
    assert said[1:] == ["'one'", "'two'", "'the agent'"]
    # Theirs end with them, the agent's goes on.
    assert set(own) == {"t1", "t2"}
    for repl in own.values():
        await _ended(repl)
    assert session.python.kernel is not None


def asks_midway(asked: str, results: list[str]) -> AIMessage:
    """A subagent that writes a file, which needs approval, between two calls."""
    if asked != "Work":
        return AIMessage("all right") if results else calls(task("t1", "Work"))
    if not results:
        return python("p1", "x = 6")
    if len(results) == 1:
        return calls(call("w", "write_file", file_path="out.txt", content="42"))
    return python("p2", "x * 7") if len(results) == 2 else AIMessage(results[-1])


async def test_a_subagent_has_its_variables_still_after_an_approval(session, own) -> None:
    runner, _ = make_runner(session, asks_midway, approval_mode="ask")
    paused = await runner.run_prompt("go")
    result = await runner.resume(build_resume_payload(paused.interrupts, {"type": "approve"}))
    assert [m.text for m in result.messages if isinstance(m, ToolMessage)] == ["42"]
    await _ended(own["t1"])


async def test_an_approval_never_given_ends_the_subagents_repl(session, own) -> None:
    runner, _ = make_runner(session, asks_midway, approval_mode="ask")
    assert (await runner.run_prompt("go")).interrupts
    assert own["t1"].kernel is not None
    await runner.drop_interrupts()
    await runner.run_prompt("never mind")
    await _ended(own["t1"])


async def test_a_stop_ends_the_subagents_repl(session, own) -> None:
    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "go":
            return calls(task("t1", "Work"))
        return python("p", "open('begun', 'w').close()\nimport time\ntime.sleep(60)")

    runner, _ = make_runner(session, reply)
    turn = asyncio.create_task(runner.run_prompt("go"))
    async with asyncio.timeout(20):
        while not (session.workspace / "begun").exists():
            await asyncio.sleep(0.02)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await _ended(own["t1"])


async def test_a_subagents_repl_stays_until_its_job_has_ended(session, own) -> None:
    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "go":
            return AIMessage("ok") if results else calls(task("t1", "Work"))
        code = "import os, time\nwhile not os.path.exists('go'): time.sleep(0.01)\n6 * 7"
        return AIMessage("It still runs.") if results else python("p", code)

    session.jobs.eval_wait = 1
    runner, _ = make_runner(session, reply)
    await runner.run_prompt("go")
    assert "eval-1  running" in session.jobs.news_note()
    # It is not in the way of what runs in the agent's own.
    assert not [job for job in session.jobs.eval_jobs() if job.repl is session.python]
    assert [_entry(session, job)["repl"] for job in session.jobs.list()] == [None]
    assert own["t1"].kernel is not None
    (session.workspace / "go").touch()
    assert await session.jobs.attend("eval-1", timeout=20) == "42"
    await _ended(own["t1"])


async def test_the_agent_can_stop_what_a_subagent_left_running(session, own) -> None:
    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "go":
            steps = [calls(task("t1", "Work")), calls(call("s", "stop_job", job_id="eval-1"))]
            return [*steps, AIMessage("ok")][len(results)]
        return AIMessage("It runs.") if results else python("p", "import time\ntime.sleep(60)")

    session.jobs.eval_wait = 1
    runner, _ = make_runner(session, reply)
    messages = (await runner.run_prompt("go")).messages
    stopped = [m.text for m in messages if isinstance(m, ToolMessage)][-1]
    assert "It ran in the session of a subagent that is done" in stopped
    await _ended(own["t1"])


async def test_each_subagents_figure_is_its_own(session, own) -> None:
    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "go":
            return AIMessage("ok") if results else calls(task("t1", "one"), task("t2", "two"))
        if results:
            return AIMessage("Drawn")
        # Neither call ends before both figures are there.
        other = {"one": "two", "two": "one"}[asked]
        return python(
            "p",
            "import os, time\nfrom PIL import Image\nfrom PIL.PngImagePlugin import PngInfo\n"
            f"about = PngInfo()\nabout.add_text('Title', '{asked}')\n"
            "to = os.path.join(os.environ['MAKKER_FIGURES'], 'f.png')\n"
            f"Image.new('RGB', (4, 4)).save(to, pnginfo=about)\nopen('{asked}', 'w').close()\n"
            f"while not os.path.exists('{other}'): time.sleep(0.01)",
        )

    runner, _ = make_runner(session, reply)
    await runner.run_prompt("go")
    shown = [e.payload for e in session.trace.events_of(schema.ARTIFACT)]
    assert {(p["task"], p["caption"]) for p in shown} == {("t1", "one"), ("t2", "two")}


async def test_one_julia_at_a_time_never_waits_for_a_subagent_that_asks_the_user(session) -> None:
    """The user is asked once the others have ended or ask too, so one that kept
    its turn meanwhile would wait for the others, and they for it."""
    running: set[str] = set()
    most: list[int] = []
    asker_runs = asyncio.Event()

    class TakesTurns(FakeJulia):
        def __init__(self, name: str) -> None:
            super().__init__()
            self.name = name

        async def eval(self, code: str, on_chunk: Any = None) -> EvalResult:
            if self.name != "t1":  # the one that asks comes first
                await asker_runs.wait()
            await session.subagent_repls.julia_turn(self.name)
            asker_runs.set()
            running.add(self.name)
            most.append(len(running))
            await asyncio.sleep(0.05)
            return EvalResult(output=f"ran {code}")

        async def aclose(self) -> None:
            running.discard(self.name)

    def reply(asked: str, results: list[str]) -> AIMessage:
        if asked == "go":
            both = calls(task("t1", "a"), task("t2", "b"), task("t3", "c"))
            return AIMessage(" and ".join(results)) if results else both
        if not results:
            return calls(call("j", "run_julia", code=asked))
        if len(results) == 1 and asked == "a":
            return calls(call("w", "write_file", file_path="out.txt", content="42"))
        return AIMessage(results[0])

    session.subagent_repls = SubagentRepls(lambda _language, name: TakesTurns(name), at_once=1)
    runner, _ = make_runner(session, reply, approval_mode="ask")
    async with asyncio.timeout(20):
        paused = await runner.run_prompt("go")
        payload = build_resume_payload(paused.interrupts, {"type": "approve"})
        result = await runner.resume(payload)
    assert result.messages[-1].text == "ran a and ran b and ran c"
    # Beside the one that waited for the user, one ran at a time.
    assert max(most) == 2
    await session.subagent_repls.aclose()
    assert not running
