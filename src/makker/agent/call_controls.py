"""Let the user stop one call that runs, and leave the turn running."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from makker.agent.tools import tool_output_writer
from makker.jobs.manager import LiveOutput, current_call, duration


class CallControls(AgentMiddleware):
    """Keep how to stop each call that runs in ``Session.stop_call``, by the call's id.

    Inside the ``TraceRecorder``, which records what the agent is told of a stopped
    call. ``current_call`` is what ``Jobs.release`` goes by.
    """

    def __init__(self, session: Any) -> None:
        super().__init__()
        self._stop_call: dict[str, Callable[[], None]] = session.stop_call

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        name, call_id = request.tool_call["name"], request.tool_call["id"]
        writer = tool_output_writer.get()
        output = LiveOutput(listeners=[writer] if writer is not None else [])
        begun, stopped = asyncio.get_running_loop().time(), False

        async def run() -> ToolMessage | Command[Any]:
            current_call.set(call_id)
            tool_output_writer.set(output.write)
            return await handler(request)

        work = asyncio.ensure_future(run())

        def stop() -> None:
            nonlocal stopped
            stopped = True
            work.cancel()

        self._stop_call[call_id] = stop
        try:
            return await work
        except asyncio.CancelledError:
            turn = asyncio.current_task()
            if not stopped or (turn is not None and turn.cancelling()):
                raise  # the turn was stopped
        finally:
            self._stop_call.pop(call_id, None)
        seconds = round(asyncio.get_running_loop().time() - begun)
        text = f"The user stopped this call after {duration(seconds)}."
        if printed := output.output():
            text += f"\n\nIts output until then:\n{printed}"
        return ToolMessage(text, name=name, tool_call_id=call_id, status="error")
