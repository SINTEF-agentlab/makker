"""Run one full Makker session per Inspect sample.

The solver builds the same stack a real session uses (workspace, Julia
kernel, :class:`Session`, ``build_agent``, ``TurnRunner``), with the eval's
``--model`` as the session's model: Makker builds and calls it itself, with the
settings, limits and client a session has, and charges each call to the sample
so Inspect's token limits and usage figures still apply. Each sample runs with
the settings a new user has, not those saved in the app. Only an endpoint Makker
has no provider for is reached through Inspect's ``agent_bridge`` instead (see
:func:`makker_model`). Scorers grade through the sample store, which records
where the session's workspace and trace database ended up (see
:data:`STORE_WORKSPACE`, :data:`STORE_TRACE_DB`).

Sample metadata understood by the solver:

- ``fixtures``: mapping of workspace-relative path -> file content, written
  before the turn starts.
- ``needs_env``: instantiate the simulator's Julia environment in the
  workspace first (slow on a cold depot; off by default).
- ``needs_display``: start a managed virtual display so GLMakie plotting
  works headless.
- ``context_window``: run the agent as if its model had this many tokens of
  context (as a user who chose that context size), so that a task of ordinary
  length fills it, and offloading and compaction happen as they do late in a
  long session.
- ``answer``: mapping of key -> what the value is. The prompt then asks for a
  final ``ANSWER: {...}`` line holding them, which the value scorers read
  (see :mod:`makker.eval.answer`).
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import uuid
from collections.abc import Mapping
from contextvars import ContextVar
from functools import partial
from itertools import chain
from pathlib import Path
from typing import Any

from inspect_ai.agent import AgentState, agent_bridge
from inspect_ai.model import (
    ChatMessage,
    ChatMessageAssistant,
    ChatMessageTool,
    ChatMessageUser,
    Content,
    ContentReasoning,
    ContentText,
    ModelOutput,
    ModelUsage,
    get_model,
)

# Private: how Inspect charges a call it makes, which ``_UsageCharge`` does for Makker's.
from inspect_ai.model._model import record_and_check_model_usage
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.tool import ToolCall
from inspect_ai.util import LimitExceededError
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult
from langchain_core.tracers.context import register_configure_hook

STORE_WORKSPACE = "jutul/workspace"
STORE_TRACE_DB = "jutul/trace_db"
STORE_SESSION_ID = "jutul/session_id"
STORE_OUTPUT_DIR = "jutul/output_dir"
STORE_RUNCONFIG = "jutul/runconfig"

# The context size to run every sample at, as a user who chose it; and, for an
# endpoint Makker has no provider for, that it takes no images ("1"), which the
# agent cannot learn through the bridge. Set by `makker eval --context-window /
# --text-only`, or directly for `inspect eval`.
TARGET_WINDOW_ENV = "MAKKER_EVAL_CONTEXT_WINDOW"
TARGET_TEXT_ONLY_ENV = "MAKKER_EVAL_TEXT_ONLY"

# Inspect's names for Makker's providers, where they differ.
_INSPECT_PROVIDERS = {"google_genai": "google"}

# One session at a time: the workspace root is process-global state
# (``paths.set_workspace_root``), so concurrent samples would race on it.
_SESSION_LOCK = asyncio.Lock()


def load_eval_credentials() -> None:
    """Load provider keys the way the app does (cwd ``.env``, then the global one).

    Call at task-module import time: Inspect resolves the eval's model (and
    checks its key) before any solver runs.
    """
    from makker.credentials import load_user_credentials

    load_user_credentials()


def makker_model(inspect_model: str) -> str | None:
    """The Makker model id for an Inspect model name, ``None`` when Makker has no
    provider for it (a self-hosted endpoint, ``openai-api/<service>/<model>``)."""
    from makker.models import PROVIDERS

    provider, _, name = inspect_model.partition("/")
    ours = {theirs: ours for ours, theirs in _INSPECT_PROVIDERS.items()}.get(provider, provider)
    return f"{ours}:{name}" if ours in PROVIDERS and name else None


def inspect_model(model_id: str) -> str:
    """Inspect's name for a Makker model id."""
    provider, _, name = model_id.partition(":")
    return f"{_INSPECT_PROVIDERS.get(provider, provider)}/{name}"


def _bridge_model() -> Any:
    """The model instance the agent calls for an endpoint Makker has no provider for.

    The literal model name ``inspect`` is what the agent bridge intercepts, and
    Inspect's own client for the target answers; the API key only has to satisfy
    the client constructor. The Anthropic client's plain ``messages.create`` calls
    are what the bridge understands best. Streaming is disabled because the bridge
    rejects streaming requests; the agent's event stream still works, the HTTP
    call just resolves in one piece.
    """
    from langchain.chat_models import init_chat_model

    model = init_chat_model(
        "anthropic:inspect", disable_streaming=True, api_key="inspect-agent-bridge"
    )
    model.__class__ = type(f"Bridged{type(model).__name__}", (_AnthropicShaped, type(model)), {})
    return model


def _target_window() -> int | None:
    """The target's input window from ``TARGET_WINDOW_ENV``, or ``None`` (assumed)."""
    value = os.environ.get(TARGET_WINDOW_ENV, "")
    return int(value) if value.isdigit() and int(value) > 0 else None


# What the bridge's Anthropic-format reply puts in place of the text of a turn
# that only calls tools.
_BRIDGE_NO_CONTENT = "(no content)"


class _AnthropicShaped:
    """Keep what the Anthropic-shaped bridge adds out of what other targets see.

    Requests: each middleware adds its own block to the system prompt, and the
    bridge makes each block a system message. An OpenAI-compatible endpoint gets
    them as they are, and chat templates that allow one system message, first,
    reject the request (Qwen's: "System message must be at the beginning").

    Replies: a turn that only calls tools comes back with the text "(no content)".
    Kept, it is replayed with every later request, and models copy it as their
    final answer.
    """

    def _get_request_payload(self, *args: Any, **kwargs: Any) -> dict:
        payload = super()._get_request_payload(*args, **kwargs)  # type: ignore[misc]
        system = payload.get("system")
        if isinstance(system, list) and all(block.get("type") == "text" for block in system):
            payload["system"] = "\n\n".join(block["text"] for block in system)
        return payload

    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        result = await super()._agenerate(*args, **kwargs)  # type: ignore[misc]
        for generation in result.generations:
            message = generation.message
            if isinstance(message.content, list):
                message.content = [
                    block
                    for block in message.content
                    if not (
                        isinstance(block, dict)
                        and block.get("type") == "text"
                        and block.get("text", "").strip() == _BRIDGE_NO_CONTENT
                    )
                ]
            elif message.content.strip() == _BRIDGE_NO_CONTENT:
                message.content = ""
        return result


# The bridge annotates assistant text with internal capsules that must not
# reach scorers: a <content-internal> metadata tag, and (for Gemini) a redacted
# <think> reasoning signature. Both carry base64 a number-extracting check would
# happily mine digits out of, so they are stripped before the answer is graded.
_INTERNAL_RE = re.compile(
    r"<content-internal>.*?</content-internal>|<think\b[^>]*>.*?</think>",
    re.DOTALL,
)


def _final_text(messages: list[Any]) -> str:
    """Text of the last assistant message, flattened from content blocks."""
    for message in reversed(messages):
        if getattr(message, "type", None) != "ai":
            continue
        content = message.content
        if isinstance(content, str):
            return _INTERNAL_RE.sub("", content).strip()
        if isinstance(content, list):
            parts = [
                part.get("text", "") if isinstance(part, dict) else str(part) for part in content
            ]
            return _INTERNAL_RE.sub("", "\n".join(p for p in parts if p)).strip()
        return _INTERNAL_RE.sub("", str(content)).strip()
    return ""


# Simulators whose golden env has been built or re-resolved by this process;
# the alignment check runs once per run, not once per sample.
_ALIGNED_ENVS: set[str] = set()


def _golden_env(adapter: Any, simulator: str) -> Path:
    """A prepared workspace env for this simulator, built once and kept aligned.

    Instantiating a simulator env from scratch takes minutes; one prepared
    copy lives under the Makker home (``eval-envs/<sim>``) and each
    sample starts from a copy of it. Copying preserves mtimes, so the
    precompile marker stays current and the per-sample env prep is a cheap
    reconcile instead of a full instantiate.

    Envs carry no version pins, so a cached copy freezes whatever upstream
    served when it was built and would silently grade against old versions
    after a new release. On its first use in a run, a cached env is therefore
    re-resolved against the registry (``update_env``); if that fails, the run
    fails rather than grade a misaligned environment.

    The golden is then brought fully current once with ``prepare_workspace_env``
    (the normal launch reconcile): the in-env Makker runtime is refreshed and
    marked, and the env precompiled. Without this, a golden whose warm-source
    marker is stale (e.g. cached before the runtime changed) makes *every*
    per-sample copy re-copy the runtime and re-bake the env — turning a one-time
    cost into a per-sample one. Aligning the golden lets each copy's reconcile be
    the intended cheap no-op.
    """
    from makker.paths import state_home
    from makker.simulators.env_setup import (
        _workspace_env_lock,
        bootstrap_workspace,
        prepare_workspace_env,
        update_env,
    )

    golden = state_home() / "eval-envs" / simulator
    env = golden / ".makker" / "julia-env"
    if not (env / "Manifest.toml").exists():
        golden.mkdir(parents=True, exist_ok=True)
        bootstrap_workspace(adapter, workspace=golden, precompile=True)
    elif simulator not in _ALIGNED_ENVS:
        with _workspace_env_lock(golden):
            update_env(env)
    if simulator not in _ALIGNED_ENVS:
        prepare_workspace_env(adapter, workspace=golden, julia_project=env, sim_name=simulator)
    _ALIGNED_ENVS.add(simulator)
    return env


async def _run_makker_session(
    *,
    simulator: str,
    prompt: str,
    fixtures: Mapping[str, str],
    needs_env: bool,
    needs_display: bool,
    scratch: Path,
    store: Any,
    target: str | None,
    ground_truth: str | None = None,
    context_window: int | None = None,
) -> tuple[str, list[Any]]:
    """Run the sample's turn; its final text and the conversation.

    ``target`` is the Makker model id the session runs on, ``None`` for an
    endpoint reached through the bridge (the caller enters it).
    """
    from makker.paths import set_workspace_root
    from makker.simulators import registry
    from makker.trace.schema import EVAL_TARGET

    adapter = registry.get(simulator)
    workspace = scratch / "workspace"
    workspace.mkdir(parents=True)
    for rel, content in fixtures.items():
        path = workspace / rel.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    set_workspace_root(workspace)

    julia_project = None
    if needs_env:
        import shutil

        from makker.simulators.env_setup import prepare_workspace_env
        from makker.workspace import resolve_julia_project

        julia_project = resolve_julia_project(workspace)
        if julia_project == workspace / ".makker" / "julia-env":
            golden = await asyncio.to_thread(_golden_env, adapter, simulator)
            await asyncio.to_thread(shutil.copytree, golden, julia_project, dirs_exist_ok=True)
        await asyncio.to_thread(
            prepare_workspace_env,
            adapter,
            workspace=workspace,
            julia_project=julia_project,
            sim_name=simulator,
        )

    from makker.eval.runconfig import build_runconfig

    store.set(STORE_RUNCONFIG, build_runconfig(adapter, julia_project=julia_project))

    # Persist the session trace to a discoverable eval workspace under the state
    # home (not the temp scratch, which is cleaned up) so eval runs — where the
    # answer is known and silent failures matter most — can be reviewed afterwards
    # with `makker review`. Only the trace persists; the workspace and
    # artifacts stay in scratch.
    from makker.paths import eval_sessions_state_root
    from makker.session_host import SessionHost

    # The shared bootstrap, parameterized for a hermetic run: the env was
    # prepared above (golden copy), no ambient entry-point capabilities, no
    # background warm-up competing with the sample's own Julia work, and a
    # virtual display only when the task declares it needs one.
    window = min(filter(None, (context_window, _target_window())), default=None)
    model: Any = target
    if target is None:
        model = _bridge_model()
        # Makker knows nothing of this endpoint: the context budget reads the
        # instance's window from its profile, and the agent replaces images with a
        # note for a model whose profile refuses them.
        profile = dict(model.profile or {})
        if window:
            profile["max_input_tokens"] = window
        if os.environ.get(TARGET_TEXT_ONLY_ENV) == "1":
            profile["image_inputs"] = False
        if profile:
            model.profile = profile
    _use_sample_settings(scratch / "config.toml", target, window)
    try:
        host = await SessionHost.start(
            simulator=adapter,
            surface="tui",
            model=model,
            approval_mode="auto",
            workspace=workspace,
            state_root=eval_sessions_state_root(simulator),
            julia_project=julia_project,
            ephemeral_memory=True,
            user_skills=False,
            prepare_env=False,
            discover=False,
            warmup=False,
            virtual_display=needs_display,
        )
        try:
            store.set(STORE_WORKSPACE, str(workspace))
            store.set(STORE_TRACE_DB, str(host.session.state_dir / "trace.sqlite"))
            store.set(STORE_SESSION_ID, host.session.session_id)
            store.set(STORE_OUTPUT_DIR, str(host.session.output_dir))
            # Record the known answer so a later review can judge the result against
            # ground truth, the sharpest signal an eval run offers.
            if ground_truth:
                host.session.trace.append(EVAL_TARGET, {"expected": ground_truth})
            if target is None:
                # The bridge charges the calls it answers itself.
                result = await host.runner.run_prompt(prompt)
            else:
                charge = _UsageCharge()
                token = _CHARGE.set(charge)
                try:
                    result = await host.runner.run_prompt(prompt, on_message=charge.check)
                finally:
                    _CHARGE.reset(token)
                charge.check()
        finally:
            await host.aclose()
    finally:
        from makker.paths import set_user_config_path

        set_user_config_path(None)

    if result.interrupts:
        return "[eval-error] the turn paused for tool approval in auto mode", result.messages
    return _final_text(result.messages), result.messages


def _use_sample_settings(path: Path, target: str | None, window: int | None) -> None:
    """Give the sample the user config of a new user, with its context size chosen.

    The session reads its model settings (effort, output and context size) and its
    compaction point from the user config, as in the app. The sample's own file
    keeps the user's saved choices out of the score, and leaves them untouched.
    """
    from makker.model_settings import ModelSettings, save_settings
    from makker.paths import set_user_config_path

    set_user_config_path(path)
    if target is not None and window:
        save_settings(target, ModelSettings(context=window))


class _UsageCharge(BaseCallbackHandler):
    """Charge each model call of a session to the Inspect sample.

    What Inspect does for the calls it answers itself: the call's tokens count in
    the log's usage and cost, and against the sample's token limit. Every model
    call counts, the agent's and a compaction's summary alike. A limit passed
    inside a call would reach the agent as the model's error, so it is held and
    raised from the turn's next event (``check``) instead.
    """

    run_inline = True

    def __init__(self) -> None:
        self.exceeded: LimitExceededError | None = None

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        for generation in chain.from_iterable(response.generations):
            usage = getattr(getattr(generation, "message", None), "usage_metadata", None)
            if not usage:
                continue
            try:
                record_and_check_model_usage(get_model(), inspect_usage(usage))
            except LimitExceededError as exc:
                self.exceeded = self.exceeded or exc

    def check(self, _event: Any = None) -> None:
        if self.exceeded is not None:
            raise self.exceeded


# The sample's charge, which every model call made while it is set reports to.
_CHARGE: ContextVar[_UsageCharge | None] = ContextVar("makker_eval_charge", default=None)
register_configure_hook(_CHARGE, inheritable=True)


def inspect_usage(usage: Mapping[str, Any]) -> ModelUsage:
    """A LangChain usage record in Inspect's terms, whose input leaves out the
    tokens read from or written to the prompt cache (LangChain's counts them)."""
    cache_read = (usage.get("input_token_details") or {}).get("cache_read") or 0
    cache_write = (usage.get("input_token_details") or {}).get("cache_creation") or 0
    return ModelUsage(
        input_tokens=max(0, usage.get("input_tokens", 0) - cache_read - cache_write),
        output_tokens=usage.get("output_tokens", 0),
        total_tokens=usage.get("total_tokens", 0),
        input_tokens_cache_read=cache_read or None,
        input_tokens_cache_write=cache_write or None,
        reasoning_tokens=(usage.get("output_token_details") or {}).get("reasoning"),
    )


def _inspect_messages(messages: list[Any]) -> list[ChatMessage]:
    """The session's conversation as an Inspect log holds one: what each side said,
    the reasoning shown, and the tool calls with their results, as text."""
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from makker.agent.tool_output import normalize_tool_output
    from makker.trace.messages import content_to_str, reasoning_to_str

    converted: list[ChatMessage] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            converted.append(ChatMessageUser(content=content_to_str(message.content)))
        elif isinstance(message, AIMessage):
            blocks = message.content_blocks
            content: list[Content] = []
            if reasoning := reasoning_to_str(blocks):
                content.append(ContentReasoning(reasoning=reasoning))
            content.append(ContentText(text=content_to_str(blocks)))
            calls = [
                ToolCall(id=call["id"] or "", function=call["name"], arguments=call["args"])
                for call in message.tool_calls
            ]
            converted.append(ChatMessageAssistant(content=content, tool_calls=calls or None))
        elif isinstance(message, ToolMessage):
            converted.append(
                ChatMessageTool(
                    content=normalize_tool_output(message.content),
                    tool_call_id=message.tool_call_id,
                    function=message.name,
                )
            )
    return converted


def answer_instruction(keys: Mapping[str, str] | None) -> str:
    """The answer-line request for a sample that names its values, else nothing."""
    from makker.eval import answer

    return answer.instruction(keys) if keys else ""


@solver
def makker_solver(simulator: str = "jutuldarcy") -> Solver:
    """Solve each sample by handing it to a fresh Makker session."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        fixtures = state.metadata.get("fixtures", {})
        needs_env = bool(state.metadata.get("needs_env", False))
        needs_display = bool(state.metadata.get("needs_display", False))
        sim = state.metadata.get("simulator", simulator)
        scratch = Path(tempfile.gettempdir()) / "makker-eval" / uuid.uuid4().hex[:8]
        scratch.mkdir(parents=True)

        target = makker_model(str(get_model()))
        run = partial(
            _run_makker_session,
            simulator=sim,
            prompt=state.input_text + answer_instruction(state.metadata.get("answer")),
            fixtures=fixtures,
            needs_env=needs_env,
            needs_display=needs_display,
            scratch=scratch,
            store=state.store,
            target=target,
            ground_truth=state.metadata.get("expected"),
            context_window=state.metadata.get("context_window"),
        )
        async with _SESSION_LOCK:
            if target is None:
                # The bridge tracks the conversation it answers.
                agent_state = AgentState(messages=list(state.messages))
                async with agent_bridge(agent_state):
                    final, _ = await run()
                state.messages = agent_state.messages
            else:
                final, messages = await run()
                state.messages = _inspect_messages(messages)

        # The completion graded by scorers is the agent's own final message.
        state.output = ModelOutput.from_content(model=get_model().name, content=final)
        return state

    return solve
