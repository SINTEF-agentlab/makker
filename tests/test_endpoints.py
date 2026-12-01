"""OpenAI-compatible endpoints the user configures in ``providers.toml``."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessageChunk

from makker import endpoints, models
from makker.context_budget import ASSUMED_WINDOW, context_budget
from makker.endpoints import providers_path

_FILE = """
[idun]
base_url = "https://llm.example.org/v1/"
label = "IDUN"

[idun.models."moonshotai/Kimi-K2.6"]
max_input_tokens = 174762
max_output_tokens = 87381
supports_vision = true

[idun.models."openai/gpt-oss-120b"]
max_input_tokens = 87380
supports_vision = false

[my-lab]
base_url = "http://localhost:8000/v1"

[openai]
base_url = "https://elsewhere.example.org/v1"

[no-url]
label = "nothing to reach"
"""


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """The file above, and servers that answer nothing (no network in tests)."""
    providers_path().write_text(_FILE, encoding="utf-8")
    monkeypatch.setattr(endpoints, "_get", lambda url, key: None)
    endpoints._models.cache_clear()
    endpoints._model_info.cache_clear()


def test_endpoints_come_from_the_file(configured: None) -> None:
    found = endpoints.endpoints()
    # A built-in provider's name, or a table without a URL, is no endpoint.
    assert set(found) == {"idun", "my-lab"}
    idun = found["idun"]
    assert (idun.base_url, idun.label, idun.key_env_var) == (
        "https://llm.example.org/v1",
        "IDUN",
        "IDUN_API_KEY",
    )
    assert found["my-lab"].key_env_var == "MY_LAB_API_KEY"
    assert idun.models["openai/gpt-oss-120b"] == {"max_input_tokens": 87380, "image_inputs": False}


def test_a_model_id_names_the_endpoint(configured: None) -> None:
    info = models.provider_info("idun:moonshotai/Kimi-K2.6")
    assert info is not None and info.base_url == "https://llm.example.org/v1"
    assert info.key_env_var == "IDUN_API_KEY"
    assert "IDUN_API_KEY" in models.provider_key_vars()
    assert models.provider_info("openai:gpt-6.2-sol") is models.PROVIDERS["openai"]


def test_the_window_comes_from_the_file(configured: None) -> None:
    assert context_budget("idun:openai/gpt-oss-120b").window == 87380
    # A model the file and the server say nothing of runs at the assumed window.
    assert context_budget("idun:unlisted").window == ASSUMED_WINDOW


def test_the_server_fills_in_what_the_file_leaves_out(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: dict[str, Any] = {
        "https://llm.example.org/v1/models": {
            "data": [{"id": "moonshotai/Kimi-K2.6"}, {"id": "Qwen/Qwen3-Embedding-8B"}]
        },
        "https://llm.example.org/v1/model/info": {
            "data": [
                {
                    "model_name": "moonshotai/Kimi-K2.6",
                    "model_info": {"max_input_tokens": 1, "max_output_tokens": 2, "mode": "chat"},
                },
                {"model_name": "Qwen/Qwen3-Embedding-8B", "model_info": {"mode": "embedding"}},
            ]
        },
    }
    monkeypatch.setattr(endpoints, "_get", lambda url, key: served.get(url))
    idun = endpoints.endpoints()["idun"]
    # The file wins over the server, and the server fills the rest.
    assert endpoints.model_profile(idun, "moonshotai/Kimi-K2.6") == {
        "max_input_tokens": 174762,
        "max_output_tokens": 87381,
        "image_inputs": True,
    }
    assert endpoints.served_models(idun) == ["moonshotai/Kimi-K2.6"]


def test_the_menu_offers_the_models_the_file_names(configured: None) -> None:
    models.discover_models.cache_clear()
    try:
        offered = {m.id: m.window for m in models.discover_models()["idun"]}
    finally:
        models.discover_models.cache_clear()
    assert offered == {"idun:moonshotai/Kimi-K2.6": 174762, "idun:openai/gpt-oss-120b": 87380}


def test_the_session_model_reaches_the_endpoint(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent.builder import _resolve_model_for_agent
    from makker.agent.openai_compatible import ChatOpenAICompatible

    monkeypatch.setenv("IDUN_API_KEY", "sk-test")
    model = _resolve_model_for_agent("idun:openai/gpt-oss-120b")
    assert isinstance(model, ChatOpenAICompatible)
    assert (model.model_name, model.openai_api_base) == (
        "openai/gpt-oss-120b",
        "https://llm.example.org/v1",
    )
    assert model.openai_api_key.get_secret_value() == "sk-test"
    # A text-only model says so, and the agent sends it a note in place of an image.
    assert model.profile["image_inputs"] is False
    # A server that takes no key gets a placeholder the client accepts.
    keyless = _resolve_model_for_agent("my-lab:qwen")
    assert keyless.openai_api_key.get_secret_value() == "none"


def test_the_reasoning_a_server_sends_is_kept(configured: None) -> None:
    from makker.agent.openai_compatible import ChatOpenAICompatible
    from makker.trace.messages import reasoning_to_str

    model = ChatOpenAICompatible(model="m", base_url="http://localhost:8000/v1", api_key="x")
    whole = model._create_chat_result(
        {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": "105",
                        "reasoning_content": "Sum them.",
                    },
                }
            ],
        }
    )
    assert reasoning_to_str(whole.generations[0].message.content_blocks) == "Sum them."

    def delta(**fields: str) -> AIMessageChunk:
        chunk = {"choices": [{"index": 0, "delta": {"role": "assistant", **fields}}]}
        generation = model._convert_chunk_to_generation_chunk(chunk, AIMessageChunk, None)
        assert generation is not None
        return generation.message

    streamed = delta(reasoning="Sum ") + delta(reasoning="them.") + delta(content="105")
    assert reasoning_to_str(streamed.content_blocks) == "Sum them."
    assert streamed.text == "105"


def test_the_eval_names_an_endpoint_as_inspect_does(configured: None) -> None:
    from makker.eval.solver import inspect_model, makker_model

    assert inspect_model("idun:moonshotai/Kimi-K2.6") == "openai-api/idun/moonshotai/Kimi-K2.6"
    assert makker_model("openai-api/idun/moonshotai/Kimi-K2.6") == "idun:moonshotai/Kimi-K2.6"
    assert makker_model("openai-api/elsewhere/model") is None
