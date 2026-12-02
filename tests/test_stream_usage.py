"""A streamed reply's cache reads and thinking tokens survive langchain-core's stream bridge."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import _compat_bridge
from langchain_core.language_models._compat_bridge import achunks_to_events, chunks_to_events
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk

from makker.agent.stream_usage import enable_summed_stream_usage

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
SUMMED = {
    "input_tokens": 10424,
    "output_tokens": 145,
    "total_tokens": 10569,
    "input_token_details": {"cache_read": 8064},
    "output_token_details": {"reasoning": 96},
}


def _chunks() -> Iterator[ChatGenerationChunk]:
    for text, usage in zip(("10", "5"), USAGES, strict=True):
        yield ChatGenerationChunk(message=AIMessageChunk(content=text, usage_metadata=usage))


async def _achunks() -> AsyncIterator[ChatGenerationChunk]:
    for chunk in _chunks():
        yield chunk


def _usage(events: list[Any]) -> dict[str, Any]:
    return next(e["usage"] for e in events if e.get("event") == "message-finish")


async def test_stream_usage_details_are_added_up() -> None:
    enable_summed_stream_usage()
    assert _usage(list(chunks_to_events(_chunks()))) == SUMMED
    assert _usage([e async for e in achunks_to_events(_achunks())]) == SUMMED


def test_canary_the_stream_bridge_still_keeps_the_last_chunks_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When this fails, langchain-core adds up usage details on its own, and
    ``agent/stream_usage.py`` can go."""
    stock = getattr(_compat_bridge._accumulate_usage, "__wrapped__", None)
    if stock is not None:
        monkeypatch.setattr(_compat_bridge, "_accumulate_usage", stock)
    usage = _usage(list(chunks_to_events(_chunks())))
    assert usage["input_token_details"] == {"cache_read": 0}
    assert usage["output_token_details"] == {"reasoning": 0}


def test_build_agent_installs_the_summed_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent.builder import build_agent
    from makker.lab.fakes import FakeJulia, make_fake_adapter, make_scripted_model, scripted_final
    from makker.session import Session

    stock = getattr(_compat_bridge._accumulate_usage, "__wrapped__", None)
    if stock is not None:
        monkeypatch.setattr(_compat_bridge, "_accumulate_usage", stock)
    session = Session.create(
        julia=FakeJulia(), state_root=tmp_path, simulator=make_fake_adapter(tmp_path)
    )
    build_agent(session, model=make_scripted_model([scripted_final("done")]))
    assert _usage(list(chunks_to_events(_chunks()))) == SUMMED
