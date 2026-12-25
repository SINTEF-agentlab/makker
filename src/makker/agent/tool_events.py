"""Tell the front end about each tool call as it runs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import copy_context
from functools import partial
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from makker.agent.tool_output import normalize_tool_output
from makker.agent.tools import tool_output_writer
from makker.agent.turns import TurnToolEvent
from makker.trace.recorder import command_tool_message
from makker.trace.schema import TASK_TOOL
from makker.trace.subagents import subagent_listener


class ToolEvents(AgentMiddleware):
    """Put a tool call's start, live output and end on the graph's stream, and
    between those of a ``task`` call what its subagent does.

    Around the ``TraceRecorder``, so the front end hears what the trace has: the
    same result, with its status, whether the tool raised, was refused or replied.
    A call that an interrupt pauses has no end yet: it runs again when the turn
    resumes.
    """

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        call = request.tool_call
        name, call_id = call["name"], call["id"]
        write = request.runtime.stream_writer
        # The stream finds its run in the context. Output can come from a task that
        # began before the turn (a kernel's reader, an MCP client's), which has none.
        put = partial(copy_context().run, write)
        put(TurnToolEvent("started", name, call_id, call["args"]))
        if name == TASK_TOOL:
            token = subagent_listener.set(put)
        else:
            token = tool_output_writer.set(
                lambda text: put(TurnToolEvent("delta", name, call_id, content=text))
            )
        try:
            result = await handler(request)
        finally:
            token.var.reset(token)
        message = result if isinstance(result, ToolMessage) else command_tool_message(result, call)
        failed = message is not None and message.status == "error"
        write(
            TurnToolEvent(
                "error" if failed else "finished",
                name,
                call_id,
                content=normalize_tool_output(message),
            )
        )
        return result
