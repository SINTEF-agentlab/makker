"""What the user sends while the agent works: the queue, and the agent taking it up."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver

from makker import message_queue
from makker.agent.builder import build_agent
from makker.agent.queued import CUT_IN, JOINED, message_for_this_agent
from makker.agent.turns import TurnToolEvent, TurnUserMessage
from makker.jobs import manager as jobs_module
from makker.jobs.manager import Jobs, StillRunning
from makker.julia.session import EvalResult
from makker.lab.fakes import FakeJulia, ScriptedChatModel, scripted_final, scripted_tool_call
from makker.message_queue import MessageQueue, Queued
from makker.session import Session
from makker.session_host import SessionHost
from makker.trace import schema


def _texts(items: Any) -> list[str]:
    return [item.text for item in items]


def test_a_message_waits_for_the_next_step_or_for_the_turn_to_end() -> None:
    queue = MessageQueue()
    joined: list[Queued] = []
    queue.on_joined = joined.append
    queue.add("then plot it", after=True)
    queue.add("use metres")
    queue.add("and bar", id="b", after=True)

    assert _texts(queue.take()) == ["use metres"] == _texts(joined)
    assert queue.take() == []
    assert _texts(queue.items) == ["then plot it", "and bar"]
    hurried = queue.hurry("b")
    assert hurried is not None and queue.hurry("b") is None  # once
    assert _texts(queue.take()) == ["and bar"]


def test_a_message_meant_for_the_turn_that_ended_comes_before_the_others() -> None:
    queue = MessageQueue()
    queue.add("then plot it", after=True)
    queue.add("use metres")  # sent in the turn's last step: no other took it up
    first = queue.next()
    assert first is not None and first.text == "use metres"
    queue.remove(first.id)
    second = queue.next()
    assert second is not None and second.text == "then plot it"


async def test_a_message_behind_a_command_waits_for_it_too() -> None:
    queue = MessageQueue()
    ran: list[bool] = []

    async def switch() -> None:
        ran.append(queue.busy)

    queue.add("/model b", run=switch)
    queue.add("/model b", run=switch)  # asked for twice, done once
    queue.add("go on with b")
    assert queue.take() == []
    assert _texts(queue.items) == ["/model b", "go on with b"]

    command = queue.next()
    assert command is not None
    assert queue.hurry(command.id) is None  # a command has no next step to go to
    assert queue.take() == []
    await queue.carry_out(command)
    assert ran == [True] and not queue.busy
    assert _texts(queue.items) == ["go on with b"]


async def test_only_a_command_sent_twice_in_a_row_is_done_once() -> None:
    queue = MessageQueue()
    ran: list[str] = []

    def switch(to: str) -> Any:
        async def run() -> bool:
            ran.append(to)
            return to != "b"

        return run

    queue.add("/model a", run=switch("a, here"))
    queue.add("/model a", run=switch("a, everywhere"))
    queue.add("/model b", run=switch("b"))
    queue.add("/model a", run=switch("a"))
    done = []
    while (command := queue.next()) is not None:
        done.append(await queue.carry_out(command))
    assert ran == ["a, everywhere", "b", "a"]
    assert done == [True, False, True]


async def test_a_command_carried_out_at_once_is_listed_only_if_it_takes_a_while(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(message_queue, "BRIEF_S", 0.05)
    queue = MessageQueue()
    listed: list[list[str]] = []
    queue.on_change = lambda: listed.append([item.text for item in queue.listed])

    async def carry_out(seconds: float) -> None:
        queue.add("/compact", run=lambda: asyncio.sleep(seconds), brief=True)
        assert (item := queue.next()) is not None
        assert await queue.carry_out(item)

    await carry_out(0)
    await asyncio.sleep(0.1)
    assert not any(listed)

    await carry_out(0.1)
    assert ["/compact"] in listed
    assert listed[-1] == []


async def test_giving_back_takes_the_messages_and_leaves_the_commands() -> None:
    queue = MessageQueue()
    changes: list[list[str]] = []
    queue.on_change = lambda: changes.append(_texts(queue.items))

    async def nothing() -> None:
        return None

    queue.add("one")
    queue.add("/compact", run=nothing)
    queue.add("two")
    changes.clear()
    assert queue.give_back() == "one\n\ntwo"
    assert _texts(queue.items) == ["/compact"]
    assert queue.give_back() == ""
    assert changes == [["/compact"]]


class _Recording(ScriptedChatModel):
    """Keeps what each call was sent."""

    calls: list[list[BaseMessage]]

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self.calls.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def _host(tmp_path: Path, model: _Recording, evaluate: Any) -> SessionHost:
    session = Session.create(julia=FakeJulia(eval_handler=evaluate), state_root=tmp_path)
    agent, backend = build_agent(
        session, model=model, checkpointer=MemorySaver(), approval_mode="auto"
    )
    return SessionHost(session=session, agent=agent, backend=backend, approval_mode="auto")


def _shape(messages: list[BaseMessage]) -> list[str]:
    return [
        str(m.content) if isinstance(m, HumanMessage) else type(m).__name__
        for m in messages
        if not isinstance(m, SystemMessage)
    ]


async def test_the_agent_gets_a_message_at_its_next_step(tmp_path: Path) -> None:
    model = _Recording(
        responses=[
            scripted_tool_call(tool_name="run_julia", args={"code": "simulate()"}),
            scripted_final("In metres."),
        ],
        calls=[],
    )

    def evaluate(_code: str) -> EvalResult:
        host.session.queue.add("use metres", id="m1")
        host.session.queue.add("then plot it", after=True)
        return EvalResult(output="done")

    host = _host(tmp_path, model, evaluate)
    seen: list[Any] = []
    try:
        await host.drive_turn(
            lambda: host.runner.run_prompt("simulate", on_message=seen.append),
            on_message=seen.append,
        )
        # After the results of the step it came in, and once.
        assert [_shape(call) for call in model.calls] == [
            ["simulate"],
            ["simulate", "AIMessage", "ToolMessage", "use metres" + JOINED],
        ]
        assert [e for e in seen if isinstance(e, TurnUserMessage)] == [
            TurnUserMessage("use metres", "m1")
        ]
        finished = [i for i, e in enumerate(seen) if getattr(e, "event", "") == "finished"]
        assert isinstance(seen[finished[0]], TurnToolEvent)
        assert seen.index(TurnUserMessage("use metres", "m1")) > finished[0]
        assert _texts(host.session.queue.items) == ["then plot it"]
        said = [
            event.payload
            for event in host.session.trace.iter_events()
            if event.kind == schema.MESSAGE_USER
        ]
        assert [(p["content"], p.get("joined", False)) for p in said] == [
            ("simulate", False),
            ("use metres", True),
        ]
    finally:
        await host.aclose()


async def test_messages_for_the_same_step_reach_the_agent_as_one(tmp_path: Path) -> None:
    model = _Recording(
        responses=[
            scripted_tool_call(tool_name="run_julia", args={"code": "simulate()"}),
            scripted_final("Both done."),
        ],
        calls=[],
    )

    def evaluate(_code: str) -> EvalResult:
        host.session.queue.add("use metres")
        host.session.queue.add("and a log axis")
        return EvalResult(output="done")

    host = _host(tmp_path, model, evaluate)
    seen: list[Any] = []
    try:
        await host.drive_turn(lambda: host.runner.run_prompt("simulate"), on_message=seen.append)
        assert _shape(model.calls[-1])[-1] == "use metres\n\nand a log axis" + JOINED
        # The user sees the two they sent.
        assert [e.text for e in seen if isinstance(e, TurnUserMessage)] == [
            "use metres",
            "and a log axis",
        ]
    finally:
        await host.aclose()


async def test_messages_sent_before_the_agent_has_begun_stay_in_order(tmp_path: Path) -> None:
    # Two sent in a turn's last step: the first starts the next turn, the second
    # joins it before its first model call. In one message, or a model may answer
    # only the second.
    model = _Recording(responses=[scripted_final("Both done.")], calls=[])
    host = _host(tmp_path, model, lambda _code: EvalResult(output=""))
    try:
        host.session.queue.add("now change the colours")
        await host.drive_turn(lambda: host.runner.run_prompt("save the figure"))
        assert [_shape(call) for call in model.calls] == [
            ["save the figure\n\nnow change the colours"]
        ]
        kept = [m for m in await host.runner.messages() if isinstance(m, HumanMessage)]
        assert len(kept) == 1
    finally:
        await host.aclose()


@pytest.mark.parametrize("added", ["before the turn", "during the turn"])
async def test_a_skill_called_up_in_a_queued_message_is_there_at_once(
    tmp_path: Path, added: str
) -> None:
    from makker.agent.skills import user_skills_dir

    def add_skill() -> None:
        skill = user_skills_dir() / "house-style" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(
            "---\nname: house-style\ndescription: Our figure conventions.\n---\nUse teal lines.\n",
            encoding="utf-8",
        )

    if added == "before the turn":
        add_skill()
    model = _Recording(
        responses=[
            scripted_tool_call(tool_name="run_julia", args={"code": "simulate()"}),
            scripted_final("Teal."),
        ],
        calls=[],
    )

    def evaluate(_code: str) -> EvalResult:
        if added == "during the turn":
            add_skill()
        host.session.queue.add("/house-style plot it")
        return EvalResult(output="done")

    host = _host(tmp_path, model, evaluate)
    try:
        await host.drive_turn(lambda: host.runner.run_prompt("simulate"))
        assert len(model.calls) == 2  # going round again is not a model call
        first, second = (" ".join(str(m.content) for m in call) for call in model.calls)
        assert "Use teal lines." not in first
        assert "Use teal lines." in second
    finally:
        await host.aclose()


async def test_a_message_ends_the_wait_for_a_long_call_not_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jobs_module, "CUT_SHORT_GRACE", 0.05)
    queue = MessageQueue()
    jobs = Jobs(Path.cwd(), session_id="s", eval_wait=60)
    jobs.cut_short = queue.message_for_next_step
    release = asyncio.Event()

    async def evaluate(_sink: Any) -> str:
        await release.wait()
        return "the result"

    try:
        waiting = asyncio.ensure_future(jobs.run_eval("run_julia", evaluate))
        queue.add("later", after=True)
        await asyncio.sleep(0.2)
        assert not waiting.done()  # one for after the turn cuts nothing short
        queue.add("how far is it?")
        with pytest.raises(StillRunning):
            await asyncio.wait_for(waiting, 10)
        queue.take()

        # The agent has the message: it may wait on, and gets the result.
        again = asyncio.ensure_future(jobs.attend("eval-1"))
        await asyncio.sleep(0.2)
        assert not again.done()
        release.set()
        assert await asyncio.wait_for(again, 10) == "the result"
    finally:
        await jobs.aclose()


async def test_a_message_does_not_end_the_waits_of_a_subagent() -> None:
    from deepagents import create_deep_agent
    from langchain_core.tools import tool

    queue = MessageQueue()
    cut: list[bool] = []

    @tool
    async def wait_job() -> str:
        """Wait for a job."""
        try:
            await asyncio.wait_for(message_for_this_agent(queue), 0.2)
        except TimeoutError:
            cut.append(False)
        else:
            cut.append(True)
        return "still running"

    call = scripted_tool_call(tool_name="wait_job", args={})
    helper = ScriptedChatModel(responses=[call, scripted_final("done")])
    task = {"description": "simulate", "subagent_type": "helper"}
    agent = create_deep_agent(
        model=ScriptedChatModel(
            responses=[
                call.model_copy(deep=True),
                scripted_tool_call(tool_name="task", args=task),
                scripted_final("done"),
            ]
        ),
        tools=[wait_job],
        subagents=[
            {
                "name": "helper",
                "description": "Simulates.",
                "system_prompt": "Simulate.",
                "model": helper,
                "tools": [wait_job],
            }
        ],
    )
    queue.add("how far is it?")
    await agent.ainvoke({"messages": [HumanMessage("go")]})
    assert cut == [True, False]


async def test_a_message_sent_now_has_the_agent_let_go_of_a_simulation(tmp_path: Path) -> None:
    model = _Recording(
        responses=[
            scripted_tool_call(tool_name="run_julia", args={"code": "simulate()"}),
            scripted_final("In metres."),
        ],
        calls=[],
    )
    host = _host(tmp_path, model, lambda _code: EvalResult(output="done"))
    simulating, release = asyncio.Event(), asyncio.Event()
    evaluate = host.session.julia.eval

    async def simulate(*args: Any, **kwargs: Any) -> Any:
        simulating.set()
        await release.wait()
        return await evaluate(*args, **kwargs)

    host.session.julia.eval = simulate  # type: ignore[method-assign]
    jobs = host.session.jobs = Jobs(tmp_path, session_id="s", eval_wait=60)

    async def stop() -> bool:
        raise AssertionError("letting go was enough")

    try:
        turn = asyncio.ensure_future(host.drive_turn(lambda: host.runner.run_prompt("simulate")))
        await simulating.wait()
        host.session.queue.add("use metres", id="m", after=True)
        # Well before the 5 s a call about to end is given otherwise.
        await asyncio.wait_for(host.send_now("m", stop), 2)
        await turn
        assert _shape(model.calls[-1])[-1] == "use metres" + JOINED
        assert [job.task.done() for job in jobs.eval_jobs()] == [False]  # it runs on
    finally:
        release.set()
        await jobs.aclose()
        await host.aclose()


async def test_a_message_sent_now_stops_what_would_not_let_go(tmp_path: Path) -> None:
    thinking = asyncio.Event()

    class _Thinking(_Recording):
        async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
            if not self.calls:
                self.calls.append(list(messages))
                thinking.set()
                await asyncio.Event().wait()
            return self._generate(messages, *args, **kwargs)

    model = _Thinking(responses=[scripted_final("In metres.")], calls=[])
    host = _host(tmp_path, model, lambda _code: EvalResult(output="done"))
    queue = host.session.queue
    turn = asyncio.ensure_future(host.drive_turn(lambda: host.runner.run_prompt("simulate")))

    async def stop() -> bool:
        return turn.cancel()

    try:
        await thinking.wait()
        queue.add("use metres", id="m")
        await host.send_now("m", stop)
        with pytest.raises(asyncio.CancelledError):
            await turn
        # It is still there for the next turn, which tells the agent to go on after.
        (item,) = queue.items
        assert item.cut_in and queue.remove("m") is item
        await host.drive_turn(lambda: host.runner.run_prompt(item.text, cut_in=True))
        assert _shape(model.calls[-1]) == ["simulate", "use metres" + CUT_IN]
        said = host.session.trace.events_of(schema.MESSAGE_USER)
        assert [event.payload["content"] for event in said] == ["simulate", "use metres"]

        # With no turn to stop, as while a command is carried out, it only waits.
        async def nothing_runs() -> bool:
            return False

        queue.clear()
        queue.add("and feet", id="n", after=True)
        await host.send_now("n", nothing_runs)
        assert [(i.text, i.after, i.cut_in) for i in queue.items] == [("and feet", False, False)]
    finally:
        await host.aclose()


async def test_a_call_about_to_end_gives_its_result_though_a_message_waits() -> None:
    queue = MessageQueue()
    jobs = Jobs(Path.cwd(), session_id="s", eval_wait=60)
    jobs.cut_short = queue.message_for_next_step

    async def evaluate(_sink: Any) -> str:
        await asyncio.sleep(0.2)
        return "the result"

    try:
        queue.add("and then?")
        assert await jobs.run_eval("run_julia", evaluate) == "the result"
    finally:
        await jobs.aclose()


async def test_a_stop_while_a_message_waits_does_not_lose_it(tmp_path: Path) -> None:
    model = _Recording(
        responses=[
            scripted_tool_call(tool_name="run_julia", args={"code": "simulate()"}),
            scripted_final("never said"),
        ],
        calls=[],
    )
    waits = asyncio.Event()

    def evaluate(_code: str) -> EvalResult:
        host.session.queue.add("use metres")
        waits.set()
        return EvalResult(output="done")

    host = _host(tmp_path, model, evaluate)
    try:
        turn = asyncio.ensure_future(host.drive_turn(lambda: host.runner.run_prompt("simulate")))
        await waits.wait()
        # Whenever the stop comes, the message is with the agent or in the queue.
        await asyncio.sleep(0.03)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        assert host.session.queue.give_back() == "use metres"
    finally:
        await host.aclose()
