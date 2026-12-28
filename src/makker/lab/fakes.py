"""Shared test fakes: chat model, Julia session, plugin, scripted agent.

These let the test suite drive the real agent runtime (LangGraph + deepagents
+ middleware + tools) end-to-end without external dependencies on a provider
API or a running Julia process.

``ScriptedAgent`` stands in for the whole agent where only what a turn shows
matters: it replays parts of the graph's stream, made with ``message_part``,
``tool_part`` and ``values_part``, to the real ``TurnRunner``.
"""

from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langgraph.types import Command

from makker.agent.turns import TurnToolEvent
from makker.julia.session import EvalResult
from makker.kernel.kernel import KernelRestart, RestartCallback
from makker.kernel.result import OutputChunk
from makker.plugins.base import JuliaPackages, Plugin
from makker.trace import Event


class ScriptedChatModel(FakeMessagesListChatModel):
    """Replays a scripted sequence of ``AIMessage``s through the agent loop."""

    def bind_tools(self, tools, **_kwargs):  # type: ignore[override]
        return self


def scripted_tool_call(
    *,
    tool_name: str,
    args: dict,
    tool_call_id: str | None = None,
    content: str = "",
) -> AIMessage:
    """Build an ``AIMessage`` that requests one tool call."""

    return AIMessage(
        content=content,
        tool_calls=[
            {
                "id": tool_call_id or f"call_{uuid.uuid4().hex[:12]}",
                "name": tool_name,
                "args": args,
            }
        ],
    )


def scripted_tool_calls(*calls: tuple[str, str, dict]) -> AIMessage:
    """Build an ``AIMessage`` that requests several tool calls at once, each given as its
    id, the tool's name and the arguments."""

    return AIMessage(
        content="",
        tool_calls=[{"id": cid, "name": name, "args": args} for cid, name, args in calls],
    )


def scripted_final(content: str) -> AIMessage:
    return AIMessage(content=content)


def make_scripted_model(responses: Sequence[BaseMessage]) -> ScriptedChatModel:
    return ScriptedChatModel(responses=list(responses))


# ---------------------------------------------------------------------------
# Trace event factory (shared by transcript renderer tests).


def make_event(eid: int, kind: str, payload: dict) -> Event:
    return Event(
        id=eid,
        timestamp=f"2026-05-19T10:00:{eid:02d}+00:00",
        kind=kind,
        payload=payload,
    )


# ---------------------------------------------------------------------------
# HITL interrupt helpers.


@dataclass(frozen=True)
class Interrupt:
    """Minimal stand-in for LangGraph's interrupt object."""

    id: str
    value: dict[str, Any]


# ---------------------------------------------------------------------------
# Parts of the graph's stream, as ``astream(version="v2")`` yields them.


def message_part(message: BaseMessage, *, node: str = "model") -> dict[str, Any]:
    """A message, or a chunk of one, that a graph node wrote."""

    return {"type": "messages", "ns": (), "data": (message, {"langgraph_node": node})}


def tool_part(
    event: str,
    tool_name: str,
    tool_call_id: str,
    args: dict[str, Any] | None = None,
    content: str = "",
) -> dict[str, Any]:
    """What ``ToolEvents`` puts on the stream for a call that runs."""

    data = TurnToolEvent(event, tool_name, tool_call_id, args, content)
    return {"type": "custom", "ns": (), "data": data}


def values_part(messages: list[BaseMessage], *, interrupts: Sequence[Any] = ()) -> dict[str, Any]:
    """The conversation so far, and any interrupts the run paused on."""

    data = {"messages": list(messages)}
    return {"type": "values", "ns": (), "data": data, "interrupts": tuple(interrupts)}


def tool_call_parts(
    *,
    tool_name: str,
    tool_call_id: str,
    args: dict[str, Any],
    output: str,
    final_text: str,
    final_message: AIMessage | None = None,
) -> list[dict[str, Any]]:
    """One tool call round-trip followed by a final message, as the graph streams it."""

    human = HumanMessage(content="hello")
    ai_with_tool = AIMessage(
        content="",
        tool_calls=[{"id": tool_call_id, "name": tool_name, "args": args}],
    )
    tool_msg = ToolMessage(content=output, tool_call_id=tool_call_id, name=tool_name)
    final = final_message if final_message is not None else AIMessage(content=final_text)
    return [
        message_part(ai_with_tool),
        values_part([human, ai_with_tool]),
        tool_part("started", tool_name, tool_call_id, args),
        tool_part("finished", tool_name, tool_call_id, content=output),
        message_part(tool_msg, node="tools"),
        values_part([human, ai_with_tool, tool_msg]),
        message_part(final),
        values_part([human, ai_with_tool, tool_msg, final]),
    ]


class ScriptedAgent:
    """Stub agent whose ``astream`` replays scripted parts."""

    def __init__(
        self,
        parts: Iterable[dict[str, Any]] | Callable[[Any], Iterable[dict[str, Any]]],
    ) -> None:
        self._parts = parts
        self.inputs: list[Any] = []
        # Interrupts left pending in the (mock) graph state, for aget_state: a prompt
        # that interrupts records them, a resume clears them. Lets a test exercise the
        # reconnect path that re-surfaces a pending approval.
        self._pending_interrupts: list[Any] = []

    @property
    def resume_inputs(self) -> list[Command]:
        return [inp for inp in self.inputs if isinstance(inp, Command)]

    async def astream(self, stream_input, *_args, **_kwargs):
        self.inputs.append(stream_input)
        parts = list(self._parts(stream_input) if callable(self._parts) else self._parts)
        self._pending_interrupts = (
            []
            if isinstance(stream_input, Command)
            else [itp for part in parts for itp in part.get("interrupts") or ()]
        )
        for part in parts:
            yield part

    async def aget_state(self, _config):
        """Mock state snapshot exposing any interrupts left pending (see astream)."""
        return SimpleNamespace(interrupts=list(self._pending_interrupts), tasks=())


def interrupt_agent(
    *,
    tool_name: str = "execute",
    tool_args: dict[str, Any] | None = None,
    allowed_decisions: list[str] | None = None,
    description: str | None = None,
    interrupt_id: str = "interrupt-1",
) -> ScriptedAgent:
    args = tool_args or {"command": "ls -la"}
    allowed = allowed_decisions or ["approve", "reject", "respond"]
    desc = description or "Review the requested tool action."
    interrupt = Interrupt(
        id=interrupt_id,
        value={
            "action_requests": [{"name": tool_name, "args": args, "description": desc}],
            "review_configs": [{"action_name": tool_name, "allowed_decisions": allowed}],
        },
    )

    def _parts(stream_input):
        if hasattr(stream_input, "resume"):
            final = AIMessage(content="approval handled")
            return [
                message_part(final),
                values_part([final]),
            ]
        human = HumanMessage(content="approval please")
        return [values_part([human], interrupts=[interrupt])]

    return ScriptedAgent(_parts)


def echo_agent() -> ScriptedAgent:
    def _parts(stream_input):
        human = HumanMessage(content=str(stream_input))
        final = AIMessage(content=f"Echo: {stream_input}")
        return [
            message_part(final),
            values_part([human, final]),
        ]

    return ScriptedAgent(_parts)


def streaming_agent() -> ScriptedAgent:
    def _parts(stream_input):
        human = HumanMessage(content=str(stream_input))
        final = AIMessage(content="Hello world")
        return [
            message_part(AIMessageChunk(content="Hello ")),
            message_part(AIMessageChunk(content="world", chunk_position="last")),
            values_part([human, final]),
        ]

    return ScriptedAgent(_parts)


def reasoning_agent() -> ScriptedAgent:
    def _parts(stream_input):
        human = HumanMessage(content=str(stream_input))
        final = AIMessage(content="Answer ready")
        thought = {"type": "reasoning", "reasoning": "Checking simulator state."}
        return [
            values_part([human]),
            message_part(AIMessageChunk(content=[thought])),
            message_part(AIMessageChunk(content="Answer ready", chunk_position="last")),
            values_part([human, final]),
        ]

    return ScriptedAgent(_parts)


class FakeJulia:
    """Synchronous-stub ``JuliaSession`` for tests that don't need real Julia."""

    def __init__(
        self,
        *,
        pkgdir: dict[str, Path] | None = None,
        answers: dict[str, str] | None = None,
        eval_handler: Callable[[str], EvalResult | Awaitable[EvalResult]] | None = None,
        stream_chunks: Sequence[str] | None = None,
    ) -> None:
        self._pkgdir = pkgdir or {}
        self._answers = answers or {}
        self._eval_handler = eval_handler
        # When set, eval emits these as live stdout fragments through ``on_chunk``
        # before returning, which lets a test exercise the streaming path.
        self._stream_chunks = list(stream_chunks or [])
        self.calls: list[str] = []
        self.reset_count: int = 0
        self.restart_count: int = 0
        self._restart_callbacks: list[RestartCallback] = []
        # The setups restart callbacks returned; evals here are instant, so none wait.
        self.setups: list[asyncio.Future[object]] = []

    @property
    def generation(self) -> int:
        """As ``JuliaKernel.generation``: how many processes there have been."""
        return 1 + self.reset_count + self.restart_count

    running = True  # as ``Kernel.running``: its process has not ended

    def quiet_for(self) -> float:
        """As ``Kernel.quiet_for``: its evals never hang."""
        return 0.0

    async def __aenter__(self) -> FakeJulia:
        return self

    async def __aexit__(self, *_) -> None:
        return None

    async def eval(self, code: str, on_chunk=None) -> EvalResult:
        self.calls.append(code)
        if on_chunk is not None:
            for text in self._stream_chunks:
                on_chunk(OutputChunk(text=text, stream="stdout"))
        if self._eval_handler is not None:
            result = self._eval_handler(code)
            if inspect.iscoroutine(result):
                return await result
            return result
        if "pkgdir" in code:
            for name, path in self._pkgdir.items():
                if f"pkgdir({name})" in code:
                    return EvalResult(output=str(path))
        if code in self._answers:
            return EvalResult(output=self._answers[code])
        return EvalResult(output="")

    def on_restart(self, callback: RestartCallback) -> Callable[[], None]:
        """As ``JuliaKernel.on_restart``: ``reset`` and ``restart`` call it."""
        self._restart_callbacks.append(callback)
        return lambda: self._restart_callbacks.remove(callback)

    def _restarted(self, reason: str) -> None:
        restart = KernelRestart(time.time(), reason)
        for callback in list(self._restart_callbacks):
            setup = callback(restart)
            if setup is not None:
                self.setups.append(asyncio.ensure_future(setup))

    async def reset(self) -> EvalResult:
        self.reset_count += 1
        self._restarted("it was reset")
        return EvalResult(output="reset")

    async def restart(self, reason: str = "it was restarted") -> None:
        self.restart_count += 1
        self._restarted(reason)


def make_fake_plugin(
    tmp_path: Path,
    *,
    name: str = "fakesim",
    display_name: str = "FakeSim",
    package: str = "FakePkg",
    warm_package: str = "",
) -> Plugin:
    module_dir = tmp_path / "sim"
    (module_dir / "skills").mkdir(parents=True, exist_ok=True)
    return Plugin(
        name=name,
        title=display_name,
        skill_dirs=((str(module_dir / "skills"), display_name),),
        julia=JuliaPackages(
            env=module_dir / "julia_env",
            imports=(package,),
            package=package,
            warm_package=warm_package,
        ),
    )
