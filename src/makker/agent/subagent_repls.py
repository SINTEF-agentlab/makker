"""The REPLs of the subagents at work.

Each subagent has its own, so that several can run code at once and none can
change another's variables, or the agent's. One is made the first time its
subagent asks for it and ends with the subagent's report. ``Session.julia`` and
``Session.python`` give whoever asks its own, so a tool need not know of this.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command

from makker.trace.schema import TASK_TOOL
from makker.trace.subagents import current_task


class SubagentRepls:
    """Each subagent's REPLs, by the ``task`` call it works for.

    ``make`` gives a REPL for a language ("julia" or "python") and a ``task``
    call, with no process yet. A Julia one takes its turn (``julia_turn``) before
    it starts, so that only ``at_once`` run.
    """

    def __init__(
        self, make: Callable[[str, str], Any], *, jobs: Any | None = None, at_once: int = 1
    ) -> None:
        self._make = make
        self._jobs = jobs
        self._repls: dict[str, dict[str, Any]] = {}
        self._ending: set[asyncio.Task[None]] = set()
        self._turns = asyncio.Semaphore(at_once)
        self._have_turn: set[str] = set()

    def mine(self, language: str, agents: Any) -> Any:
        """The REPL of whoever asks: a subagent's own, or the agent's (``agents``)."""
        task = current_task()
        if task is None:
            return agents
        repls = self._repls.setdefault(task, {})
        if language not in repls:
            repls[language] = self._make(language, task)
            # The environment the agent works in now, if not the project's.
            repls[language].chosen = getattr(agents, "chosen", None)
        return repls[language]

    def waits(self, task: str) -> bool:
        """Whether a subagent's Julia would wait for another's to end."""
        return task not in self._have_turn and self._turns.locked()

    async def julia_turn(self, task: str) -> None:
        """Wait until a subagent may start Julia. It has its turn until it ends."""
        if task not in self._have_turn:
            await self._turns.acquire()
            self._have_turn.add(task)

    def pause(self, task: str) -> None:
        """A subagent waits for the user. Its REPLs stay, but another may take its
        turn: the user is only asked once the others have ended or wait too."""
        if task in self._have_turn:
            self._have_turn.discard(task)
            self._turns.release()

    def end(self, task: str) -> None:
        """A subagent is done. Its REPLs end behind it, each once the calls that
        became jobs on it have ended."""
        if repls := self._repls.pop(task, None):
            ending = asyncio.create_task(self._end(task, list(repls.values())))
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)

    def end_all(self) -> None:
        for task in list(self._repls):
            self.end(task)

    async def _end(self, task: str, repls: list[Any]) -> None:
        async def end(repl: Any) -> None:
            jobs = self._jobs.eval_jobs() if self._jobs is not None else []
            if running := [job.task for job in jobs if job.repl is repl]:
                await asyncio.wait(running)
            await repl.aclose()

        await asyncio.gather(*map(end, repls), return_exceptions=True)
        self.pause(task)  # its turn is free

    async def aclose(self) -> None:
        """End them all, with the session."""
        self.end_all()
        if self._ending:
            await asyncio.wait(self._ending)


class EndsSubagentRepls(AgentMiddleware):
    """End a subagent's REPLs with the ``task`` call it works for, however that
    ends, and keep them while the call waits for an approval."""

    def __init__(self, repls: SubagentRepls) -> None:
        super().__init__()
        self._repls = repls

    async def abefore_agent(self, state: Any, runtime: Any) -> None:
        # A new prompt, not an approval answered: a subagent that still waits for
        # one never gets it.
        self._repls.end_all()

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        if request.tool_call["name"] != TASK_TOOL:
            return await handler(request)
        task = request.tool_call["id"]
        try:
            result = await handler(request)
        except GraphBubbleUp:
            self._repls.pause(task)
            raise
        except BaseException:
            self._repls.end(task)
            raise
        self._repls.end(task)
        return result
