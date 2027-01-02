"""OpenAI-compatible endpoints the user configures in ``providers.toml``."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessageChunk

from makker import endpoints, models
from makker.context_budget import ASSUMED_WINDOW, context_budget
from makker.credentials import user_env_path
from makker.endpoints import providers_path

_FILE = """
[gateway]
base_url = "https://llm.example.org/v1/"
label = "Gateway"

[gateway.models."moonshotai/Kimi-K2.6"]
max_input_tokens = 174762
max_output_tokens = 87381
supports_vision = true

[gateway.models."openai/gpt-oss-120b"]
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
    endpoints._answers.clear()


def test_endpoints_come_from_the_file(configured: None) -> None:
    found = endpoints.endpoints()
    # A built-in provider's name, or a table without a URL, is no endpoint.
    assert set(found) == {"gateway", "my-lab"}
    gateway = found["gateway"]
    assert (gateway.base_url, gateway.label, gateway.key_env_var) == (
        "https://llm.example.org/v1",
        "Gateway",
        "GATEWAY_API_KEY",
    )
    assert found["my-lab"].key_env_var == "MY_LAB_API_KEY"
    assert gateway.models["openai/gpt-oss-120b"] == {
        "max_input_tokens": 87380,
        "image_inputs": False,
    }


def test_a_model_id_names_the_endpoint(configured: None) -> None:
    info = models.provider_info("gateway:moonshotai/Kimi-K2.6")
    assert info is not None and info.base_url == "https://llm.example.org/v1"
    assert info.key_env_var == "GATEWAY_API_KEY"
    assert "GATEWAY_API_KEY" in models.provider_key_vars()
    assert models.provider_info("openai:gpt-6.2-sol") is models.PROVIDERS["openai"]


def test_the_window_comes_from_the_file(configured: None) -> None:
    assert context_budget("gateway:openai/gpt-oss-120b").window == 87380
    # A model the file and the server say nothing of runs at the assumed window.
    assert context_budget("gateway:unlisted").window == ASSUMED_WINDOW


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
    gateway = endpoints.endpoints()["gateway"]
    # The file wins over the server, and the server fills the rest.
    assert endpoints.model_profile(gateway, "moonshotai/Kimi-K2.6") == {
        "max_input_tokens": 174762,
        "max_output_tokens": 87381,
        "image_inputs": True,
    }
    assert endpoints.served_models(gateway) == ["moonshotai/Kimi-K2.6"]


def test_the_menu_offers_the_models_the_file_names(configured: None) -> None:
    offered = {m.id: m.window for m in models.discover_models()["gateway"]}
    assert offered == {"gateway:moonshotai/Kimi-K2.6": 174762, "gateway:openai/gpt-oss-120b": 87380}


def test_the_session_model_reaches_the_endpoint(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent.builder import _resolve_model_for_agent
    from makker.agent.openai_compatible import ChatOpenAICompatible

    monkeypatch.setenv("GATEWAY_API_KEY", "sk-test")
    model = _resolve_model_for_agent("gateway:openai/gpt-oss-120b")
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


async def test_compact_uses_the_model_the_session_runs_on(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LangChain cannot make one of the endpoint's name."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from makker.agent import summarization

    class Built(Exception):
        """Raised with the model, in place of the summary."""

    def build(_self: Any, model: Any, **_kwargs: Any) -> None:
        raise Built(model)

    monkeypatch.setattr(summarization.SummarizationMiddleware, "__init__", build)
    state = SimpleNamespace(values={})
    agent = SimpleNamespace(aget_state=AsyncMock(return_value=state), aupdate_state=AsyncMock())
    with pytest.raises(Built) as built:
        await summarization.compact_thread(agent, thread_id="t", model="my-lab:qwen", backend=None)
    (model,) = built.value.args
    assert (model.model_name, model.openai_api_base) == ("qwen", "http://localhost:8000/v1")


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

    assert (
        inspect_model("gateway:moonshotai/Kimi-K2.6") == "openai-api/gateway/moonshotai/Kimi-K2.6"
    )
    assert makker_model("openai-api/gateway/moonshotai/Kimi-K2.6") == "gateway:moonshotai/Kimi-K2.6"
    assert makker_model("openai-api/elsewhere/model") is None


def test_saving_an_endpoint_keeps_the_rest_of_the_file(configured: None) -> None:
    providers_path().write_text(_FILE + '\n[gateway.notes]\nkept = "yes"\n', encoding="utf-8")
    endpoints.save_endpoint(
        "lab",
        "http://localhost:8000/v1/",
        {"qwen": {"max_input_tokens": 32768, "supports_vision": False, "max_output_tokens": None}},
        label="Lab",
    )
    found = endpoints.endpoints()
    assert found["lab"].base_url == "http://localhost:8000/v1"
    assert found["lab"].models == {"qwen": {"max_input_tokens": 32768, "image_inputs": False}}
    assert found["gateway"].models["moonshotai/Kimi-K2.6"]["max_input_tokens"] == 174762
    assert 'kept = "yes"' in providers_path().read_text(encoding="utf-8")

    assert endpoints.remove_endpoint("lab") and "lab" not in endpoints.endpoints()
    assert not endpoints.remove_endpoint("lab")


@pytest.mark.parametrize(
    ("name", "url"),
    [
        ("openai", "https://x.org/v1"),
        ("google", "https://x.org/v1"),
        ("Bad Name", "https://x.org/v1"),
        ("lab", "ftp://x.org"),
    ],
)
def test_an_endpoint_needs_a_free_name_and_an_http_address(
    configured: None, name: str, url: str
) -> None:
    with pytest.raises(ValueError):
        endpoints.save_endpoint(name, url, {})


def test_a_file_that_does_not_parse_is_not_overwritten(configured: None) -> None:
    providers_path().write_text("[gateway\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid TOML"):
        endpoints.save_endpoint("lab", "http://localhost:8000/v1", {})
    assert providers_path().read_text(encoding="utf-8") == "[gateway\n"


class _Response:
    def __init__(self, status: int, data: Any = None) -> None:
        self.status_code, self._data = status, data

    def json(self) -> Any:
        return self._data


def test_discovery_and_probe_agree_on_a_mixed_catalog(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = endpoints.endpoints()["gateway"]
    listing = {
        "data": [
            {"id": "plain"},
            {
                "id": "vendor/chat",
                "supports_function_calling": True,
                "input_modalities": ["Image", "Text"],
            },
            {"id": "voice", "output_modalities": ["audio"]},
            {"id": "transcribe", "input_modalities": ["audio"]},
            {"id": "embed", "supports_function_calling": False, "output_modalities": ["text"]},
            {"id": "batch", "category_type": "Batch", "supports_function_calling": True},
            {"id": "responses", "supported_endpoint_types": ["openai-response"]},
            {"id": "both", "supported_endpoint_types": ["openai-response", "openai"]},
            {"id": "unknown", "input_modalities": None, "output_modalities": []},
            {"id": "no-tools"},
            {"id": "rerank", "supports_function_calling": True},
        ]
    }
    info = {
        "data": [
            {"model_name": "no-tools", "model_info": {"supports_function_calling": False}},
            {"model_name": "rerank", "model_info": {"mode": "rerank"}},
        ]
    }
    monkeypatch.setattr(endpoints, "_request", lambda url, key: _Response(200, listing))
    monkeypatch.setattr(
        endpoints, "_get", lambda url, key: info if "model/info" in url else listing
    )
    expected = ["plain", "vendor/chat", "both", "unknown"]
    assert endpoints.served_models(gateway) == expected
    assert [m["id"] for m in endpoints.probe(gateway.base_url, "key")] == expected


def test_probing_says_why_a_server_lists_nothing(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(url: str, key: str) -> Any:
        raise OSError("no route")

    monkeypatch.setattr(endpoints, "_request", unreachable)
    with pytest.raises(ValueError, match="Could not reach"):
        endpoints.probe("https://llm.example.org/v1", "sk")
    monkeypatch.setattr(endpoints, "_request", lambda url, key: _Response(401))
    with pytest.raises(ValueError, match="did not accept the key"):
        endpoints.probe("https://llm.example.org/v1", "sk")

    listing = {"data": [{"id": "moonshotai/Kimi-K2.6"}, {"id": "Qwen/Qwen3-Embedding-8B"}]}
    info = {
        "data": [
            {"model_name": "moonshotai/Kimi-K2.6", "model_info": {"supports_vision": True}},
            {"model_name": "Qwen/Qwen3-Embedding-8B", "model_info": {"mode": "embedding"}},
        ]
    }
    monkeypatch.setattr(endpoints, "_request", lambda url, key: _Response(200, listing))
    monkeypatch.setattr(endpoints, "_get", lambda url, key: info if "model/info" in url else None)
    assert endpoints.probe("https://llm.example.org/v1/", "sk") == [
        {"id": "moonshotai/Kimi-K2.6", "supports_vision": True}
    ]


def _client() -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from makker.interfaces.server.routes.models import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app, base_url="http://127.0.0.1:8765")


_HERE = {"origin": "http://127.0.0.1:8765"}


def test_providers_are_changed_only_from_this_computer(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LAB_API_KEY", "")  # restored after the test: saving sets it
    client = _client()
    body = {"name": "lab", "base_url": "http://localhost:8000/v1", "key": "sk-lab"}
    # Another page, or none: an endpoint is where a saved key is sent.
    elsewhere = {"origin": "https://evil.example"}
    assert client.post("/providers", json=body).status_code == 403
    assert client.post("/providers", json=body, headers=elsewhere).status_code == 403
    assert client.delete("/providers/gateway").status_code == 403

    assert client.post("/providers", json=body, headers=_HERE).status_code == 200
    import os

    assert os.environ.get("LAB_API_KEY") == "sk-lab"
    listed = {p["name"]: p for p in client.get("/providers").json()["providers"]}
    assert (
        listed["lab"]["key_set"] and listed["gateway"]["models"][0]["id"] == "moonshotai/Kimi-K2.6"
    )
    # Its key goes with it.
    assert client.delete("/providers/lab", headers=_HERE).status_code == 200
    assert "LAB_API_KEY" not in os.environ
    assert "LAB_API_KEY" not in user_env_path().read_text(encoding="utf-8")


def test_a_moved_endpoint_needs_its_key_again(configured: None) -> None:
    client = _client()
    moved = {"name": "gateway", "base_url": "https://elsewhere.example.org/v1"}
    response = client.post("/providers", json=moved, headers=_HERE)
    assert response.status_code == 400 and "key again" in response.json()["detail"]
    assert endpoints.endpoints()["gateway"].base_url == "https://llm.example.org/v1"


def test_doctor_checks_that_the_endpoint_serves_the_model(
    configured: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli import doctor

    monkeypatch.setenv("GATEWAY_API_KEY", "sk")
    monkeypatch.setattr(endpoints, "probe", lambda url, key: [{"id": "moonshotai/Kimi-K2.6"}])
    report = doctor._Report()
    doctor._check_model_and_key(report, "gateway:moonshotai/Kimi-K2.6")
    doctor._check_model_and_key(report, "gateway:openai/gpt-oss-120b")
    out = capsys.readouterr().out
    assert "serves moonshotai/Kimi-K2.6" in out
    assert "does not list openai/gpt-oss-120b" in out

    def refused(url: str, key: str) -> Any:
        raise ValueError("https://llm.example.org/v1 did not accept the key.")

    monkeypatch.setattr(endpoints, "probe", refused)
    doctor._check_model_and_key(doctor._Report(), "gateway:moonshotai/Kimi-K2.6")
    assert "did not accept the key" in capsys.readouterr().out


def test_inspect_finds_an_endpoint_named_its_own_way(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``inspect eval --model openai-api/<name>/<model>``, run directly rather than
    through ``makker eval``, reads the endpoint's address from ``<NAME>_BASE_URL``."""
    from inspect_ai.model import get_model

    from makker.eval.solver import load_eval_credentials

    monkeypatch.setenv("GATEWAY_API_KEY", "sk-test")
    # Recorded, so it is unset again after the test; the loader sets it.
    monkeypatch.setenv("GATEWAY_BASE_URL", "")
    monkeypatch.delenv("GATEWAY_BASE_URL")
    load_eval_credentials()
    assert get_model("openai-api/gateway/vendor/model-a", memoize=False)
