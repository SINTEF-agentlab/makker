"""Tests for agent builder helpers."""

from __future__ import annotations

import pytest

from makker.agent.builder import _fit_to_budget, register_provider_profiles
from makker.models import DEFAULT_MODEL, MODEL_ENV_VAR, resolve_model
from makker.models import model_profile as bundled_model_profile


@pytest.fixture(autouse=True)
def _provider_capabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    """Supply capabilities explicitly while constructing real provider models."""
    from makker import models
    from makker.agent import builder

    profiles = {
        f"{provider}:reasoning-test-model": {
            "reasoning_output": True,
            "temperature": False,
            "max_input_tokens": 131_072,
        }
        for provider in ("openai", "anthropic", "google_genai")
    }
    # Newer OpenAI reasoning models accept temperature too; the -chat hybrids
    # are told apart by name.
    profiles["openai:temperature-reasoning-test-model"] = {
        "reasoning_output": True,
        "temperature": True,
    }
    profiles["openai:hybrid-test-model-chat"] = {"reasoning_output": True, "temperature": True}
    # Older Claude models accept sampling settings and a thinking budget.
    profiles["anthropic:budget-test-model"] = {"reasoning_output": True, "temperature": True}
    profiles["google_genai:plain-test-model"] = {"reasoning_output": False}
    monkeypatch.setattr(builder, "model_profile", lambda model_id: profiles.get(model_id, {}))
    monkeypatch.setattr(models, "model_profile", builder.model_profile)
    monkeypatch.setattr(models, "_google_context_window", lambda name: None)


def test_the_model_is_fitted_to_its_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window goes into the model profile, where the stock summarizer reads its
    trigger, and on a small window the output limit and a thinking budget shrink
    to fit, so the summarizer's own input budget is the compaction point."""
    from makker.agent.builder import _resolve_model_for_agent
    from makker.context_budget import context_budget

    register_provider_profiles()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    model = _resolve_model_for_agent("anthropic:budget-test-model")
    model.profile = {"max_input_tokens": 32_768}
    budget = context_budget(None, model)
    _fit_to_budget(model, budget)
    assert model.profile["max_input_tokens"] == 32_768
    assert (model.max_tokens, model.thinking["budget_tokens"]) == (8_192, 4_096)
    # deepagents keeps 5% of the window and the output limit free.
    assert int(32_768 * 0.95) - model.max_tokens == budget.compact_at == 22_937
    # A large window leaves the limit alone, and adaptive thinking has no budget.
    adaptive = _resolve_model_for_agent("anthropic:reasoning-test-model")
    adaptive.profile = {"max_input_tokens": 200_000}
    _fit_to_budget(adaptive, context_budget(None, adaptive))
    assert adaptive.max_tokens == 24_000
    assert "budget_tokens" not in adaptive.thinking


def test_resolve_model_prefers_explicit() -> None:
    assert resolve_model("anthropic:claude-test") == "anthropic:claude-test"


def test_resolve_model_uses_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MODEL_ENV_VAR, "openai:gpt-custom")
    assert resolve_model(None) == "openai:gpt-custom"


def test_resolve_model_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MODEL_ENV_VAR, raising=False)
    assert resolve_model(None) == DEFAULT_MODEL


def test_resolve_model_explicit_beats_config_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MODEL_ENV_VAR, "openai:env")
    assert (
        resolve_model("anthropic:cli", workspace_model="x:ws", user_model="x:user")
        == "anthropic:cli"
    )


def test_resolve_model_workspace_beats_user_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MODEL_ENV_VAR, "openai:env")
    resolved = resolve_model(None, workspace_model="anthropic:ws", user_model="x:user")
    assert resolved == "anthropic:ws"


def test_resolve_model_for_agent_handles_ollama_and_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    from deepagents.profiles.harness.harness_profiles import _harness_profile_for_model
    from langchain_core.language_models import BaseChatModel

    from makker import ollama_client
    from makker.agent.builder import _resolve_model_for_agent

    register_provider_profiles()
    monkeypatch.setattr(ollama_client, "context_window", lambda name: 262144)
    monkeypatch.setattr(ollama_client, "num_ctx", lambda name, **kw: 65536)
    monkeypatch.setattr(ollama_client, "thinks", lambda name: True)
    monkeypatch.setattr(ollama_client, "host", lambda: "http://gpu:11434")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    # Every cloud model is built here, even one that wants no other argument:
    # the request timeout can only be set at construction, and without one the
    # client waits forever on a connection that died. Our harness profile
    # resolves for an instance just as it does for a spec string.
    for spec in ("google_genai:plain-test-model", "openai:plain-test-model"):
        built = _resolve_model_for_agent(spec)
        assert isinstance(built, BaseChatModel), spec
        assert _harness_profile_for_model(built, None).general_purpose_subagent.enabled is False
    # A version-tagged Ollama id (>1 colon) becomes a built instance whose context
    # is the size measured for this machine, and; crucially; our
    # harness profile now resolves for it (it does NOT for such a spec as a string).
    model = _resolve_model_for_agent("ollama:local-test-model:tag")
    from makker.agent.ollama import ChatOllamaParallelTools

    # Built so parallel tool calls stream as separate calls (tests/test_ollama_tool_calls.py).
    assert isinstance(model, ChatOllamaParallelTools)
    assert model.model == "local-test-model:tag"
    assert getattr(model, "num_ctx", None) == 65536
    assert getattr(model, "base_url", None) == "http://gpu:11434"
    # Thinking-capable local models get think mode requested explicitly, so
    # the thinking is separated instead of silently swallowing the turn.
    assert getattr(model, "reasoning", None) is True
    profile = _harness_profile_for_model(model, None)
    # Parallel tool calls are not suppressed per provider; no prompt suffix.
    assert not profile.system_prompt_suffix
    assert profile.general_purpose_subagent.enabled is False

    # A local model without the thinking capability keeps think mode unset.
    monkeypatch.setattr(ollama_client, "thinks", lambda name: False)
    model = _resolve_model_for_agent("ollama:plain-model")
    assert getattr(model, "reasoning", None) is None


def test_resolve_model_for_agent_enables_openai_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deepagents.profiles.harness.harness_profiles import _harness_profile_for_model
    from langchain_core.language_models import BaseChatModel

    from makker.agent.builder import _resolve_model_for_agent

    register_provider_profiles()
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    # A reasoning profile enables effort and summaries.
    model = _resolve_model_for_agent("openai:reasoning-test-model")
    assert isinstance(model, BaseChatModel)
    assert getattr(model, "reasoning", None) == {"effort": "medium", "summary": "auto"}
    assert getattr(model, "use_responses_api", None) is True
    profile = _harness_profile_for_model(model, None)
    assert profile.general_purpose_subagent.enabled is False
    # New reasoning models work before the provider's static profile catches up.
    for spec in (
        DEFAULT_MODEL,
        "openai:gpt-99-test-model",
        "openai:temperature-reasoning-test-model",
    ):
        newer = _resolve_model_for_agent(spec)
        assert isinstance(newer, BaseChatModel)
        assert getattr(newer, "reasoning", None) == {"effort": "medium", "summary": "auto"}
        assert getattr(newer, "use_responses_api", None) is True
    # Non-reasoning models are built too (for the request timeout) but are not
    # asked to reason, and neither are the -chat hybrids, whose API rejects
    # reasoning.effort.
    for spec in ("openai:plain-test-model", "openai:hybrid-test-model-chat"):
        plain = _resolve_model_for_agent(spec)
        assert isinstance(plain, BaseChatModel), spec
        assert getattr(plain, "reasoning", None) is None, spec


def test_resolve_model_for_agent_enables_anthropic_thinking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.language_models import BaseChatModel

    from makker.agent.builder import _resolve_model_for_agent

    register_provider_profiles()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    model = _resolve_model_for_agent("anthropic:budget-test-model")
    assert isinstance(model, BaseChatModel)
    assert getattr(model, "thinking", None) == {"type": "enabled", "budget_tokens": 10_000}
    assert getattr(model, "max_tokens", None) == 24_000
    # Models without sampling settings think adaptively, summarized to stay visible.
    adaptive = _resolve_model_for_agent("anthropic:reasoning-test-model")
    assert getattr(adaptive, "thinking", {})["type"] == "adaptive"
    assert getattr(adaptive, "max_tokens", None) == 24_000
    # A model the installed provider package has no profile for is still built
    # (every cloud request is bounded) but is not asked to think. A fictional id,
    # so the assertion can't be invalidated by the provider package later
    # learning a real model's profile.
    unknown = _resolve_model_for_agent("anthropic:unknown-test-model")
    assert isinstance(unknown, BaseChatModel)
    assert getattr(unknown, "thinking", None) is None


@pytest.mark.parametrize(
    ("model_id", "thinking"),
    [
        ("claude-haiku-4-5", "enabled"),
        ("claude-sonnet-4-6", "enabled"),
        ("claude-opus-4-7", "adaptive"),
        ("claude-sonnet-5", "adaptive"),
        ("claude-sonnet-5-5", "adaptive"),
        ("claude-haiku-5-5", "adaptive"),
        ("claude-opus-5-5", "adaptive"),
        ("claude-fable-5-2", "adaptive"),
    ],
)
def test_claude_requests_use_the_thinking_each_model_accepts(
    monkeypatch: pytest.MonkeyPatch, model_id: str, thinking: str
) -> None:
    """Against the bundled profiles: a budget where it is still accepted,
    adaptive thinking at the model's default effort everywhere else, which may
    leave out what it thought before the prompt or the tools changed."""
    from langchain_core.messages import HumanMessage

    from makker.agent import builder

    monkeypatch.setattr(builder, "model_profile", bundled_model_profile)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    # Building the request runs the client's own model checks, which raise for
    # a budget on Opus 5, Sonnet 5.5 and Fable.
    payload = builder._resolve_model_for_agent(f"anthropic:{model_id}")._get_request_payload(
        [HumanMessage("hi")]
    )
    assert payload["thinking"]["type"] == thinking
    if thinking == "adaptive":
        assert payload["thinking"] == {
            "type": "adaptive",
            "display": "summarized",
            "block_binding": {"prefix_mismatch_behavior": "drop_block"},
        }
        # The API takes that setting only with its beta header.
        assert payload["betas"] == ["thinking-binding-controls-2026-08-01"]
        assert "effort" not in payload.get("output_config", {})
    else:
        assert "betas" not in payload


def test_resolve_model_for_agent_bounds_cloud_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every cloud client is built with a request timeout.

    Without one it inherits httpx's "wait forever", so a connection that dies
    without closing leaves the turn running with nothing arriving and no way
    out but cancelling it. The timeout only reaches the client at construction,
    which is why this is asserted on the client and not on the model.
    """
    from makker.agent.builder import _resolve_model_for_agent

    for env_var, spec in (
        ("OPENAI_API_KEY", "openai:reasoning-test-model"),
        ("ANTHROPIC_API_KEY", "anthropic:reasoning-test-model"),
        ("GOOGLE_API_KEY", "google_genai:reasoning-test-model"),
    ):
        monkeypatch.setenv(env_var, "test-key")
        model = _resolve_model_for_agent(spec)
        # OpenAI and Anthropic hand it to an httpx client they own; Gemini
        # keeps it on the model and passes it per request.
        client = getattr(model, "root_client", None) or getattr(model, "_client", None)
        timeout = getattr(client, "timeout", None) if client is not None else None
        if timeout is None:
            timeout = getattr(model, "timeout", None)
        read = getattr(timeout, "read", timeout)
        assert read is not None and 0 < float(read) <= 600, f"{spec}: {timeout!r}"


def test_resolve_model_for_agent_builds_openrouter(monkeypatch: pytest.MonkeyPatch) -> None:
    from deepagents.profiles.harness.harness_profiles import _harness_profile_for_model

    from makker import models
    from makker.agent import builder
    from makker.agent.builder import _resolve_model_for_agent
    from makker.agent.openrouter import ChatOpenRouterWithToolImages

    register_provider_profiles()
    monkeypatch.setenv("OPENROUTER_API_KEY", "router-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("DEEPAGENTS_OPENROUTER_ALLOW_AZURE", raising=False)
    spec = "openrouter:vendor/reasoning-test-model"
    profile = {"reasoning_output": True, "max_input_tokens": 131_072}
    monkeypatch.setattr(builder, "model_profile", lambda name: profile if name == spec else {})
    monkeypatch.setattr(models, "model_profile", builder.model_profile)
    model = _resolve_model_for_agent(spec)
    assert isinstance(model, ChatOpenRouterWithToolImages)
    assert model.model_name == "vendor/reasoning-test-model"
    assert model.openrouter_api_key.get_secret_value() == "router-key"
    assert model.reasoning == {"effort": "medium", "summary": "auto"}
    assert model.request_timeout == 300_000  # milliseconds in the OpenRouter SDK
    assert model.client.sdk_configuration.timeout_ms == 300_000
    assert model.openrouter_provider == {"ignore": ["azure"]}
    assert _harness_profile_for_model(model, None).general_purpose_subagent.enabled is False

    def probe(value: str) -> str:
        """Return the given value."""
        return value

    bound = model.bind_tools([probe])
    assert bound.kwargs["tools"][0]["function"]["name"] == "probe"
    # Non-reasoning and unknown models still get a timeout, without extra reasoning.
    plain = _resolve_model_for_agent("openrouter:vendor/unknown:free")
    assert isinstance(plain, ChatOpenRouterWithToolImages)
    assert plain.model_name == "vendor/unknown:free"
    assert plain.reasoning is None
    assert plain.request_timeout == 300_000
    monkeypatch.delenv("OPENROUTER_API_KEY")
    assert _resolve_model_for_agent(spec) == spec


def test_resolve_model_for_agent_degrades_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reading the profile builds the model; with no key the spec string
    passes through unchanged instead of failing the agent build here."""
    from makker.agent.builder import _resolve_model_for_agent

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_ADMIN_KEY", raising=False)
    assert _resolve_model_for_agent("openai:reasoning-test-model") == "openai:reasoning-test-model"


def test_resolve_model_user_beats_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MODEL_ENV_VAR, "openai:env")
    assert resolve_model(None, user_model="openai:user") == "openai:user"


def test_resolve_model_for_agent_enables_gemini_thoughts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.language_models import BaseChatModel

    from makker.agent.builder import _resolve_model_for_agent

    register_provider_profiles()
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    # Bundled profile marks it a thinking model → thoughts made visible.
    model = _resolve_model_for_agent("google_genai:reasoning-test-model")
    assert isinstance(model, BaseChatModel)
    assert getattr(model, "include_thoughts", None) is True
    # No profile entry (newer than the package data) → treated as thinking.
    model = _resolve_model_for_agent("google_genai:unknown-test-model")
    assert isinstance(model, BaseChatModel)
    assert getattr(model, "include_thoughts", None) is True
    # An explicitly non-reasoning profile keeps thoughts disabled.
    legacy = _resolve_model_for_agent("google_genai:plain-test-model")
    assert isinstance(legacy, BaseChatModel)
    assert getattr(legacy, "include_thoughts", None) is not True


def test_agent_tool_surface_is_pinned(tmp_path) -> None:
    """Pin the tools the model is offered, and require a gate on each mutating one.

    The framework decides which file tools exist, so an upgrade can add one or
    stop installing one without a line of our code changing. Pinning the set
    turns either into a failure here instead of a surprise in a live session.
    """
    from makker.agent.approval import interrupt_on_config
    from makker.agent.builder import build_agent
    from makker.lab.fakes import (
        FakeJulia,
        make_scripted_model,
        scripted_final,
    )
    from makker.session import Session

    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    agent, _ = build_agent(session, model=make_scripted_model([scripted_final("done")]))
    names = set(agent.nodes["tools"].bound.tools_by_name)

    assert names == {
        # Ours.
        "run_julia",
        "reset_julia",
        "plot_julia",
        "recapture_julia_plot",
        "close_julia_plots",
        "show",
        "record_attempt",
        "write_report",
        "remember",
        # The framework's.
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "delete",
        "glob",
        "grep",
        "execute",
        "write_todos",
        # Only because the scripted model matches no harness profile, so the
        # stock general-purpose subagent survives; see the test below.
        "task",
    }
    # Everything that mutates the filesystem or spawns a process asks first
    # (`start_job` is there when the session keeps jobs, `add_plugin` when its
    # plugin list can change).
    assert {"write_file", "edit_file", "delete", "execute", "start_job", "add_plugin"} == set(
        interrupt_on_config()
    )
    # No tool reaches a person as its raw agent-facing id.
    from makker.tool_labels import tool_label

    assert [name for name in sorted(names) if tool_label(name) == name] == []


def test_agent_drops_delegation_without_a_subagent(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model our profile applies to is offered no ``task`` tool.

    The delegation tool exists only while some subagent does, and our profile
    turns the stock general-purpose one off. A model with no registered profile
    keeps it, so the surface a real session sees has to be pinned against a
    profiled model rather than a scripted one.
    """
    from makker.agent.builder import _resolve_model_for_agent, build_agent
    from makker.lab.fakes import FakeJulia
    from makker.session import Session

    register_provider_profiles()
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    agent, _ = build_agent(session, model=_resolve_model_for_agent("openai:reasoning-test-model"))
    assert "task" not in set(agent.nodes["tools"].bound.tools_by_name)


async def test_the_first_call_is_what_a_real_session_gets_and_stays_small(tmp_path) -> None:
    """What a model with our profile gets on its first call: no ``task``, the
    todo list's one text, ``execute`` on the user's machine, and a size that
    only grows on purpose (raise the budget when it does)."""
    import json
    from pathlib import Path

    from langchain_core.messages import HumanMessage
    from langchain_core.utils.function_calling import convert_to_openai_tool

    from makker.agent.builder import WRITE_TODOS_DESCRIPTION, build_agent
    from makker.lab.fakes import FakeJulia, ScriptedChatModel, scripted_final
    from makker.python.session import PythonRepl
    from makker.session import Session

    seen: dict = {}

    class Capture(ScriptedChatModel):
        def _get_ls_params(self, stop=None, **kwargs):  # a provider we register for
            return {**super()._get_ls_params(stop=stop, **kwargs), "ls_provider": "openai"}

        def bind_tools(self, tools, **_kwargs):  # type: ignore[override]
            seen["tools"] = tools
            return self

        def _generate(self, messages, *args, **kwargs):
            seen.setdefault("messages", messages)
            return super()._generate(messages, *args, **kwargs)

    register_provider_profiles()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    session = Session.create(
        julia=FakeJulia(), state_root=tmp_path / "state", workspace=workspace, surface="web"
    )
    session.python = PythonRepl(workspace, prepare=lambda w: (Path("python"), None))
    agent, _ = build_agent(session, model=Capture(responses=[scripted_final("hi")]), surface="web")
    await agent.ainvoke({"messages": [HumanMessage("hi")]})

    system = seen["messages"][0].text
    specs = {t.name: convert_to_openai_tool(t)["function"] for t in seen["tools"]}
    assert "task" not in specs
    assert specs["write_todos"]["description"] == WRITE_TODOS_DESCRIPTION
    assert "write_todos" not in system  # said once, in the tool
    assert "on the user's machine" in specs["execute"]["description"]
    # Characters / 4, the paths of this machine taken out.
    system = system.replace(str(workspace), "").replace(str(tmp_path), "")
    assert len(system) // 4 < 1_600
    assert sum(len(json.dumps(spec)) for spec in specs.values()) // 4 < 5_200
