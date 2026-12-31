"""Run a message's tool calls in the order it has them, unless they only read."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from itertools import takewhile
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ToolCallRequest
from langchain_core.messages import AIMessage, AnyMessage, ToolMessage
from langgraph.types import Command

from makker.trace.schema import TASK_TOOL

_READS = frozenset({"read_file", "ls", "glob", "grep", "history", "list_jobs", "wait_job"})
# Seconds in which an earlier call has to begin. The calls of a message begin together, so
# one that has not by then is not coming: it was done before the turn was interrupted.
_BEGINS = 1.0


class _Call:
    def __init__(self) -> None:
        self.name = ""
        self.reads = False
        self.begun, self.ended = asyncio.Event(), asyncio.Event()

    @property
    def runs(self) -> bool:
        return self.begun.is_set() and not self.ended.is_set()


class CallsInOrder(AgentMiddleware):
    """LangGraph starts all calls of a message at once, in any order, and a script would run
    while it is still being written. So a call waits for those before it in the message,
    unless both only read. A subagent works on its own: nothing waits for it, and it waits
    only for what is not reading.

    Around the middleware that tells of a call: one that waits has not started.
    """

    def __init__(self) -> None:
        super().__init__()
        self._messages: dict[str, dict[str, _Call]] = {}

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        calls = self._calls(request.state["messages"])
        this = calls.setdefault(request.tool_call["id"], _Call())
        this.name = request.tool_call["name"]
        this.reads = this.name == TASK_TOOL or _only_reads(request)
        this.begun.set()
        try:
            until = asyncio.get_running_loop().time() + _BEGINS
            for earlier in takewhile(lambda call: call is not this, list(calls.values())):
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout_at(until):
                        await earlier.begun.wait()
                overlaps = earlier.name == TASK_TOOL or (this.reads and earlier.reads)
                if earlier.runs and not overlaps:
                    await earlier.ended.wait()
            return await handler(request)
        finally:
            this.ended.set()

    def _calls(self, messages: Sequence[AnyMessage]) -> dict[str, _Call]:
        """The calls of the last message that has any, in its order, by their ids. One the
        user refused or answered has its reply already, and does not run."""
        replied = set()
        for message in reversed(messages):
            if isinstance(message, ToolMessage):
                replied.add(message.tool_call_id)
            if isinstance(message, AIMessage):
                break
        if message.id not in self._messages:
            at_work = {
                other: calls
                for other, calls in self._messages.items()
                if any(call.runs for call in calls.values())
            }
            ids = [call["id"] for call in message.tool_calls if call["id"] not in replied]
            self._messages = at_work | {message.id: {each: _Call() for each in ids}}
        return self._messages[message.id]


def _only_reads(request: ToolCallRequest) -> bool:
    # A tool of an MCP server says so itself.
    metadata = getattr(request.tool, "metadata", None) or {}
    hints = metadata.get("mcp", {}).get("tool", {}).get("annotations", {})
    return request.tool_call["name"] in _READS or bool(hints.get("read_only_hint"))
