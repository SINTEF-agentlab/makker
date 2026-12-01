"""A model call refused for the provider's rate limit is tried again; other errors are not."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from makker.agent import builder
from makker.agent.builder import _rate_limited, build_agent
from makker.agent.turns import TurnRunner
from makker.lab.fakes import FakeJulia, ScriptedChatModel, make_fake_adapter, scripted_final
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
    assert _rate_limited(_Refused(429))  # OpenAI, Anthropic, OpenRouter, Ollama
    assert _rate_limited(_GoogleStyle())
    wrapped = RuntimeError("model call failed")
    wrapped.__cause__ = _Refused(429)
    assert _rate_limited(wrapped)
    assert not _rate_limited(_Refused(500))
    assert not _rate_limited(ValueError("bad request"))


def _session(tmp_path: Path) -> Session:
    adapter = make_fake_adapter(tmp_path)
    return Session.create(julia=FakeJulia(), state_root=tmp_path, simulator=adapter)


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        builder, "_RATE_LIMIT_RETRY", {"max_retries": 2, "initial_delay": 0.0, "jitter": False}
    )


async def test_a_rate_limited_call_is_tried_again(tmp_path: Path) -> None:
    session = _session(tmp_path)
    model = _RefusedFirst(responses=[scripted_final("answered")], error=_Refused(429))
    agent, _ = build_agent(session, model=model)

    result = await TurnRunner(agent, thread_id=session.session_id).run_prompt("go")

    assert model.calls == 2
    assert "answered" in str(result.messages[-1].content)
    session.finalize()


async def test_other_errors_fail_at_once(tmp_path: Path) -> None:
    session = _session(tmp_path)
    model = _RefusedFirst(responses=[scripted_final("never")], error=_Refused(400))
    agent, _ = build_agent(session, model=model)

    with pytest.raises(_Refused):
        await TurnRunner(agent, thread_id=session.session_id).run_prompt("go")
    assert model.calls == 1
    session.finalize()
