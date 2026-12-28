"""Writes what a session says and runs into its trace, and says the number of each step."""

from __future__ import annotations

from typing import Any

from makker.trace import TraceLog, schema


def call(log: TraceLog, name: str, args: dict, result: str | None = "", **more: Any) -> int:
    """Record a call and its result, and say the number of its step."""
    step = log.append(schema.TOOL_CALL, {"id": f"call-{log.max_id()}", "name": name, "args": args})
    if result is not None:
        end(log, step.id, result, **more)
    return step.id


def end(log: TraceLog, step: int, result: str, **more: Any) -> None:
    """Record the result of the call that is ``step``."""
    made = _payload(log, step)
    log.append(
        schema.TOOL_RESULT,
        {"tool_call_id": made["id"], "name": made["name"], "content": result, **more},
    )


def say(log: TraceLog, text: str, kind: str = schema.MESSAGE_USER) -> int:
    return log.append(kind, {"content": text}).id


def picture(log: TraceLog, step: int, path: str, caption: str = "") -> int:
    artifact = {"path": path, "caption": caption, "tool_call_id": _payload(log, step)["id"]}
    return log.append(schema.ARTIFACT, artifact).id


def _payload(log: TraceLog, step: int) -> dict[str, Any]:
    return next(event for event in log.iter_events() if event.id == step).payload
