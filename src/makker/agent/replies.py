"""How a model's reply is kept, whichever provider it comes from."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import contextmanager
from dataclasses import replace
from itertools import groupby
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    InvalidToolCall,
    ToolCallChunk,
    ToolMessage,
)
from langchain_core.runnables.config import (
    ensure_config,
    merge_configs,
    var_child_runnable_config,
)

from makker.agent.turns import TurnTextEnd

# It warns, on the user's terminal, of every thought it leaves out of a request:
# those of another provider, and Gemini's own that came without a signature.
logging.getLogger("langchain_google_genai._compat").setLevel(logging.ERROR)


class Replies(AgentMiddleware):
    """Keep each reply in LangChain's standard content blocks, with only whole calls
    in it, and end one that breaks off.

    A provider's own blocks are only its own: a chat the user moves to another model
    would send that one content it refuses. And some providers put the reasoning
    beside the content, where the estimate that decides what a compaction keeps does
    not count it.

    Innermost, so each attempt at a reply passes through here.
    """

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        messages = _in_call_order(request.messages)
        # What OpenAI's client says its provider is, for Azure and any other server too.
        if request.model._get_ls_params().get("ls_provider") in ("openai", "azure"):
            messages = [_for_openai(m) for m in messages]
        request = request.override(messages=messages)
        written = _Written()
        try:
            with _heard_by(written):
                response = await handler(request)
        except Exception:
            # What it had streamed is on the screen: a new attempt starts apart from it.
            request.runtime.stream_writer(TurnTextEnd())
            raise
        broken = _broken_calls(written.calls())
        result = [
            _without(broken, _standard(message)) if isinstance(message, AIMessage) else message
            for message in response.result
        ]
        return replace(response, result=result)


class _Written(AsyncCallbackHandler):
    """The calls of a reply as the model writes them."""

    ignore_chat_model = True  # its start, which would be handed the whole chat as text

    def __init__(self) -> None:
        self._chunks: list[AIMessageChunk] = []

    async def on_llm_new_token(self, token: str, *, chunk: Any = None, **kwargs: Any) -> None:
        message = getattr(chunk, "message", None)
        if isinstance(message, AIMessageChunk) and message.tool_call_chunks:
            self._chunks.append(
                AIMessageChunk(content="", tool_call_chunks=message.tool_call_chunks)
            )

    def calls(self) -> Sequence[ToolCallChunk]:
        if not self._chunks:
            return ()
        return (self._chunks[0] + self._chunks[1:]).tool_call_chunks


@contextmanager
def _heard_by(handler: AsyncCallbackHandler):
    config = merge_configs(ensure_config(), {"callbacks": [handler]})
    token = var_child_runnable_config.set(config)
    try:
        yield
    finally:
        var_child_runnable_config.reset(token)


def _broken_calls(calls: Sequence[ToolCallChunk]) -> dict[str | None, InvalidToolCall]:
    """The calls whose arguments are not whole, by id.

    LangChain makes arguments of any text it can close off: a reply that is cut short
    would run half its code, and of two calls written as one the second would be lost.
    """
    broken = {}
    for call in calls:
        try:
            json.loads(call["args"] or "{}")
        except ValueError:
            broken[call["id"]] = InvalidToolCall(
                type="invalid_tool_call",
                id=call["id"],
                name=call["name"],
                args=call["args"],
                error="Failed to parse tool call arguments as JSON",
            )
    return broken


def _without(broken: dict[str | None, InvalidToolCall], message: AIMessage) -> AIMessage:
    if not broken:
        return message
    return message.model_copy(
        update={
            "content": [
                broken.get(block["id"], block) if block["type"] == "tool_call" else block
                for block in message.content
            ],
            "tool_calls": [call for call in message.tool_calls if call["id"] not in broken],
            "invalid_tool_calls": list(broken.values()),
        }
    )


def _standard(message: AIMessage) -> AIMessage:
    """``message`` as a model with ``output_version="v1"`` returns it.

    Asking the models for it is not the same: they convert a reply chunk by chunk,
    and langchain-core then joins blocks that have the same number, such as a
    server's first tool call and the reasoning before it.
    """
    return message.model_copy(
        update={
            "content": message.content_blocks,
            "response_metadata": {**message.response_metadata, "output_version": "v1"},
        }
    )


def _for_openai(message: Any) -> Any:
    """``message`` without what only the provider it came from can read.

    A signed thought means nothing to another provider. The other clients leave it
    out, but OpenAI's sends it signature and all, and the API then refuses the chat.
    """
    if (
        not isinstance(message, AIMessage)
        or isinstance(message.content, str)
        or message.response_metadata.get("model_provider") == "openai"
    ):
        return message
    message = _standard(message)
    content = [
        {"type": "reasoning", "reasoning": block.get("reasoning", "")}
        if block["type"] == "reasoning"
        else block
        for block in message.content
        if block["type"] != "non_standard"
    ]
    return message.model_copy(update={"content": content})


def _in_call_order(messages: Sequence[Any]) -> list[Any]:
    """``messages`` with the results of each reply in the order of its calls.

    Gemini is not told which call a result is for, so it goes by the order. In a turn
    that was stopped, the calls that were cut short are answered ahead of the ones that
    had finished (``PatchToolCallsMiddleware``).
    """
    ordered: list[Any] = []
    for results, group in groupby(messages, lambda m: isinstance(m, ToolMessage)):
        run = list(group)
        if results and ordered and isinstance(ordered[-1], AIMessage):
            calls = [*ordered[-1].tool_calls, *ordered[-1].invalid_tool_calls]
            place = {call["id"]: n for n, call in enumerate(calls)}
            run.sort(key=lambda m: place.get(m.tool_call_id, len(place)))
        ordered += run
    return ordered
