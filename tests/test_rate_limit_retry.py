"""A model call refused for the provider's rate limit is tried again; other errors are not."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk

from makker.agent import rate_limit
from makker.agent.builder import build_agent
from makker.agent.rate_limit import rate_limited
from makker.agent.turns import TurnNote, TurnRunner, TurnTextDelta, TurnTextEnd
from makker.lab.fakes import FakeJulia, ScriptedChatModel, scripted_final
from makker.session import Session


class _Refused(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"status {status}")
        self.status_code = status


class _GoogleStyle(Exception):
    code = 429


class _RefusedFirst(ScriptedChatModel):
    """Refuses its first ``refusals`` calls with ``error``, then replays its script."""

    refusals: int = 1
    error: Any = None
    calls: int = 0

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.calls <= self.refusals:
            raise self.error
        return super()._generate(*args, **kwargs)


def test_what_counts_as_a_rate_limit() -> None:
    assert rate_limited(_Refused(429))  # OpenAI, Anthropic, OpenRouter, Ollama
    assert rate_limited(_GoogleStyle())
    wrapped = RuntimeError("model call failed")
    wrapped.__cause__ = _Refused(429)
    assert rate_limited(wrapped)
    assert not rate_limited(_Refused(500))
    assert not rate_limited(ValueError("bad request"))
    no_credit = _Refused(429)
    no_credit.code = "insufficient_quota"  # OpenAI: waiting does not help
    assert not rate_limited(no_credit)


def _session(tmp_path: Path) -> Session:
    return Session.create(julia=FakeJulia(), state_root=tmp_path)


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "_WAITS", (0.0, 0.0))


async def test_a_rate_limited_call_is_tried_again_and_says_so(tmp_path: Path) -> None:
    session = _session(tmp_path)
    model = _RefusedFirst(responses=[scripted_final("answered")], error=_Refused(429))
    agent, _ = build_agent(session, model=model)

    seen: list[Any] = []
    runner = TurnRunner(agent, thread_id=session.session_id)
    result = await runner.run_prompt("go", on_message=seen.append)

    assert model.calls == 2
    assert [e.text for e in seen if isinstance(e, TurnNote)] == [
        "The provider's rate limit is reached. Trying again in 0 s."
    ]
    assert "answered" in str(result.messages[-1].content)
    session.finalize()


class _BreaksOff(ScriptedChatModel):
    """Streams the start of a reply before it is refused, then a whole one."""

    calls: int = 0

    async def _astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        self.calls += 1
        for text in ("Hel",) if self.calls == 1 else ("Hello ", "there"):
            yield ChatGenerationChunk(message=AIMessageChunk(content=text))
        if self.calls == 1:
            raise _Refused(429)


async def test_a_new_attempt_is_not_added_to_a_reply_that_broke_off(tmp_path: Path) -> None:
    session = _session(tmp_path)
    agent, _ = build_agent(session, model=_BreaksOff(responses=[]))
    seen: list[Any] = []

    await TurnRunner(agent, thread_id="t").run_prompt("go", on_message=seen.append)

    assert seen == [
        TurnTextDelta("Hel"),
        TurnTextEnd(),
        TurnNote("The provider's rate limit is reached. Trying again in 0 s."),
        TurnTextDelta("Hello "),
        TurnTextDelta("there"),
        TurnTextEnd(),
    ]
    session.finalize()


async def test_other_errors_fail_at_once(tmp_path: Path) -> None:
    session = _session(tmp_path)
    model = _RefusedFirst(responses=[scripted_final("never")], error=_Refused(400))
    agent, _ = build_agent(session, model=model)

    with pytest.raises(_Refused):
        await TurnRunner(agent, thread_id=session.session_id).run_prompt("go")
    assert model.calls == 1
    session.finalize()
