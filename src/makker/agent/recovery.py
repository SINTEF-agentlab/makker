"""Recover the turn when the model ends it before its work is done.

Three failure modes stop the agent halfway, and the loop reads each as a
finished turn:

- **Unparseable tool calls.** A reply whose only tool calls have malformed
  JSON arguments never routes to the tool node. The motivating case was a
  local model that *intermittently* serializes two parallel calls into one
  call's argument string (``{...}{...}``). Parallel calls are normal and
  wanted, so the fix is a generic net here, not a prompt that suppresses
  parallel calls for every turn to hedge against the occasional bad one.
- **Empty turns.** A thinking-capable model sometimes ends a turn after its
  reasoning block without emitting an answer or a tool call, so the loop sees
  nothing to route and stops. The reasoning is separated into its own channel,
  so the reply's visible text is empty, which is the signal.
- **Replies cut off at the output limit.** A long file written in one call
  arrives as half a call, and asking for the same call again only repeats it, so
  the model is told of the limit and to take smaller steps.

This middleware sends the model around for another attempt (feeding back the
parse errors as error tool results, or nudging it to go on), bounded so a model
that cannot recover doesn't spin forever.
"""

from __future__ import annotations

from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from makker.trace.subagents import current_task

# Consecutive recoveries allowed before giving up: a model that cannot emit a
# valid tool call (or any answer) twice in a row will not manage it on the
# third spin either, and the turn has to end somewhere the user can see.
_MAX_CONSECUTIVE_RECOVERIES = 2

_RECOVERY_MARK = "invalid_tool_call_recovery"
_EMPTY_TURN_MARK = "empty_turn_recovery"

_EMPTY_TURN_NUDGE = (
    "Your last turn had no reply and no tool call. If the task isn't finished, "
    "call a tool to continue; otherwise, state your final answer now."
)
_CUT_OFF_NUDGE = (
    "Your last reply was cut off at the limit on the length of one reply. Continue from "
    "where it stopped."
)
# The agent gets a subagent's last reply alone.
_CUT_OFF_REPORT_NUDGE = (
    "Your last reply was cut off at the limit on the length of one reply, and only your last "
    "reply is passed on. If it was your report, write it again, shorter; otherwise go on."
)


class InvalidToolCallRecoveryMiddleware(AgentMiddleware):
    """Retry the model when a turn ends with bad tool calls or no output."""

    @hook_config(can_jump_to=["model"])
    def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return _recover(state)

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return _recover(state)


def _recover(state: Any) -> dict[str, Any] | None:
    messages = state.get("messages") if isinstance(state, dict) else getattr(state, "messages", [])
    if not messages:
        return None
    last = messages[-1]
    if not isinstance(last, AIMessage) or last.tool_calls:
        return None
    if last.invalid_tool_calls:
        return _recover_invalid_tool_calls(last, messages)
    if _is_empty_turn(last):
        return _nudge(messages, _EMPTY_TURN_NUDGE)
    if _cut_off(last):
        return _nudge(messages, _CUT_OFF_REPORT_NUDGE if current_task() else _CUT_OFF_NUDGE)
    return None


def _cut_off(message: AIMessage) -> bool:
    """Whether the reply ended at the output limit, by the names providers give it."""
    metadata = message.response_metadata or {}
    names = ("normalized_finish_reason", "finish_reason", "done_reason")
    return any(metadata.get(name) == "length" for name in names)


def _recover_invalid_tool_calls(last: AIMessage, messages: list[Any]) -> dict[str, Any] | None:
    if _consecutive_marked(messages, ToolMessage, _RECOVERY_MARK) >= _MAX_CONSECUTIVE_RECOVERIES:
        return None
    cut_off = _cut_off(last)
    errors = [
        ToolMessage(
            content=(
                "Not run: the call was cut off at the limit on the length of one reply. Do it "
                "in smaller steps, such as a long file written in parts."
                if cut_off
                else f"Tool call could not be parsed: {call.get('error') or 'invalid arguments'}. "
                "Re-issue it as a single tool call with one valid JSON object as arguments."
            ),
            tool_call_id=str(call.get("id") or "invalid_tool_call"),
            name=call.get("name") or "tool",
            status="error",
            additional_kwargs={_RECOVERY_MARK: True},
        )
        for call in last.invalid_tool_calls
    ]
    return {"messages": errors, "jump_to": "model"}


def _nudge(messages: list[Any], text: str) -> dict[str, Any] | None:
    if _consecutive_marked(messages, HumanMessage, _EMPTY_TURN_MARK) >= _MAX_CONSECUTIVE_RECOVERIES:
        return None
    nudge = HumanMessage(content=text, additional_kwargs={_EMPTY_TURN_MARK: True})
    return {"messages": [nudge], "jump_to": "model"}


def is_nudge(message: Any) -> bool:
    """Whether this is what had the model go on after a reply, not the user's word."""
    return isinstance(message, HumanMessage) and bool(
        message.additional_kwargs.get(_EMPTY_TURN_MARK)
    )


def _is_empty_turn(message: AIMessage) -> bool:
    """The model produced no answer text, only reasoning or nothing at all."""
    return not _visible_text(message).strip()


def _visible_text(message: AIMessage) -> str:
    """The reply's answer text, excluding reasoning/thinking content blocks."""
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            block if isinstance(block, str) else str(block.get("text") or "")
            for block in content
            if isinstance(block, str) or (isinstance(block, dict) and block.get("type") == "text")
        ]
        return "".join(parts)
    return ""


def _consecutive_marked(messages: list[Any], kind: type, mark: str) -> int:
    """Count the ``kind`` messages bearing ``mark`` since the model last made progress.

    Progress is a real user message or a tool result that is not a recovery. A
    model that recovers and works on starts the count again, so a long turn is not
    ended by its third, unrelated slip.
    """
    count = 0
    for message in reversed(messages):
        kwargs = message.additional_kwargs or {}
        recovery = kwargs.get(_RECOVERY_MARK) or kwargs.get(_EMPTY_TURN_MARK)
        if isinstance(message, HumanMessage | ToolMessage) and not recovery:
            break
        if isinstance(message, kind) and (message.additional_kwargs or {}).get(mark):
            count += 1
    return count
