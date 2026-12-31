"""Wire protocol: serialize a turn's events to JSON for network front ends.

The server attaches an ``on_message`` callback to a ``TurnRunner`` exactly as
the TUI does, but instead of rendering it serializes each event with ``to_wire``
and sends the dict down a WebSocket. This module is the single definition of
that schema, so every front end codes against one contract and the live stream
never drifts from what the runner emits.

The streaming events (``to_wire``) come from the runner's callback; the
end-of-turn events (interrupts, usage, final text) are built from the
``TurnRunResult`` after the turn drains. ``artifact``/``viz``/``ui`` are emitted
out of band by the server and plugin tools.

Import-light on purpose (no FastAPI, and the agent stack only once there is a turn):
the schema can be used and tested without loading the web server stack, and the
server answers before a session's code is loaded.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from makker.agent.approval import (
    SupportsInterrupt,
    allowed_decisions_for_interrupt,
    approvals_of,
    questions_put,
)
from makker.message_queue import Queued
from makker.progress import Setup
from makker.tool_labels import tool_label
from makker.trace import Event, schema

__all__ = [
    "PROTOCOL_VERSION",
    "approval_mode_to_wire",
    "artifact_to_wire",
    "compaction_to_wire",
    "context_to_wire",
    "credential_required_to_wire",
    "error_to_wire",
    "interrupt_to_wire",
    "model_to_wire",
    "next_steps_to_wire",
    "note_to_wire",
    "notice_to_wire",
    "page_to_wire",
    "popout_ready_to_wire",
    "queue_to_wire",
    "recorded_to_wire",
    "repl_setup_to_wire",
    "repl_start_to_wire",
    "replay_message",
    "replay_tool_event",
    "returned_to_wire",
    "snapshot_to_wire",
    "subagent_to_wire",
    "to_wire",
    "turn_cancelled_to_wire",
    "turn_end_to_wire",
    "turn_start_to_wire",
    "ui_command",
    "viz_to_wire",
    "wire_json",
]

# Bumped when a message kind or field changes shape incompatibly. Front ends
# read it from ``GET /models`` and can refuse or adapt instead of mis-parsing.
# 2: every connection opens with a ``snapshot``; a model switch is confirmed (``model``).
# 3: ``context`` (the context meter, also in the snapshot) replaces ``usage``.
# 4: ``repl_setup`` (in the snapshot as ``setups``) replaces ``warm``.
PROTOCOL_VERSION = 4


def wire_json(message: Any) -> str:
    """``message`` as JSON, with ``NaN`` and the infinities as text.

    JSON has no such numbers, and a browser drops the whole message over one.
    """

    def spelled(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: spelled(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [spelled(item) for item in value]
        if isinstance(value, float) and not math.isfinite(value):
            return json.dumps(value)
        return value

    try:
        return json.dumps(message, ensure_ascii=False, allow_nan=False)
    except ValueError:
        return json.dumps(spelled(message), ensure_ascii=False, allow_nan=False)


def credential_required_to_wire(*, provider: str, label: str, env_var: str) -> dict[str, Any]:
    """A model switch that needs a provider key the server doesn't have yet.

    The front end shows a key prompt, POSTs the key to ``/credentials``, then
    retries the switch. The same shape is used as the ``detail`` of the HTTP 400
    that ``POST /sessions`` raises when the new session's model has no key.
    """

    return {
        "type": "credential_required",
        "error": "credential_required",
        "provider": provider,
        "label": label,
        "env_var": env_var,
    }


def to_wire(event: Any) -> dict[str, Any] | None:
    """Serialize one streamed ``TurnRunner`` event, or ``None`` if it carries nothing.

    Handles the event types the runner emits to ``on_message``: assistant text
    chunks, reasoning deltas, tool-call lifecycle events, what subagents do, compactions,
    notes and the user's messages that joined the turn. Anything else (and an empty
    text/reasoning delta) returns ``None`` so the caller can skip it.
    """
    from makker.agent.turns import (
        TurnCompaction,
        TurnNote,
        TurnReasoningDelta,
        TurnSubagentEvent,
        TurnTextDelta,
        TurnTextEnd,
        TurnToolEvent,
        TurnUserMessage,
    )

    if isinstance(event, TurnTextDelta):
        return {"type": "text", "text": event.text} if event.text else None

    if isinstance(event, TurnTextEnd):
        # The end-of-turn signal on the wire is ``turn_end``, built from the
        # final messages; the flush marker carries nothing for a network client.
        return None

    if isinstance(event, TurnReasoningDelta):
        return {"type": "reasoning", "text": event.text} if event.text else None

    if isinstance(event, TurnToolEvent):
        return {
            "type": "tool",
            "event": event.event,
            "name": event.tool_name,
            "label": tool_label(event.tool_name),
            "tool_call_id": event.tool_call_id,
            "args": event.args,
            "content": event.content,
        }

    if isinstance(event, TurnSubagentEvent):
        message = recorded_to_wire(event.event)
        if message is None:
            return None
        message.pop("at", None)  # a live event is timed by the page as it arrives
        return subagent_to_wire(event.task, message)

    if isinstance(event, TurnCompaction):
        return compaction_to_wire(event.text, event.payload)

    if isinstance(event, TurnNote):
        return note_to_wire(event.text)

    if isinstance(event, TurnUserMessage):
        return {"type": "user", "text": event.text, "id": event.id}

    return None


def interrupt_to_wire(
    interrupt: SupportsInterrupt,
    *,
    always_allow: frozenset[str] = frozenset(),
    workspace: Path | None = None,
) -> dict[str, Any]:
    """Serialize a pending interrupt: its id, what waits for an approval, with the
    decisions allowed for it, and the agent's questions.

    ``always_allow`` is what the session's policy lets this card offer to always
    allow (``ApprovalPolicy.always_allow_offer``). ``workspace`` is the session's
    folder, which the card's paths are read against.
    """

    value = interrupt.value if isinstance(interrupt.value, dict) else {}
    actions: list[dict[str, Any]] = []
    for action in approvals_of(value):
        name = str(action.get("name") or "tool")
        args = action.get("args")
        actions.append(
            {
                "name": name,
                "label": tool_label(name),
                "args": args if isinstance(args, dict) else {},
                "description": action.get("description"),
            }
        )
    # Each action also carries the same markdown body the TUI's approval card
    # shows (the command, a content preview, the on-disk diff). Approval is the
    # trust surface: the browser must not show less than the terminal.
    try:
        from makker.approval_preview import render_interrupt_cards
        from makker.paths import workspace_root

        cards = render_interrupt_cards(
            interrupt.interrupt_id, value, workspace_root=workspace or workspace_root()
        )
        for action, card in zip(actions, cards, strict=False):
            action["body"] = card.body
    except Exception:  # a malformed payload still gets the bare action list
        pass
    return {
        "type": "interrupt",
        "interrupt_id": interrupt.interrupt_id,
        "actions": actions,
        "questions": [question.model_dump() for question in questions_put(interrupt.value)],
        "allowed_decisions": sorted(allowed_decisions_for_interrupt(interrupt.value)),
        # Categories a front end may offer to "always allow" this session: file
        # edits in the workspace, or nothing. The client turns these into a button.
        "allowlist": sorted(always_allow),
    }


def context_to_wire(meter: dict[str, Any] | None) -> dict[str, Any]:
    """How full the context is: ``context_panel.context_meter``'s figures.

    Sent after every model call, when a turn ends however it ends, after a
    compaction and after a model switch. ``used`` is None before the first call.
    """

    return {"type": "context", **(meter or {})}


def turn_start_to_wire(text: str, message_id: str | None = None) -> dict[str, Any]:
    """A prompt has begun a turn: at once, or after it waited in the queue.

    ``id`` is the one the client sent with the prompt, by which it knows a prompt
    it already shows.
    """

    return {"type": "turn_start", "text": text, "id": message_id}


def queue_to_wire(items: Sequence[Queued]) -> dict[str, Any]:
    """All that waits for the agent, in order. Sent whenever it changes.

    ``after`` says an item waits for the turn to end, rather than for the agent's
    next step. ``command`` marks one that is not a message, and ``running`` the
    one being carried out.
    """

    return {
        "type": "queue",
        "items": [
            {
                "id": item.id,
                "text": item.text,
                "after": item.after,
                "command": item.run is not None,
                "running": item.running,
            }
            for item in items
        ],
    }


def returned_to_wire(text: str) -> dict[str, Any]:
    """Messages taken out of the queue unsent, for the user's message box."""

    return {"type": "returned", "text": text}


def turn_end_to_wire(messages: list[Any]) -> dict[str, Any]:
    """Signal the turn finished, carrying the final assistant text.

    ``final_assistant_text`` picks the last *assistant* message, not just the
    last message, so a trailing ToolMessage never surfaces as prose.
    """
    from makker.agent.turns import final_assistant_text

    return {"type": "turn_end", "text": final_assistant_text(messages)}


def artifact_to_wire(payload: dict[str, Any], *, url: str) -> dict[str, Any]:
    """Serialize a produced artifact (a picture, a file) as a fetchable URL.

    ``payload`` is the trace ``artifact`` event payload; ``url`` is where the
    server exposes that file for this session. ``kind`` ``step`` is a picture
    that stays beside the call that made it; ``source`` is the file a shown
    picture is a copy of, by which a reply that links that file is known to
    show it too.
    """

    return {
        "type": "artifact",
        "url": url,
        "mime": payload.get("mime"),
        "kind": payload.get("kind"),
        "source": payload.get("linked_from"),
        "caption": payload.get("caption"),
        "slot": payload.get("slot"),
        "format": payload.get("format"),
        "tool_call_id": payload.get("tool_call_id"),
        **({"task": payload["task"]} if payload.get("task") else {}),
    }


def viz_to_wire(
    url: str,
    *,
    title: str | None = None,
    kind: str = "plot",
    poster: str | None = None,
    slot: str | None = None,
    live: bool = False,
    record: str | None = None,
    width: int | None = None,
    height: int | None = None,
    authored: list[int] | None = None,
    tool_call_id: str | None = None,
    task: str | None = None,
    file: str | None = None,
) -> dict[str, Any]:
    """Serialize an interactive view to pin in the front end's canvas.

    ``kind`` is ``"plot"`` (an interactive figure) or ``"page"`` (an HTML file the
    agent showed), or ``"report"`` in an older session. ``poster`` is an optional image
    URL for a lightweight inline thumbnail, and ``slot`` is the view's stable key
    so a refreshed view replaces the previous one in place rather than stacking.

    ``live`` says the URL is served by the session's live figure server (its
    widgets work; the view is stateful and supports exactly one frame).
    ``record`` names the plot's trace record when its source code was recorded,
    which is what a client sends back in a ``replot`` request (regenerate a dead
    view, or build an independent popout view). ``width``/``height`` are the
    figure's own pixel size, so a client can present it at its designed shape;
    ``authored`` is the size its code made it at, before it was fitted to a panel.
    ``tool_call_id`` is the call that made it, as on an ``artifact``: a front end
    shows a call's pictures on that call's step. ``task`` is the ``task`` call of
    the subagent whose call it was. ``file`` is the file a page
    was copied from, so a reply that links that file opens the view.
    """

    return {
        "type": "viz",
        "url": url,
        "title": title,
        "kind": kind,
        "poster": poster,
        "slot": slot,
        "live": live,
        "record": record,
        "width": width,
        "height": height,
        "tool_call_id": tool_call_id,
        **({"authored": authored} if authored else {}),
        **({"task": task} if task else {}),
        **({"file": file} if file else {}),
    }


def popout_ready_to_wire(
    record: str, url: str | None, *, error: str | None = None
) -> dict[str, Any]:
    """Answer to a ``replot`` request with ``target="popout"``.

    ``url`` is the popup's own live view (an independent figure replayed from the
    plot's recorded code) when the replay succeeded; otherwise ``error`` says why
    it didn't, and the client falls back (poster, or an explanation in the popup).
    """

    return {"type": "popout_ready", "record": record, "url": url, "error": error}


def refit_done_to_wire(record: str, width: int, height: int) -> dict[str, Any]:
    """A ``refit`` landed: the figure's real size now, from the kernel's echo.

    Can differ from what the client asked for (the squash floor may hold the
    width), so the client stages the echo, never its own request.
    """

    return {"type": "refit_done", "record": record, "width": width, "height": height}


def interrupt_resolved_to_wire() -> dict[str, Any]:
    """The pending approval was resolved without a decision from the client (a
    change of mode now allows it, or a cancel ends the turn, as the next message then
    says): its card goes, and the turn is running again."""

    return {"type": "interrupt_resolved"}


def error_to_wire(message: str, command: str | None = None) -> dict[str, Any]:
    """A surfaced failure that keeps the session alive (bad command, failed turn).

    ``command`` names the command that failed, so that a page does not take it
    for the end of a turn begun since."""

    wire = {"type": "error", "message": message}
    return {**wire, "command": command} if command else wire


def turn_cancelled_to_wire() -> dict[str, Any]:
    """The turn ended because the user cancelled it; no final text."""

    return {"type": "turn_end", "text": "", "cancelled": True}


def replay_message(kind: str, text: str) -> dict[str, Any]:
    """One replayed conversation item (``user``/``assistant``/``reasoning``).

    Replay (``GET /sessions/{id}/messages``) is a superset of the live stream:
    it carries whole user/assistant texts where the live path streams deltas.
    """

    return {"type": kind, "text": text}


def replay_tool_event(
    *,
    event: str,
    name: str | None,
    tool_call_id: Any,
    args: Any = None,
    content: Any = None,
    at: float | None = None,
) -> dict[str, Any]:
    """One replayed tool lifecycle item, shaped like the live ``tool`` kind.

    ``at`` is when it was recorded (epoch milliseconds): a live event is timed by
    the page as it arrives, a replayed one has to say when it happened.
    """

    wire: dict[str, Any] = {
        "type": "tool",
        "event": event,
        "name": name,
        "label": tool_label(name) if name else name,
        "tool_call_id": tool_call_id,
    }
    if args is not None:
        wire["args"] = args
    if content is not None:
        wire["content"] = content
    if at is not None:
        wire["at"] = at
    return wire


def _epoch_ms(timestamp: str) -> float | None:
    """A trace timestamp as epoch milliseconds, or None when it does not parse."""
    try:
        return datetime.fromisoformat(timestamp).timestamp() * 1000
    except (TypeError, ValueError):
        return None


_SAID = {
    schema.MESSAGE_USER: "user",
    schema.MESSAGE_ASSISTANT: "assistant",
    schema.MESSAGE_REASONING: "reasoning",
}


def recorded_to_wire(event: Event) -> dict[str, Any] | None:
    """Something said, a call or its result, or a REPL's new start, from the trace;
    ``None`` for the rest."""

    payload = event.payload
    if event.kind in _SAID:
        text = str(payload.get("content", "")).strip()
        return replay_message(_SAID[event.kind], text) if text else None
    if event.kind == schema.TOOL_CALL:
        return replay_tool_event(
            event="requested",
            name=payload.get("name"),
            tool_call_id=payload.get("id"),
            args=payload.get("args"),
            at=_epoch_ms(event.timestamp),
        )
    if event.kind == schema.TOOL_RESULT:
        return replay_tool_event(
            event="error" if schema.result_failed(payload) else "finished",
            name=payload.get("name"),
            tool_call_id=payload.get("tool_call_id"),
            content=payload.get("content"),
            at=_epoch_ms(event.timestamp),
        )
    if event.kind in (schema.REPL_RESTART, schema.SESSION_RESUME):
        return repl_start_to_wire(payload.get("name"), _epoch_ms(event.timestamp))
    return None


def repl_start_to_wire(name: str | None, at: float | None = None) -> dict[str, Any]:
    """The REPL called ``name`` began anew here, live and on replay; ``None`` for every
    one, as in a session opened again from disk. A replayed one says when."""

    return {"type": "repl_start", "name": name} | ({} if at is None else {"at": at})


def subagent_to_wire(task: str, message: dict[str, Any]) -> dict[str, Any]:
    """What a subagent said or did, live and on replay: ``message`` is the replay
    message it would be in the conversation, ``task`` the id of the ``task`` call
    the subagent works for. The call's own ``tool`` events say when it began and
    ended, and carry the task and the report."""

    return {"type": "subagent", "task": task, "message": message}


def snapshot_to_wire(
    messages: list[dict[str, Any]],
    turn: list[dict[str, Any]],
    *,
    busy: bool,
    model: str | None,
    approval_mode: str | None = None,
    context: dict[str, Any] | None = None,
    started_at: float | None = None,
    setups: Sequence[dict[str, Any]] = (),
    queue: Sequence[Queued] = (),
    missed: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """The session as a newly connected front end finds it; the first message.

    ``messages`` replays the recorded conversation, as ``GET
    /sessions/{id}/messages`` does. ``busy`` says a turn is running: ``turn``
    then holds the live messages it has sent so far, for the front end to apply
    as if it had been connected all along, before the turn's next message.
    ``model`` is the one the session runs (``None``: the server's default),
    ``approval_mode`` its approval mode (``ask``, ``workspace`` or ``auto``), and
    ``context`` its context meter (see ``context_to_wire``). ``started_at`` is
    when the running turn began and ``now`` when this was sent (epoch ms, the
    server's clock, as is a turn message's ``at``), so the front end can time
    the turn from its own clock. ``setups`` holds each time a REPL got
    ready, and those that do now (see ``repl_setup_to_wire``). ``queue`` is what waits
    for the agent (see ``queue_to_wire``). ``missed`` holds the messages that said how
    a command from the queue went while no front end was connected.
    """

    wire: dict[str, Any] = {
        "type": "snapshot",
        "messages": messages,
        "turn": turn,
        "busy": busy,
        "model": model,
        "approval_mode": approval_mode,
        "context": context,
        "setups": list(setups),
        "queue": queue_to_wire(queue)["items"],
    }
    if missed:
        wire["missed"] = list(missed)
    if busy and started_at is not None:
        wire["started_at"] = started_at
        wire["now"] = time.time() * 1000
    return wire


def repl_setup_to_wire(
    name: str, task: str | None, setup: Setup, log: Sequence[str]
) -> dict[str, Any]:
    """How far the REPL called ``name`` has come in getting ready, or how that went.

    ``task`` is the call its subagent works for, if it is a subagent's. ``at`` is when
    it began (epoch ms) and tells it from the REPL's other times, and ``ran`` how long
    it has taken (ms). ``status`` is ``running``, then as a call's. ``done`` of
    ``total`` is what the step has come through, 0 of 0 where nothing is counted, and
    ``log`` the lines since the last message of it."""

    ran = time.time() - setup.began if setup.took is None else setup.took
    return {
        "type": "repl_setup",
        "name": name,
        "task": task,
        "at": round(setup.began * 1000),
        "ran": max(0, round(ran * 1000)),
        "status": setup.status,
        "step": setup.now(),
        "done": setup.done,
        "total": setup.total,
        "log": "".join(f"{line}\n" for line in log),
    }


def plugins_changed_to_wire() -> dict[str, Any]:
    """A change of the session's plugins that waited for a turn was applied:
    its plugins, skills and MCP servers are to be read again."""

    return {"type": "plugins_changed"}


def model_to_wire(model: str | None) -> dict[str, Any]:
    """A model switch took effect: the session now runs ``model``."""

    return {"type": "model", "model": model}


def approval_mode_to_wire(mode: str) -> dict[str, Any]:
    """The session's approval mode changed: it now runs in ``mode``."""

    return {"type": "approval_mode", "mode": mode}


def compaction_to_wire(text: str, payload: dict[str, Any]) -> dict[str, Any]:
    """The conversation was compacted: the note to show, plus the trace event's fields.

    Unlike ``notice`` it says nothing about a command finishing, so it can arrive
    in the middle of a turn without ending the client's busy state.
    """

    return {"type": "compaction", "text": text, **payload}


def note_to_wire(text: str) -> dict[str, Any]:
    """A line about the turn to show in the thread, live and on replay.

    Unlike ``notice`` it is not a command's result, so it does not end the busy state.
    """

    return {"type": "note", "text": text}


def next_steps_to_wire(card: dict[str, Any]) -> dict[str, Any]:
    """Where the work stands after a turn (``stands``) and the ``requests`` that could
    follow: shown until the user goes on."""
    return {"type": "next_steps", "stands": card["stands"], "requests": card["requests"]}


def notice_to_wire(text: str, command: str) -> dict[str, Any]:
    """A server-originated system note: what came of ``command`` (/compact, /add-dir)."""

    return {"type": "notice", "text": text, "command": command}


def page_to_wire(number: int, request: dict[str, Any]) -> dict[str, Any]:
    """Have the window use a page: the ``file`` of one it shows, or the ``url`` of one to
    open, and the ``script`` to run there. It answers with ``page_answer`` and ``id``."""
    return {"type": "page", "id": number, **request}


def page_stop_to_wire() -> dict[str, Any]:
    """Have the window end what the script of the last ``page`` still does."""
    return {"type": "page_stop"}


def ui_command(action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """A UI-control command for the front end: an opaque action plus its payload.

    The envelope is fixed; the ``action`` vocabulary belongs to the plugin
    bundle that owns that part of the UI, not to this module.
    """

    return {"type": "ui", "action": action, "payload": payload or {}}
