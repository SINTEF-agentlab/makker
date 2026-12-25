"""What a model is sent of the replies another provider's model wrote."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage


class Replies(AgentMiddleware):
    """Let a chat go on when the user moves it to an OpenAI model.

    A signed thought means nothing to another provider. The other clients leave it
    out, but OpenAI's sends it signature and all, and the API then refuses the chat.
    """

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        # What OpenAI's client says its provider is, for Azure and any other server too.
        if request.model._get_ls_params().get("ls_provider") in ("openai", "azure"):
            request = request.override(messages=[_for_openai(m) for m in request.messages])
        return await handler(request)


def _for_openai(message: Any) -> Any:
    """``message`` without what only the provider it came from can read."""
    if (
        not isinstance(message, AIMessage)
        or isinstance(message.content, str)
        or message.response_metadata.get("model_provider") == "openai"
    ):
        return message
    content = [
        {"type": "reasoning", "reasoning": block.get("reasoning", "")}
        if block["type"] == "reasoning"
        else block
        for block in message.content_blocks
        if block["type"] != "non_standard"
    ]
    metadata = {**message.response_metadata, "output_version": "v1"}
    return message.model_copy(update={"content": content, "response_metadata": metadata})
