"""Gives the agent, at its next step, what the user sent while it worked."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import HumanMessage
from langchain_core.runnables.config import ensure_config

from makker.agent.skills import pinned_skill_names
from makker.trace.schema import MESSAGE_USER

if TYPE_CHECKING:
    from makker.message_queue import MessageQueue
    from makker.session import Session

# What the front end needs to show the end of the step before a message joins, so
# that the message comes under it. Nothing is taken yet: a stop here loses none.
_SETTLE = 0.1

# Without it a model takes the message for a new task, and drops the one it was on.
JOINED = (
    "\n\n[harness] The user sent this while you were working. Answer it or act on it "
    "first, then go on with what you were doing, unless it changes that."
)

# For one the turn was stopped for. A call that was cut off says only that it has no
# result, and the agent then reports that instead of making it again.
CUT_IN = (
    "\n\n[harness] The user had you stop to read this. Answer it or act on it first, "
    "then go on with what you were doing, and do again what was cut off, unless it "
    "changes that."
)


async def message_for_this_agent(queue: MessageQueue) -> None:
    """Return once a message waits for the next step of the agent that asks.

    Never in a subagent: the message is for the agent that started it, which gets
    it once the subagent has ended. Ending the subagent's waits would not bring
    that nearer, only have it ask again and again.
    """
    if ensure_config().get("metadata", {}).get("lc_agent_name"):
        await asyncio.Event().wait()
    await queue.message_for_next_step()


class QueuedMessages(AgentMiddleware):
    """Adds the messages waiting in the session's queue before each model call.

    A step's tool calls have all been answered by then, so the message comes
    after their results, where every provider takes one. Several go in as one: of
    two user messages in a row a model may answer only the last. So one that comes
    before the agent has begun is added to the message that started the turn.
    """

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session

    async def abefore_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        queue = self._session.queue
        if not queue.for_next_step:
            return None
        await asyncio.sleep(_SETTLE)
        taken = [item.text for item in queue.take()]
        if not taken:
            return None
        for text in taken:
            # ``joined``: said during a turn, so it does not begin one.
            self._session.trace.append(MESSAGE_USER, {"content": text, "joined": True})
        last = state["messages"][-1]
        # A user message with a mark is not the user's: ``agent/recovery.py``.
        if isinstance(last, HumanMessage) and not last.additional_kwargs:
            said = HumanMessage(content="\n\n".join([last.text, *taken]), id=last.id)
        else:
            said = HumanMessage(content="\n\n".join(taken) + JOINED)
        update: dict[str, Any] = {
            "messages": [said],
            # Listed again, as for a prompt: a skill may have been added meanwhile.
            "skills_metadata": None,
        }
        if pinned := [name for text in taken for name in pinned_skill_names(text)]:
            # Read by the skills middleware, whose hook runs after this one.
            update["pinned_skills"] = pinned
        return update
