"""What a provider streams reaches the conversation whole: each tool call as its own,
and the tokens of every chunk counted."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.messages.tool import tool_call
from langchain_core.outputs import ChatGenerationChunk
from langchain_ollama import ChatOllama

from makker.agent.builder import build_agent
from makker.agent.turns import TurnRunner, TurnToolEvent
from makker.lab.fakes import FakeJulia
from makker.session import Session

# Two calls as Ollama streams them: each whole, in its own chunk, with no index.
CALLS = [("ls", {"path": "/"}), ("run_julia", {"code": "1 + 1"})]

# Usage as langchain-google-genai streams a Gemini reply: per-chunk deltas, the
# second chunk with zeros for the details the first one carried (from a real call).
USAGES = [
    {
        "input_tokens": 10424,
        "output_tokens": 142,
        "total_tokens": 10566,
        "input_token_details": {"cache_read": 8064},
        "output_token_details": {"reasoning": 96},
    },
    {
        "input_tokens": 0,
        "output_tokens": 3,
        "total_tokens": 3,
        "input_token_details": {"cache_read": 0},
        "output_token_details": {"reasoning": 0},
    },
]


async def _turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *replies: list[AIMessageChunk]
) -> tuple[list[AIMessage], list[Any]]:
    """A turn in which the model streams these replies: its messages, and what was seen."""
    left = iter(replies)

    async def astream(self: Any, *args: Any, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        for chunk in next(left):
            yield ChatGenerationChunk(message=chunk)

    monkeypatch.setattr(ChatOllama, "_astream", astream)
    session = Session.create(julia=FakeJulia(answers={"1 + 1": "2"}), state_root=tmp_path)
    seen: list[Any] = []
    try:
        agent, _ = build_agent(session, model=ChatOllama(model="qwen3.8:27b"))
        runner = TurnRunner(agent, thread_id="t", trace=session.trace)
        result = await runner.run_prompt("go", on_message=seen.append)
    finally:
        session.finalize()
    return [m for m in result.messages if isinstance(m, AIMessage)], seen


async def test_parallel_calls_without_an_index_stay_separate(tmp_path: Path, monkeypatch) -> None:
    calls = [
        AIMessageChunk(content="", tool_calls=[tool_call(name=name, args=args, id=name)])
        for name, args in CALLS
    ]
    messages, seen = await _turn(tmp_path, monkeypatch, calls, [AIMessageChunk(content="done")])
    assert [(c["name"], c["args"]) for c in messages[0].tool_calls] == CALLS
    ended = {e.tool_name for e in seen if isinstance(e, TurnToolEvent) and e.event == "finished"}
    assert ended == {"ls", "run_julia"}


async def test_usage_is_added_up_over_the_chunks(tmp_path: Path, monkeypatch) -> None:
    chunks = [
        AIMessageChunk(content=text, usage_metadata=usage)
        for text, usage in zip(("10", "5"), USAGES, strict=True)
    ]
    (reply,), _ = await _turn(tmp_path, monkeypatch, chunks)
    assert reply.content == "105"
    assert reply.usage_metadata == {
        "input_tokens": 10424,
        "output_tokens": 145,
        "total_tokens": 10569,
        "input_token_details": {"cache_read": 8064},
        "output_token_details": {"reasoning": 96},
    }
