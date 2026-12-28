"""Run one full Makker session per Inspect sample.

The solver builds the same stack a real session uses (workspace, Julia
kernel, :class:`Session`, ``build_agent``, ``TurnRunner``), with the eval's
``--model`` as the session's model: Makker builds and calls it itself, with the
settings, limits and client a session has, and charges each call to the sample
so Inspect's token limits and usage figures still apply. Each sample runs with
the settings a new user has, not those saved in the app. A model Makker has no
provider for is refused (see :func:`makker_model`). Scorers grade through the
sample store, which records where the session's workspace and trace database
ended up (see :data:`STORE_WORKSPACE`, :data:`STORE_TRACE_DB`).

Sample metadata understood by the solver:

- ``plugins``: the plugins the sample's folder lists, as a project's
  ``plugins`` key does (by name or path), in place of the solver's. ``[]`` is a
  session without any.
- ``fixtures``: mapping of workspace-relative path -> file content, written
  before the turn starts.
- ``needs_env``: make the project's Julia environment first, with the packages
  its plugins bring (slow on a cold depot; off by default). Without it, Julia
  runs on the base packages alone.
- ``needs_display``: start a managed virtual display so GLMakie plotting
  works headless.
- ``context_window``: run the agent as if its model had this many tokens of
  context (as a user who chose that context size), so that a task of ordinary
  length fills it, and offloading and compaction happen as they do late in a
  long session.
- ``answer``: mapping of key -> what the value is. The prompt then asks for a
  final ``ANSWER: {...}`` line holding them, which the value scorers read
  (see :mod:`makker.eval.answer`).
- ``fixture_files``: mapping of workspace-relative path -> a file to copy there,
  for inputs that are not text.
- ``needs_browser``: open the session's web UI in a browser no one sees, so that the
  agent can use the pages it shows (:mod:`makker.eval.browser`).
- ``page_checks``: mapping of name -> ``{"page": file, "script": JavaScript}``, run on
  the page once the turn has ended, for ``page_value_close``.
- ``trigger``: ``{"skill": name, "calls": n}`` for a trigger test. The turn stops
  once the agent reads that skill, or after ``n`` model calls without it.

Every sample records which skills the agent read, or the prompt called up with
``/name`` (:data:`STORE_SKILLS_USED`), and how long its turn took
(:data:`STORE_TURN_SECONDS`). ``makker eval --skill`` and ``--without-skill``
change the skills every sample loads (:data:`SKILLS_ENV`, :data:`SKILLS_OFF_ENV`).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
import time
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from itertools import chain
from pathlib import Path
from typing import Any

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

from makker.agent.turns import final_assistant_text

STORE_WORKSPACE = "jutul/workspace"
STORE_TRACE_DB = "jutul/trace_db"
STORE_SESSION_ID = "jutul/session_id"
STORE_OUTPUT_DIR = "jutul/output_dir"
STORE_RUNCONFIG = "jutul/runconfig"
# The skills the agent read in the sample, or its prompt called up with ``/name``.
STORE_SKILLS_USED = "makker/skills_used"
# How long the sample's turn took, in seconds: the agent's work, without the
# environment and session setup before it.
STORE_TURN_SECONDS = "makker/turn_seconds"
# What each of the sample's ``page_checks`` came to.
STORE_PAGES = "makker/pages"

# The context size to run every sample at, as a user who chose it. Set by
# `makker eval --context-window`, or directly for `inspect eval`.
TARGET_WINDOW_ENV = "MAKKER_EVAL_CONTEXT_WINDOW"

# The front end every sample runs on (one of ``EVAL_SURFACES``), which sets the
# agent's display guidance and how its plots are made. Set by `makker eval --surface`.
SURFACE_ENV = "MAKKER_EVAL_SURFACE"

# Skill folders to test, each one skill's folder, joined with ``os.pathsep``. Every
# sample loads a copy of each after the bundled skills, so one with a bundled
# skill's name replaces it. Set by `makker eval --skill`.
SKILLS_ENV = "MAKKER_EVAL_SKILLS"

# Skills every sample runs with turned off, by name, comma-separated: the switch a
# user flips. Set by `makker eval --without-skill`.
SKILLS_OFF_ENV = "MAKKER_EVAL_SKILLS_OFF"

# The label the skills under test are listed under in the agent's prompt: the one
# a user's own skills have, so the agent meets the skill as it would in use.
UNDER_TEST = "User"

# Model calls a trigger test waits for the agent to read the skill.
TRIGGER_CALLS = 4

# The plugins a sample's folder lists when neither it nor its task names any: the
# benchmark's, so its scores compare from one release to the next.
DEFAULT_PLUGINS = ("jutuldarcy",)

# Inspect's names for Makker's providers, where they differ.
_INSPECT_PROVIDERS = {"google_genai": "google"}

# One session at a time: the workspace root is process-global state
# (``paths.set_workspace_root``), so concurrent samples would race on it.
_SESSION_LOCK = asyncio.Lock()


def load_eval_credentials() -> None:
    """Load provider keys the way the app does (cwd ``.env``, then the global one),
    and each configured endpoint's address, which Inspect reads for
    ``openai-api/<name>/<model>`` from ``<NAME>_BASE_URL``.

    Call at task-module import time: Inspect resolves the eval's model (and
    checks its key) before any solver runs.
    """
    from makker.credentials import load_user_credentials
    from makker.endpoints import endpoints

    load_user_credentials()
    for endpoint in endpoints().values():
        os.environ.setdefault(endpoint.base_url_env_var, endpoint.base_url)


def makker_model(inspect_model: str) -> str | None:
    """The Makker model id for an Inspect model name, ``None`` when Makker has no
    provider for it. A configured endpoint is Inspect's ``openai-api/<name>/<model>``."""
    from makker.models import providers

    provider, _, name = inspect_model.partition("/")
    if provider == "openai-api":
        provider, _, name = name.partition("/")
    ours = {theirs: ours for ours, theirs in _INSPECT_PROVIDERS.items()}.get(provider, provider)
    return f"{ours}:{name}" if ours in providers() and name else None


def inspect_model(model_id: str) -> str:
    """Inspect's name for a Makker model id."""
    from makker.models import provider_info

    provider, _, name = model_id.partition(":")
    if (info := provider_info(model_id)) is not None and info.base_url:
        return f"openai-api/{provider}/{name}"
    return f"{_INSPECT_PROVIDERS.get(provider, provider)}/{name}"


def _target_window() -> int | None:
    """The context size chosen for every sample (``TARGET_WINDOW_ENV``), or ``None``."""
    value = os.environ.get(TARGET_WINDOW_ENV, "")
    return int(value) if value.isdigit() and int(value) > 0 else None


def _surface() -> str:
    """The surface samples run on, from ``SURFACE_ENV``."""
    from makker.surfaces import EVAL_SURFACES

    surface = os.environ.get(SURFACE_ENV) or EVAL_SURFACES[0]
    if surface not in EVAL_SURFACES:
        raise ValueError(f"{SURFACE_ENV}={surface!r} is not one of {', '.join(EVAL_SURFACES)}")
    return surface


def _skills_off() -> list[str]:
    """The skills to turn off in every sample (``SKILLS_OFF_ENV``)."""
    return [name.strip() for name in os.environ.get(SKILLS_OFF_ENV, "").split(",") if name.strip()]


def _copy_skills_under_test(into: Path) -> list[str]:
    """Copy the skills under test (``SKILLS_ENV``) into ``into``; their names.

    A copy keeps the sample to the skill as it was when the run started, in a folder
    with no other skill in it, and leaves out its tests (``evals/``), whose expected
    answers the agent must not find.
    """
    import shutil

    from makker.agent.skills import read_skill

    names: list[str] = []
    for folder in filter(None, os.environ.get(SKILLS_ENV, "").split(os.pathsep)):
        skill = read_skill(Path(folder) / "SKILL.md")
        if skill.error is not None:
            raise ValueError(f"{SKILLS_ENV}: {folder}: {skill.error}")
        if skill.name in names:
            raise ValueError(f"{SKILLS_ENV}: two skills under test are named {skill.name}")
        top = Path(folder)
        shutil.copytree(
            top,
            into / skill.name,
            ignore=lambda where, _names, top=top: ["evals"] if Path(where) == top else [],
        )
        names.append(skill.name)
    return names


def skill_read(tool_name: str, args: Mapping[str, Any] | None) -> str | None:
    """The skill a tool call reads, by its folder's name, if it reads a ``SKILL.md``."""
    import re

    if tool_name != "read_file" or not args:
        return None
    parts = re.split(r"[\\/]", str(args.get("file_path") or ""))
    return parts[-2] if len(parts) > 1 and parts[-1] == "SKILL.md" and parts[-2] else None


class _SkillWatch:
    """The skills the agent reads, seen in the tool calls it makes.

    For a trigger test (``stop``: ``{"skill": name, "calls": n}``) it also says
    when the turn has shown what it can: the agent read that skill, or made ``n``
    model calls without it.
    """

    def __init__(self, stop: Mapping[str, Any] | None = None) -> None:
        self.read: list[str] = []
        self.calls = 0
        self.stopped = False
        self._skill = stop.get("skill") if stop else None
        self._limit = int(stop.get("calls") or TRIGGER_CALLS) if stop else 0

    def see(self, event: Any) -> bool:
        """Note ``event``; whether the turn can stop now."""
        from makker.agent.turns import TurnSubagentEvent, TurnTextEnd, TurnToolEvent
        from makker.trace.schema import TOOL_CALL

        name = None
        if isinstance(event, TurnToolEvent) and event.event == "requested":
            name = skill_read(event.tool_name, event.args)
        elif isinstance(event, TurnSubagentEvent) and event.event.kind == TOOL_CALL:
            call = event.event.payload
            name = skill_read(str(call.get("name")), call.get("args"))
        elif isinstance(event, TurnTextEnd):
            self.calls += 1
        if name and name not in self.read:
            self.read.append(name)
        if self._skill is None:
            return False
        return self._skill in self.read or self.calls >= self._limit


async def _run_makker_session(
    *,
    plugins: Sequence[str],
    prompt: str,
    fixtures: Mapping[str, str],
    needs_env: bool,
    needs_display: bool,
    scratch: Path,
    store: Any,
    target: str,
    ground_truth: str | None = None,
    context_window: int | None = None,
    fixture_files: Mapping[str, str] | None = None,
    trigger: Mapping[str, Any] | None = None,
    needs_browser: bool = False,
    page_checks: Mapping[str, Mapping[str, str]] | None = None,
) -> tuple[str, list[Any]]:
    """Run the sample's turn on the Makker model ``target``; its final text and
    the conversation. ``plugins`` is the plugin list of the sample's folder."""
    import shutil

    from makker.eval.browser import check_page, in_browser
    from makker.paths import set_workspace_root
    from makker.plugins import environments
    from makker.trace.schema import EVAL_TARGET
    from makker.workspace import change_workspace_config

    workspace = scratch / "workspace"
    workspace.mkdir(parents=True)
    entries = tuple(dict.fromkeys(plugins))
    if entries:
        with change_workspace_config(workspace) as config:
            config["plugins"] = list(entries)
    for rel, content in fixtures.items():
        path = workspace / rel.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for rel, source in (fixture_files or {}).items():
        path = workspace / rel.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, path)
    set_workspace_root(workspace)

    # A copy of what the machine has prepared, as for any project: with the
    # plugins' packages where the sample needs them, else the base packages
    # alone. Made here, it is not on the turn's clock. Where the machine has
    # not prepared the base packages, a sample that needs none gets Julia
    # alone, not minutes of compiling. A machine without Julia has sessions
    # without it.
    from makker.julia import prepared
    from makker.julia.requirements import julia_on_machine

    julia_project = None
    if needs_env or (julia_on_machine() and prepared.ready()):
        wanted = environments.wanted(entries, workspace) if needs_env else []
        made = await asyncio.to_thread(prepared.project_env, workspace, wanted)
        julia_project = made.path
    elif julia_on_machine():
        julia_project = scratch / "julia"
        julia_project.mkdir()
        (julia_project / "Project.toml").touch()

    surface = _surface()
    under_test = _copy_skills_under_test(scratch / "skills")
    extra = []
    if under_test:
        from makker.plugins.base import Plugin

        extra.append(Plugin(name=UNDER_TEST, skill_dirs=((str(scratch / "skills"), UNDER_TEST),)))

    # Persist the session trace to a discoverable eval workspace under the state
    # home (not the temp scratch, which is cleaned up) so eval runs — where the
    # answer is known and silent failures matter most — can be reviewed afterwards
    # with `makker review`. Only the trace persists; the workspace and
    # artifacts stay in scratch.
    from makker.paths import eval_sessions_state_root
    from makker.session_host import SessionHost

    # The shared bootstrap, parameterized for a hermetic run: the env was
    # prepared above, none of the machine's own plugins or MCP
    # servers (the sample's folder lists its plugins), no background warm-up
    # competing with the sample's own Julia work, and a virtual display only
    # when the task declares it needs one.
    window = min(filter(None, (context_window, _target_window())), default=None)
    _use_sample_settings(scratch / "config.toml", target, window)
    try:
        from makker.agent.skills import pinned_skill_names
        from makker.eval.runconfig import build_runconfig

        host = await SessionHost.start(
            surface=surface,
            model=target,
            approval_mode="auto",
            workspace=workspace,
            state_root=eval_sessions_state_root(entries),
            julia_project=julia_project,
            ephemeral_memory=True,
            user_skills=False,
            entry_points=False,
            mcp=False,
            warmup=False,
            virtual_display=needs_display,
            plugins=extra,
        )
        async with contextlib.AsyncExitStack() as closing:
            closing.push_async_callback(host.aclose)
            if needs_browser:
                await closing.enter_async_context(in_browser(host))
            if host.warmup_task is not None:
                # Julia starts before the turn, as a sample's has always: off its clock.
                await asyncio.wait([host.warmup_task])
            runconfig = build_runconfig(
                julia_project=julia_project,
                surface=surface,
                session=host,
                skills_under_test=under_test,
            )
            store.set(STORE_RUNCONFIG, runconfig)
            store.set(STORE_WORKSPACE, str(workspace))
            store.set(STORE_TRACE_DB, str(host.session.state_dir / "trace.sqlite"))
            store.set(STORE_SESSION_ID, host.session.session_id)
            store.set(STORE_OUTPUT_DIR, str(host.session.output_dir))
            # Record the known answer so a later review can judge the result against
            # ground truth, the sharpest signal an eval run offers.
            if ground_truth:
                host.session.trace.append(EVAL_TARGET, {"expected": ground_truth})
            charge = _UsageCharge()
            watch = _SkillWatch(trigger)
            turn: asyncio.Future[Any] | None = None

            def on_message(event: Any) -> None:
                stop = watch.see(event)
                charge.check(event)
                if stop and turn is not None and not watch.stopped:
                    # A trigger test has its answer: end the turn as a user's stop does.
                    watch.stopped = True
                    turn.cancel()

            in_use = runconfig["skills_sha256"]
            pinned = [name for name in pinned_skill_names(prompt) if name in in_use]
            token = _CHARGE.set(charge)
            started = time.monotonic()
            try:
                turn = asyncio.ensure_future(host.runner.run_prompt(prompt, on_message=on_message))
                result = await turn
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if not watch.stopped or (task is not None and task.cancelling()):
                    raise
                result = None
            finally:
                _CHARGE.reset(token)
                # Kept when the turn fails too: a limit can stop it on the call that
                # reads the skill.
                store.set(STORE_SKILLS_USED, list(dict.fromkeys([*pinned, *watch.read])))
                store.set(STORE_TURN_SECONDS, round(time.monotonic() - started, 1))
            charge.check()
            if result is None:
                return "", await host.runner.messages()
            for name, check in (page_checks or {}).items():
                pages = store.get(STORE_PAGES) or {}
                store.set(STORE_PAGES, {**pages, name: await check_page(host.session, check)})
    finally:
        from makker.paths import set_user_config_path

        set_user_config_path(None)

    if result.interrupts:
        return "[eval-error] the turn paused for tool approval in auto mode", result.messages
    return final_assistant_text(result.messages).strip(), result.messages


def _use_sample_settings(path: Path, target: str, window: int | None) -> None:
    """Give the sample the user config of a new user, with its context size chosen
    and the skills of ``SKILLS_OFF_ENV`` turned off.

    The session reads its model settings (effort, output and context size), its
    compaction point and the skills turned off from the user config, as in the app.
    The sample's own file keeps the user's saved choices out of the score, and
    leaves them untouched.
    """
    from makker.agent.skills import set_skill_enabled
    from makker.model_settings import ModelSettings, save_settings
    from makker.paths import set_user_config_path

    set_user_config_path(path)
    if window:
        save_settings(target, ModelSettings(context=window))
    for name in _skills_off():
        set_skill_enabled(name, False)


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


def sample_plugins(metadata: Mapping[str, Any], default: Sequence[str]) -> Sequence[str]:
    """The plugin list a sample names, else ``default``. A sample written before
    plugins names one simulator, which is its list."""
    if "plugins" in metadata:
        return metadata["plugins"]
    if metadata.get("simulator"):
        return [str(metadata["simulator"])]
    return default


@solver
def makker_solver(plugins: Sequence[str] = DEFAULT_PLUGINS) -> Solver:
    """Solve each sample by handing it to a fresh Makker session in a folder that
    lists ``plugins``, unless the sample lists its own."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        fixtures = state.metadata.get("fixtures", {})
        fixture_files = state.metadata.get("fixture_files", {})
        needs_env = bool(state.metadata.get("needs_env", False))
        needs_display = bool(state.metadata.get("needs_display", False))
        scratch = Path(tempfile.mkdtemp(prefix="makker-eval-"))

        target = makker_model(str(get_model()))
        if target is None:
            raise ValueError(f"Makker has no provider for {get_model()}.")
        async with _SESSION_LOCK:
            final, messages = await _run_makker_session(
                plugins=sample_plugins(state.metadata, plugins),
                prompt=state.input_text + answer_instruction(state.metadata.get("answer")),
                fixtures=fixtures,
                needs_env=needs_env,
                needs_display=needs_display,
                needs_browser=bool(state.metadata.get("needs_browser", False)),
                page_checks=state.metadata.get("page_checks"),
                scratch=scratch,
                store=state.store,
                target=target,
                ground_truth=state.metadata.get("expected"),
                context_window=state.metadata.get("context_window"),
                fixture_files=fixture_files,
                trigger=state.metadata.get("trigger"),
            )
        state.messages = _inspect_messages(messages)

        # The completion graded by scorers is the agent's own final message.
        state.output = ModelOutput.from_content(model=get_model().name, content=final)
        return state

    return solve
