"""``ask_user``: what only the user can answer, asked while a turn runs.

A question stops the turn the way an approval does (``agent/approval.py``), so it waits,
through a restart too, for whoever comes back to it. The front end hands over the answers
by way of the session (``Session.answers``) and lets the call go: the tool then runs and
returns them, and the trace has question and answer as it has any call and its result.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from makker.trace.schema import TOOL_CALL, TOOL_RESULT

if TYPE_CHECKING:
    from collections.abc import Iterable

    from langchain_core.tools import BaseTool

    from makker.session import Session
    from makker.trace import Event

ASK_USER = "ask_user"

# What the result begins with, and what stands for an answer the user did not give: they
# skipped it, or sent a message instead, which the agent gets with its next step
# (``agent/queued.py``). The web UI reads them as ``answers_in`` does (``webapp/src/ask.ts``).
ANSWERED = "The user answered."
_NONE = "(skipped: "
_SKIPPED = _NONE + "choose what you find most reasonable, and say what you chose)"
_WROTE = _NONE + "the user sent a message instead, which follows)"
_NOBODY = (
    "Nobody can answer now. Choose what you find most reasonable, go on, and say in your "
    "answer what you chose."
)
_RECOMMENDED = re.compile(r"\s*\(recommended\)\s*$", re.IGNORECASE)


class Option(BaseModel):
    label: str = Field(description="The answer, in a few words.")
    description: str = Field(
        default="", description="What it means or what follows from it, in one sentence."
    )

    @property
    def answer(self) -> str:
        """The label without the mark of what the agent recommends."""
        return _RECOMMENDED.sub("", self.label)

    @property
    def recommended(self) -> bool:
        return self.answer != self.label


class Question(BaseModel):
    question: str = Field(description="The whole question, for someone who has not followed you.")
    options: list[Option] = Field(
        default_factory=list,
        description="Two to four answers to choose from, each complete as it stands; none for a "
        "value or a name that only the user has. Where you would recommend one, it comes first and "
        "its label ends in (Recommended). The user can always write another answer.",
    )
    several: bool = Field(default=False, description="Whether more than one option can be chosen.")


_QUESTIONS = TypeAdapter(list[Question])


def questions_of(args: Any) -> list[Question]:
    """The questions of an ``ask_user`` call; none when it is not one that can be put."""
    try:
        return _QUESTIONS.validate_python(args["questions"])
    except (KeyError, TypeError, ValidationError):
        return []


def answers_in(args: Any, result: str) -> list[tuple[str, str | None]]:
    """What a finished call asked and the user answered, ``None`` where they skipped it.
    Empty when nobody was asked: the call failed, or there was nobody to answer."""
    if not result.startswith(ANSWERED):
        return []
    questions = [asked.question for asked in questions_of(args)]
    pairs, rest = [], result
    for question, following in zip(questions, [*questions[1:], None], strict=True):
        # The answer comes after an arrow, and goes on to the next question.
        rest = rest.partition(f"\n{question}\n→ ")[2]
        answer = rest.partition(f"\n{following}\n→ ")[0] if following else rest
        pairs.append((question, None if answer.startswith(_NONE) else answer))
    return pairs


def answered_in(events: Iterable[Event]) -> dict[str, list[tuple[str, str | None]]]:
    """What the agent asked and the user answered in ``events``, by the call that asked."""
    asked: dict[str, Any] = {}
    answered = {}
    for event in events:
        payload = event.payload
        if event.kind == TOOL_CALL and payload.get("name") == ASK_USER:
            asked[str(payload.get("id"))] = payload.get("args")
        elif event.kind == TOOL_RESULT and str(payload.get("tool_call_id")) in asked:
            call = str(payload["tool_call_id"])
            answered[call] = answers_in(asked[call], str(payload.get("content") or ""))
    return {call: answers for call, answers in answered.items() if answers}


def make_ask_user_tool(session: Session) -> BaseTool:
    # Not at the top: the web server reads the approvals, and with them this module,
    # before it has loaded LangChain.
    from makker.agent.tool_output import error_reply_tool

    @error_reply_tool
    async def ask_user(questions: Annotated[list[Question], Field(min_length=1)]) -> str:
        """Ask the user, and wait for the answer. For what only they know or must decide and what
        changes the result: a value missing from what they gave you, a goal that can be read in
        two ways, a choice between routes that cost or show something different. Ask early, before
        the work that rests on it, and put what you need in one call. What you can look up,
        compute or try yourself, do. What hardly changes the result, choose, and say so.
        """
        if session.answers is None:
            return _NOBODY
        none = _WROTE if session.queue.for_next_step else _SKIPPED
        lines = [ANSWERED]
        for asked in questions:
            lines += [asked.question, f"→ {session.answers.get(asked.question) or none}"]
        return "\n".join(lines)

    return ask_user
