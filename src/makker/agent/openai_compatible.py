"""The chat model for an OpenAI-compatible endpoint the user configured."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI

# What the messages name as their provider. LangChain reads a message's content
# blocks with the named provider's translator, and OpenAI's leaves out the reasoning
# below; a name without one gets the general reading, which keeps it (as for
# OpenRouter's, DeepSeek's and Ollama's messages).
_MODEL_PROVIDER = "openai_compatible"


class ChatOpenAICompatible(ChatOpenAI):
    """``ChatOpenAI`` that keeps the reasoning an OpenAI-compatible server sends.

    ``ChatOpenAI`` reads only OpenAI's own fields. vLLM, SGLang, Ollama and LiteLLM
    gateways send a model's reasoning beside its reply, as ``reasoning_content`` or
    ``reasoning``; it is put where LangChain reads reasoning from
    (``additional_kwargs["reasoning_content"]``), so it shows as other providers' does.
    """

    def _create_chat_result(self, response: Any, generation_info: dict | None = None) -> ChatResult:
        result = super()._create_chat_result(response, generation_info)
        data = response if isinstance(response, Mapping) else response.model_dump()
        for generation, choice in zip(result.generations, data.get("choices") or (), strict=False):
            message = generation.message
            message.response_metadata["model_provider"] = _MODEL_PROVIDER
            if reasoning := _reasoning(choice.get("message")):
                message.additional_kwargs["reasoning_content"] = reasoning
        return result

    def _convert_chunk_to_generation_chunk(
        self, chunk: dict, default_chunk_class: type, base_generation_info: dict | None
    ) -> ChatGenerationChunk | None:
        generation = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if generation is None:
            return None
        generation.message.response_metadata["model_provider"] = _MODEL_PROVIDER
        choices = chunk.get("choices") or chunk.get("chunk", {}).get("choices") or ()
        if choices and (reasoning := _reasoning(choices[0].get("delta"))):
            generation.message.additional_kwargs["reasoning_content"] = reasoning
        return generation


def _reasoning(message: Any) -> str:
    if not isinstance(message, Mapping):
        return ""
    value = message.get("reasoning_content") or message.get("reasoning")
    return value if isinstance(value, str) else ""
