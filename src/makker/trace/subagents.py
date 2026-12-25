"""Whose work is on the trace: the agent's, or a subagent's for one of its tasks.

A subagent's events are recorded wrapped, one ``subagent`` event each
(``schema.subagent_payload``), so that a reader of the agent's own replies, calls
and usage never takes a subagent's for them. A reader that wants them unwraps
them here.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextvars import ContextVar
from typing import Any

from makker.trace.log import Event, TraceLog
from makker.trace.schema import MESSAGE_USER, SUBAGENT, TASK_TOOL, TOOL_CALL, TOOL_RESULT

# Who hears of each event of a subagent as it is recorded, and of what the user is told
# meanwhile (a ``TurnNote``). Set around the ``task`` call it works for: a subagent's run
# has no way to the stream of the agent's.
subagent_listener: ContextVar[Callable[[Any], None] | None] = ContextVar(
    "subagent_listener", default=None
)


def current_task() -> str | None:
    """The id of the ``task`` call the subagent now running works for, or None in
    the agent itself. deepagents puts it in the subagent's run config."""
    from langgraph.config import get_config  # not for a reader of traces to load

    try:
        metadata = get_config().get("metadata") or {}
    except RuntimeError:  # not in a graph
        return None
    return metadata.get("lc_subagent_tool_call_id")


def tasks_under_way(trace: TraceLog) -> dict[str, dict[str, Any]]:
    """The arguments of the current turn's ``task`` calls that have no result, by
    their id. One paused on an approval inside its subagent is called again when
    the turn goes on."""
    calls = _calls_under_way(trace)
    return {
        cid: call.get("args") or {}
        for (task, cid), call in calls.items()
        if task is None and call.get("name") == TASK_TOOL
    }


def subagent_tools_under_way(trace: TraceLog) -> set[str]:
    """The tools that the current turn's subagents have called and wait for."""
    calls = _calls_under_way(trace)
    return {str(call.get("name")) for (task, _), call in calls.items() if task is not None}


def _calls_under_way(trace: TraceLog) -> dict[tuple[str | None, str], dict[str, Any]]:
    asked = trace.last_event((MESSAGE_USER,))
    calls: dict[tuple[str | None, str], dict[str, Any]] = {}
    kinds = (TOOL_CALL, TOOL_RESULT, SUBAGENT)
    for event in trace.events_after(asked.id if asked else 0, kinds=kinds):
        task, did = task_of(event), unwrapped(event)
        if did.kind == TOOL_CALL:
            calls[task, str(did.payload.get("id"))] = did.payload
        elif did.kind == TOOL_RESULT:
            calls.pop((task, str(did.payload.get("tool_call_id"))), None)
    return calls


def task_of(event: Event) -> str | None:
    """The ``task`` call of the subagent whose event it is, None for the agent's
    own. A tool call's id is only sure to be its own together with this: some
    models number their calls, so two subagents can both have a ``read_file:0``."""
    return event.payload.get("task") if event.kind == SUBAGENT else None


def unwrapped(event: Event) -> Event:
    """A subagent's event as it would be the agent's; any other as it is."""
    if event.kind != SUBAGENT:
        return event
    kind, payload = event.payload.get("kind"), event.payload.get("payload")
    return Event(event.id, event.timestamp, str(kind), payload if isinstance(payload, dict) else {})


def with_subagents(events: Iterable[Event]) -> list[Event]:
    """Everything done in a session, by the agent and its subagents alike, in order."""
    return [unwrapped(event) for event in events]


def by_task(events: Iterable[Event]) -> dict[str, list[Event]]:
    """Each subagent's events, unwrapped, by the id of the ``task`` call it was for."""
    found: dict[str, list[Event]] = {}
    for event in events:
        if event.kind == SUBAGENT:
            found.setdefault(str(event.payload.get("task")), []).append(unwrapped(event))
    return found
