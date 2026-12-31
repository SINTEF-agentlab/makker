"""A session as steps: each message, and each call with its result and its pictures.

A step's number is the id of its event in the trace, so it stays the same and whoever
has it can look the step up: the agent with ``history``, the study a session is
(``makker.study``), and a page that links to it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from makker.trace import schema
from makker.trace.log import Event, TraceLog
from makker.trace.messages import content_to_str
from makker.trace.subagents import task_of, unwrapped

USER, AGENT, SUBAGENT = "user", "agent", "subagent"
MAKKER = "makker"  # what the agent was told of what the user did between turns, or a job

_COLOURS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_PICTURE = re.compile(r"\.(png|jpe?g|gif|webp|svg)$", re.IGNORECASE)
# What a call was given that says what it does, said first: why it was made, then its code.
_FIRST = ("description", "code", "command")
_LOOKING = frozenset({"write_todos", "ls", "glob", "read_file", "grep", "history"})


@dataclass(frozen=True)
class Shot:
    """A picture a step made. ``id`` is its event's, ``path`` as its artifact names it."""

    id: int
    path: str
    caption: str


@dataclass
class Step:
    id: int
    at: str
    kind: str  # ``USER``, ``AGENT``, ``SUBAGENT``, ``MAKKER``, or the tool's name
    said: str  # the message, or what the call was given
    result: str | None = None
    failed: bool = False
    pictures: list[Shot] = field(default_factory=list)
    # The call it is, for one that is a call, and the ``task`` call of the subagent it is by.
    call: str | None = None
    task: str | None = None
    args: dict[str, Any] = field(default_factory=dict)  # what a call was given
    until: int = 0  # the last event that is part of it: a call's result, or its picture

    @property
    def is_message(self) -> bool:
        return self.call is None

    @property
    def about(self) -> str:
        """What a call is for, in the agent's words: the first line of ``said``."""
        return str(self.args.get("description") or "").partition("\n")[0]

    @property
    def when(self) -> datetime:
        """When it was, by the clock of whoever reads it."""
        return datetime.fromisoformat(self.at).astimezone()

    @property
    def looks_up(self) -> bool:
        """A call that only looks something up: that it was made says enough."""
        return self.kind in _LOOKING

    @property
    def text(self) -> str:
        return f"{self.said}\n{self.result}" if self.result else self.said


def read_steps(state_dir: Path) -> list[Step]:
    """The steps of a session, from the trace in its state folder."""
    with TraceLog.open_readonly(state_dir / "trace.sqlite") as trace:
        return steps_of(trace.iter_events())


def steps_of(events: Iterable[Event]) -> list[Step]:
    """The steps ``events`` tell of, in order."""
    steps: list[Step] = []
    calls: dict[tuple[str | None, Any], Step] = {}
    for wrapped in events:
        task, event = task_of(wrapped), unwrapped(wrapped)
        payload = event.payload
        if event.kind in (schema.MESSAGE_USER, schema.MESSAGE_ASSISTANT):
            text = content_to_str(payload.get("content") or "").strip()
            if event.kind == schema.MESSAGE_USER:
                who = MAKKER if payload.get("note") else USER
            else:
                who = SUBAGENT if task else AGENT
            if text:
                said = Step(wrapped.id, wrapped.timestamp, who, text, task=task, until=wrapped.id)
                steps.append(said)
        elif event.kind == schema.TOOL_CALL:
            call, args = str(payload.get("id") or ""), payload.get("args")
            step = Step(
                wrapped.id,
                wrapped.timestamp,
                str(payload.get("name") or ""),
                _arguments(args),
                call=call,
                task=task,
                args=args if isinstance(args, dict) else {},
                until=wrapped.id,
            )
            calls[task, call] = step
            steps.append(step)
        elif event.kind == schema.TOOL_RESULT:
            if step := calls.get((task, payload.get("tool_call_id"))):
                step.result = _COLOURS.sub("", content_to_str(payload.get("content") or ""))
                step.failed = schema.result_failed(payload)
                step.until = wrapped.id
        elif event.kind == schema.ARTIFACT:
            step = calls.get((payload.get("task") or task, payload.get("tool_call_id")))
            path = next(
                (str(p) for p in (payload.get("path"), payload.get("poster")) if _is_picture(p)), ""
            )
            if step and path:
                caption = str(payload.get("caption") or payload.get("title") or "")
                step.pictures.append(Shot(wrapped.id, path, caption))
                step.until = wrapped.id
    return steps


def _is_picture(path: Any) -> bool:
    return bool(path) and _PICTURE.search(str(path)) is not None


def _arguments(args: Any) -> str:
    """What a call was given, as text: what it is for and its code first."""
    if not isinstance(args, dict):
        return str(args or "")
    given = {key: value for key, value in args.items() if value not in (None, "", [], {})}
    lines = [str(given.pop(key)) for key in _FIRST if key in given]
    for key, value in given.items():
        said = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        lines.append(f"{key}: {said}")
    return "\n".join(lines)


def whole(text: str) -> str:
    """``text`` without halves of characters, such as one of an emoji that a browser cut in
    two: they can neither be sent nor read back from a file."""
    return text.encode("utf-8", "replace").decode("utf-8")


def cut(text: str, limit: int) -> str:
    """``text`` without its middle where it is longer than ``limit``. More of the end is
    kept than of the start: what a program prints last is its result."""
    text = text.strip()
    if len(text) <= limit:
        return text
    start = limit * 2 // 5
    return f"{text[:start].rstrip()} […] {text[start - limit :].lstrip()}"
