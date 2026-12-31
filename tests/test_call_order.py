"""The calls of one message keep its order, unless they only read (``agent/call_order.py``)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool

from makker.agent.call_order import CallsInOrder
from makker.lab.fakes import make_scripted_model, scripted_final


class _Log:
    """Tools that note when they begin and end."""

    def __init__(self) -> None:
        self.events: list[str] = []

    def tool(self, name: str, **more) -> StructuredTool:
        async def work(at: int = 0) -> str:
            """Work."""
            self.events.append(f"{name}{at} begins")
            await asyncio.sleep(0.02)
            self.events.append(f"{name}{at} ends")
            if more.get("fails"):
                raise ValueError("no")
            return "ok"

        return StructuredTool.from_function(
            coroutine=work, name=name, handle_tool_error=True, metadata=more.get("metadata")
        )

    async def run(self, *names: str, **more) -> list[str]:
        """What a turn did in which the model sent ``names`` in one message."""
        tools = [self.tool(name, **more.get(name, {})) for name in dict.fromkeys(names)]
        message = AIMessage(
            "",
            tool_calls=[{"name": n, "id": f"c{i}", "args": {"at": i}} for i, n in enumerate(names)],
        )
        agent = create_agent(
            make_scripted_model([message, scripted_final("done")]),
            tools,
            middleware=[CallsInOrder()],
        )
        await asyncio.wait_for(agent.ainvoke({"messages": [HumanMessage("go")]}), 10)
        return self.events


def _one_by_one(*names: str) -> list[str]:
    return [f"{name}{i} {what}" for i, name in enumerate(names) for what in ("begins", "ends")]


async def test_a_script_is_written_before_it_runs_and_a_reset_does_not_end_the_run_after_it() -> (
    None
):
    names = ("write_file", "execute", "reset_python", "run_python", "write_file", "run_julia")
    assert await _Log().run(*names) == _one_by_one(*names)


async def test_what_only_reads_overlaps() -> None:
    events = await _Log().run("read_file", "grep", "history")
    assert set(events[:3]) == {"read_file0 begins", "grep1 begins", "history2 begins"}


async def test_a_read_waits_for_the_change_before_it_and_the_change_after_for_the_read() -> None:
    names = ("read_file", "edit_file", "read_file")
    assert await _Log().run(*names) == _one_by_one(*names)


async def test_subagents_overlap_and_nothing_waits_for_one_but_it_does_for_a_change() -> None:
    events = await _Log().run("write_file", "task", "task", "run_julia")
    assert events[:2] == ["write_file0 begins", "write_file0 ends"]
    assert set(events[2:5]) == {"task1 begins", "task2 begins", "run_julia3 begins"}


async def test_an_mcp_tool_overlaps_when_its_server_says_that_it_only_reads() -> None:
    reads = {"metadata": {"mcp": {"tool": {"annotations": {"read_only_hint": True}}}}}
    names = ("mcp__web__search", "mcp__web__search")
    events = await _Log().run(*names, mcp__web__search=reads)
    assert set(events[:2]) == {"mcp__web__search0 begins", "mcp__web__search1 begins"}
    assert await _Log().run(*names) == _one_by_one(*names)


class _Calls:
    """The calls of one message, sent to the middleware one by one."""

    def __init__(self, *names: str, replied: tuple[str, ...] = ()) -> None:
        self.order, self.began = CallsInOrder(), []
        calls = [{"name": name, "id": name, "args": {}} for name in names]
        replies = [ToolMessage("no", tool_call_id=name) for name in replied]
        self.state = {"messages": [AIMessage("", id="m1", tool_calls=calls), *replies]}

    def send(self, name: str, handler=None) -> asyncio.Future:
        async def works(_request):
            self.began.append(name)

        request = SimpleNamespace(tool_call={"name": name, "id": name}, tool=None, state=self.state)
        return asyncio.ensure_future(self.order.awrap_tool_call(request, handler or works))


async def test_a_call_that_fails_or_is_stopped_lets_the_next_one_go() -> None:
    calls = _Calls("run_julia", "run_python", "execute", "show")

    async def fails(_request):
        raise ValueError("no")

    async def hangs(_request):
        await asyncio.sleep(60)

    last, stopped = calls.send("show"), calls.send("execute")
    hanging, failing = calls.send("run_python", hangs), calls.send("run_julia", fails)
    with pytest.raises(ValueError, match="no"):
        await failing
    stopped.cancel()  # it never began, and the last still waits for the one before it
    await asyncio.sleep(0.01)
    assert calls.began == []
    hanging.cancel()
    await asyncio.wait_for(last, 0.5)
    assert calls.began == ["show"]


async def test_a_call_that_was_refused_or_done_before_an_interruption_is_not_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _Calls("write_file", "execute", replied=("write_file",))
    await asyncio.wait_for(calls.send("execute"), 0.5)

    monkeypatch.setattr("makker.agent.call_order._BEGINS", 0.05)
    again = _Calls("write_file", "execute")  # its result is saved, and the turn goes on after it
    await asyncio.wait_for(again.send("execute"), 0.5)
    assert calls.began == again.began == ["execute"]


async def test_what_is_kept_of_a_message_goes_with_it() -> None:
    calls = _Calls("execute")
    await calls.send("execute")
    calls.state = {"messages": [AIMessage("", id="m2", tool_calls=[])]}
    await calls.send("show")
    assert list(calls.order._messages) == ["m2"]
