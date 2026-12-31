"""Typed views over trace payloads shared by transcript renderers.

The trace log keeps ``payload`` as untyped JSON dicts so the schema can evolve
without migrations. Renderers reach for the same handful of fields, though,
so a thin parsing layer keeps that shared knowledge in one place.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from makker.agent.approval import approvals_of
from makker.trace import Event, schema


@dataclass(frozen=True)
class ArtifactPayload:
    """Decoded view of an ``artifact`` trace event."""

    path: str
    caption: str
    mime: str
    slot: str | None
    format: str | None
    size_px: tuple[int, int] | None
    dpi: int | None
    source_code: str | None
    tool_call_id: str | None
    task: str | None

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> ArtifactPayload:
        size_raw = payload.get("size_px")
        size_px: tuple[int, int] | None = None
        if isinstance(size_raw, (list, tuple)) and len(size_raw) == 2:
            size_px = (int(size_raw[0]), int(size_raw[1]))

        path = str(payload.get("path") or "")
        return cls(
            path=path,
            caption=str(payload.get("caption") or _basename(path) or "artifact"),
            mime=str(payload.get("mime") or ""),
            slot=_str_or_none(payload.get("slot")),
            format=_str_or_none(payload.get("format")),
            size_px=size_px,
            dpi=_int_or_none(payload.get("dpi")),
            source_code=_text_or_none(payload.get("source_code")),
            tool_call_id=_str_or_none(payload.get("tool_call_id")),
            task=_str_or_none(payload.get("task")),
        )

    @property
    def is_image(self) -> bool:
        return self.mime.startswith("image/")


def questions_over(events: Iterable[Event]) -> set[Any]:
    """The ids of the interrupts that put nothing but the agent's own questions, and are
    over: the calls show the questions then, with their answers."""
    put, over = set(), set()
    for event in events:
        name, value = event.payload.get("interrupt_id"), event.payload.get("value")
        if event.kind == schema.HITL_RESPONSE:
            over.add(name)
        elif isinstance(value, dict) and value.get("action_requests") and not approvals_of(value):
            put.add(name)
    return (put & over) - {None}


def _basename(path: str) -> str:
    """The final path segment, separator-agnostic (paths may be POSIX or Windows)."""
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _text_or_none(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def model_line(payload: dict[str, Any]) -> str:
    """One line for a ``model`` trace event: the model and its context window."""
    line = str(payload.get("model") or "?")
    window = payload.get("window")
    if isinstance(window, int):
        line += f" · {window:,}-token window"
        if payload.get("window_source") == "assumed":
            line += " (assumed)"
    return line


def offload_line(payload: dict[str, Any]) -> str:
    """One line for a ``context_offload`` trace event."""
    count = payload.get("count") or 0
    line = f"{count} older tool result{'s' if count != 1 else ''} moved to files"
    freed = payload.get("freed_tokens")
    if isinstance(freed, int) and freed > 0:
        line += f" (about {freed:,} tokens)"
    return line
