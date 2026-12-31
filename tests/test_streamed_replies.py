"""What a provider streams reaches the conversation whole, and in a form that every
other provider can be sent: the user can switch a chat to another model."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import tool
from langchain_ollama import ChatOllama
from langgraph.checkpoint.memory import InMemorySaver

import _providers
from _providers import ANSWER, CALLS, PROVIDERS, SAID, SIGNATURE, THOUGHT, stand_in
from makker.agent.builder import build_agent
from makker.agent.turns import TurnReasoningDelta, TurnRunner, TurnTextDelta, TurnToolEvent
from makker.lab.fakes import FakeJulia, make_scripted_model, scripted_final, scripted_tool_call
from makker.plugins.base import Plugin
from makker.session import Session


@tool
def add(x: int) -> str:
    """Add one to x."""
    return f"{x} and one is {x + 1}"


@contextmanager
def _chat(
    tmp_path: Path, model: Any, saver: InMemorySaver | None = None, tool: Any = add
) -> Iterator[TurnRunner]:
    """A chat of the full agent on ``model``, which goes on from what ``saver`` holds."""
    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    plugin = Plugin(name="sums", tools=(lambda _session: tool,))
    try:
        agent, _ = build_agent(session, model=model, checkpointer=saver, plugins=[plugin])
        yield TurnRunner(agent, thread_id="t", trace=session.trace)
    finally:
        session.finalize()


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_reply_is_shown_and_saved_whole(tmp_path: Path, provider: str) -> None:
    seen: list[Any] = []
    with stand_in(provider) as (model, requests), _chat(tmp_path, model) as chat:
        result = await chat.run_prompt("go", on_message=seen.append)

    replies = [m for m in result.messages if isinstance(m, AIMessage)]
    assert [c["args"] for c in replies[0].tool_calls] == CALLS  # each call its own
    assert replies[-1].text == ANSWER
    # The same blocks from every provider, and nothing left out of them: what a
    # compaction keeps is decided by an estimate that counts only these.
    blocks = replies[0].content
    assert [b["type"] for b in blocks] == ["reasoning", "text", "tool_call", "tool_call"]
    assert (blocks[0]["reasoning"], blocks[1]["text"]) == (THOUGHT, SAID)
    assert [b["args"] for b in blocks[2:]] == CALLS
    assert count_tokens_approximately(replies[:1]) > len(THOUGHT) / 4

    assert "".join(e.text for e in seen if isinstance(e, TurnReasoningDelta)) == THOUGHT * 2
    assert "".join(e.text for e in seen if isinstance(e, TurnTextDelta)) == SAID + ANSWER
    calls = [(e.event, e.args) for e in seen if isinstance(e, TurnToolEvent)]
    assert [args for event, args in calls if event == "requested"] == CALLS
    assert [event for event, _ in calls].count("finished") == 2

    # The provider is sent its own thought back, signed if it signs them.
    sent = json.dumps(requests[1])
    if provider in ("anthropic", "openai", "gemini"):
        assert SIGNATURE in sent
    if provider in ("anthropic", "openai", "openrouter", "ollama"):
        assert THOUGHT in sent


@pytest.mark.parametrize("arguments", ['{"x": 1, "note": "cut sho', '{"x": 1}{"x": 2}'])
@pytest.mark.parametrize("provider", ["anthropic", "openai", "openrouter", "compatible"])
async def test_a_call_that_is_not_written_whole_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, arguments: str
) -> None:
    """LangChain would make ``{"x": 1}`` of both, and lose the rest without a word."""
    monkeypatch.setattr(_providers, "_arguments", lambda _args: arguments)
    seen: list[Any] = []
    with stand_in(provider) as (model, requests), _chat(tmp_path, model) as chat:
        result = await chat.run_prompt("go", on_message=seen.append)

    assert not [e for e in seen if isinstance(e, TurnToolEvent) and e.event == "finished"]
    assert json.dumps(requests[1]).count("could not be parsed") == len(CALLS)
    assert result.messages[-1].text == ANSWER


@pytest.mark.parametrize("slow", [1, 2])
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_results_are_sent_in_the_order_of_their_calls(
    tmp_path: Path, provider: str, slow: int
) -> None:
    """Gemini is sent no ids, so it would take one call's result for the other's."""

    @tool
    async def add(x: int) -> str:
        """Add one to x."""
        await asyncio.sleep(60 if x == slow else 0)
        return f"{x} and one is {x + 1}"

    # One that only reads, since other calls wait for those before them.
    add.metadata = {"mcp": {"tool": {"annotations": {"read_only_hint": True}}}}
    with (
        stand_in(provider) as (model, requests),
        _chat(tmp_path, model, InMemorySaver(), tool=add) as chat,
    ):
        turn = asyncio.create_task(chat.run_prompt("go"))
        async with asyncio.timeout(20):
            while not any(isinstance(m, ToolMessage) for m in await chat.messages()):
                await asyncio.sleep(0.01)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        await chat.run_prompt("again")

    sent = json.dumps(requests[-1])
    finished, stopped = sent.index(f"{3 - slow} and one is"), sent.index("did not complete")
    assert (finished < stopped) is (slow == 2)


async def test_nor_does_a_subagent_run_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_providers, "_arguments", lambda _args: '{"x": 1, "note": "cut sho')
    ran: list[int] = []

    @tool
    def add(x: int) -> str:
        """Add one to x."""
        ran.append(x)
        return str(x + 1)

    task = {"description": "add", "subagent_type": "helper"}
    main = make_scripted_model(
        [scripted_tool_call(tool_name="task", args=task), scripted_final("done")]
    )
    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    with stand_in("compatible") as (model, requests):
        helper = {
            "name": "helper",
            "description": "Adds.",
            "system_prompt": "Add.",
            "tools": [add],
            "model": model,
        }
        plugin = Plugin(name="sums", subagents=(lambda _session: helper,))
        agent, _ = build_agent(session, model=main, plugins=[plugin])
        result = await TurnRunner(agent, thread_id="t", trace=session.trace).run_prompt("go")
    session.finalize()
    assert requests and not ran
    assert result.messages[-1].text == "done"


@pytest.mark.parametrize("before", PROVIDERS)
async def test_a_chat_goes_on_with_another_provider(
    tmp_path: Path, before: str, caplog: pytest.LogCaptureFixture
) -> None:
    for after in PROVIDERS:
        saver = InMemorySaver()
        with stand_in(before) as (model, _), _chat(tmp_path, model, saver) as chat:
            await chat.run_prompt("go")
        with (
            stand_in(after, first=False) as (model, requests),
            _chat(tmp_path, model, saver) as chat,
        ):
            result = await chat.run_prompt("again")

        assert result.messages[-1].text == ANSWER
        sent = json.dumps(requests[0])
        for part in (SAID, "1 and one is 2", "2 and one is 3", ANSWER, "again"):
            assert part in sent, f"{after} was not sent {part!r}"
        if after != before:  # a thought that another provider signed is refused
            assert SIGNATURE not in sent
        if after == "anthropic" != before:  # so is one that is not signed
            assert '"thinking", "thinking"' not in sent
    assert "reasoning" not in caplog.text  # what is left out is not the user's to read of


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


async def test_usage_is_added_up_over_the_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def astream(self: Any, *args: Any, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        for text, usage in zip(("10", "5"), USAGES, strict=True):
            yield ChatGenerationChunk(message=AIMessageChunk(content=text, usage_metadata=usage))

    monkeypatch.setattr(ChatOllama, "_astream", astream)
    with _chat(tmp_path, ChatOllama(model="m")) as chat:
        reply = (await chat.run_prompt("go")).messages[-1]
    assert reply.text == "105"
    assert reply.usage_metadata == {
        "input_tokens": 10424,
        "output_tokens": 145,
        "total_tokens": 10569,
        "input_token_details": {"cache_read": 8064},
        "output_token_details": {"reasoning": 96},
    }
