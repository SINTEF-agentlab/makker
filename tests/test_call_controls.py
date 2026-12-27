"""The user stops one call, and the turn goes on (``agent/call_controls.py``)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage

from makker.agent.call_controls import CallControls
from makker.agent.tools import live_output_writer, tool_output_writer
from makker.jobs.manager import current_call


def _call(controls: CallControls, handler) -> asyncio.Future:
    request = SimpleNamespace(tool_call={"name": "execute", "id": "c1", "args": {}})
    return asyncio.ensure_future(controls.awrap_tool_call(request, handler))


async def test_a_stopped_call_ends_and_says_who_stopped_it_and_what_it_printed() -> None:
    session = SimpleNamespace(stop_call={})
    heard: list[str] = []
    tool_output_writer.set(heard.append)
    ended = asyncio.Event()

    async def slow(_request):
        assert current_call.get() == "c1"
        live_output_writer()("step 1\n")
        try:
            await asyncio.sleep(60)
        finally:
            ended.set()  # the work itself was stopped, not only the wait for it

    call = _call(CallControls(session), slow)
    await asyncio.sleep(0.05)
    session.stop_call["c1"]()
    reply = await asyncio.wait_for(call, 1)

    assert ended.is_set() and heard == ["step 1\n"]
    assert reply.status == "error" and reply.tool_call_id == "c1"
    assert reply.content.startswith("The user stopped this call after")
    assert reply.content.endswith("step 1")
    assert session.stop_call == {}


async def test_a_stopped_turn_still_stops_and_a_call_that_ends_is_left_alone() -> None:
    session = SimpleNamespace(stop_call={})
    controls = CallControls(session)

    async def quick(_request):
        return ToolMessage("ok", tool_call_id="c1")

    assert (await _call(controls, quick)).content == "ok"

    async def slow(_request):
        await asyncio.sleep(60)

    call = _call(controls, slow)
    await asyncio.sleep(0.05)
    session.stop_call["c1"]()
    call.cancel()  # the turn, in the same moment
    with pytest.raises(asyncio.CancelledError):
        await call
