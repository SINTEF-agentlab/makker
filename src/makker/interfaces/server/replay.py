"""A recorded session, read back for the browser.

``replay_events`` turns a session's trace into the messages the turn stream sends
live, so a reopened chat renders as it did; ``artifact_wire_events`` is the
artifact part of that, which the live stream uses too. The rest finds a session's
record on disk and summarizes it for the history list.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from functools import lru_cache
from pathlib import Path
from typing import Any

from makker.interfaces.server import protocol
from makker.interfaces.server.urls import public_url
from makker.progress import Setup
from makker.session import last_write
from makker.trace import schema
from makker.trace.subagents import task_of, unwrapped


def _artifact_url(session_id: str, rel: str, *, base_path: str = "") -> str:
    """The fetch URL for a session artifact given its workspace-relative path."""
    rel = rel[len("artifacts/") :] if rel.startswith("artifacts/") else rel
    return public_url(base_path, f"/sessions/{session_id}/artifacts/{rel}")


def artifact_wire_events(
    payloads: list[dict[str, Any]],
    session_id: str,
    *,
    live: bool = True,
    live_routes: Collection[str] | None = None,
    base_path: str = "",
) -> list[dict[str, Any]]:
    """Wire events for produced artifacts: interactive HTML as ``viz``, the rest as ``artifact``.

    An HTML artifact (an interactive plot, or a page) becomes a ``viz``
    the front end pins to its canvas, carrying the artifact's ``kind``, ``slot``,
    and a ``poster`` image URL when one was saved alongside.

    ``live=False`` is for replaying a resumed session: the Julia process (and with
    it any Bonito server that backed a live plot) has restarted, so a recorded
    ``live_url`` is dead. The figure then falls back to its saved PNG poster, shown
    inline as a static image, instead of an embed pointing at a gone server.

    ``live_routes``, when given, are the routes the live server still serves: a
    figure closed or released since it was recorded falls back to its poster too.

    ``base_path`` prefixes site-relative URLs when the UI is served under a public
    path (e.g. ``/restricted``); durable artifact records stay unprefixed.
    """
    events: list[dict[str, Any]] = []
    live_prefix = f"/live/{session_id}"
    for payload in payloads:
        if payload.get("kind") == "linked":
            continue  # the copy of a picture the reply itself shows
        url = _artifact_url(session_id, str(payload.get("path") or ""), base_path=base_path)
        live_url = payload.get("live_url") if live else None
        if live_url and live_routes is not None:
            route = str(live_url).removeprefix(live_prefix)
            live_url = live_url if route in live_routes else None
        poster = payload.get("poster")
        poster_url = _artifact_url(session_id, str(poster), base_path=base_path) if poster else None
        kind = payload.get("kind")
        # A plot or a page is a canvas view; a bare image or file is a plain artifact.
        if live_url or payload.get("mime") == "text/html" or kind == "plot":
            # What to embed: the live Bonito server while it's up, else the static
            # HTML record, else the saved poster image. On resume the live server is
            # gone, so a live plot falls back to its still-on-disk PNG poster instead
            # of a dead live URL — the figure stays viewable, just not interactive.
            if live_url:
                view_url = public_url(base_path, str(live_url))
            elif payload.get("mime") == "text/html":
                view_url = url
            else:
                view_url = poster_url or url
            size_px = payload.get("size_px") or [None, None]
            events.append(
                protocol.viz_to_wire(
                    view_url,
                    title=payload.get("caption"),
                    kind=str(kind or "plot"),
                    poster=poster_url,
                    slot=payload.get("slot"),
                    live=bool(live_url),
                    # A plot with recorded code can be replayed: name its trace
                    # record so the front end can ask for a re-run (regenerate a
                    # dead view, or serve an independent popout figure).
                    record=(str(payload.get("path")) if payload.get("source_code") else None),
                    width=size_px[0],
                    height=size_px[1],
                    authored=payload.get("authored_px"),
                    tool_call_id=payload.get("tool_call_id"),
                    task=payload.get("task"),
                    file=payload.get("linked_from"),
                )
            )
        else:
            events.append(protocol.artifact_to_wire(payload, url=url))
    return events


def replay_events(
    events: list[Any],
    session_id: str,
    *,
    live: bool = False,
    live_routes: Collection[str] | None = None,
    base_path: str = "",
) -> list[dict[str, Any]]:
    """Wire messages that reconstruct a recorded conversation for a resumed session.

    The trace-event analogue of the live ``protocol.to_wire`` path: it maps each
    persisted event (user/assistant/reasoning text, tool calls paired with their
    results, artifacts) to the same wire messages the WebSocket streams during a
    turn, so a reopened chat renders identically, tool cards and all. Kept as one
    function (not inlined in the endpoint) so the replay mapping lives in a single,
    testable place. ``live`` says whether the session's live plot server is still
    running (its figures alive); without it a recorded live URL is dead and the
    figure falls back to its poster. ``live_routes`` narrows that to the figures
    the server still serves.
    """

    items: list[dict[str, Any]] = []
    # Tool calls whose result was recorded. One without was stopped with its turn, or
    # is an update of the plan, whose result was not always recorded; without a
    # terminal event their replayed card would spin forever, so we synthesize one.
    ended = {
        (task_of(ev), unwrapped(ev).payload.get("tool_call_id"))
        for ev in events
        if unwrapped(ev).kind == schema.TOOL_RESULT
    }
    waiting_since = _waiting_since(events)
    for ev in events:
        if ev.kind == schema.MESSAGE_USER and ev.payload.get("note"):
            continue  # said to the agent for the user, not by them
        task = task_of(ev)
        did = unwrapped(ev)
        if (wire := protocol.recorded_to_wire(did)) is not None:
            wires = [wire]
            name, cid = did.payload.get("name"), did.payload.get("id")
            if did.kind == schema.TOOL_CALL and (task, cid) not in ended:
                # A subagent ends with a report unless its turn was stopped, or
                # waits for an approval, after which it goes on.
                delegated = task is not None or name == schema.TASK_TOOL
                if not (delegated and waiting_since is not None and ev.id > waiting_since):
                    end = "finished" if name == "write_todos" else "stopped"
                    wires.append(
                        protocol.replay_tool_event(
                            event=end, name=name, tool_call_id=cid, at=wire.get("at")
                        )
                    )
            items.extend(
                wires if task is None else (protocol.subagent_to_wire(task, w) for w in wires)
            )
        elif ev.kind == schema.CONTEXT_COMPACTION:
            items.append(protocol.compaction_to_wire(schema.COMPACTION_NOTE, ev.payload))
        elif ev.kind == schema.TURN_NO_REPLY:
            items.append(protocol.note_to_wire(schema.NO_REPLY_NOTE))
        elif ev.kind == schema.MCP_SERVERS:
            from makker.mcp_servers import ServerStatus, start_notes

            statuses = [ServerStatus.from_payload(s) for s in ev.payload.get("servers") or ()]
            notes = start_notes(statuses, ev.payload.get("window"))
            items.extend(protocol.note_to_wire(note) for note in notes)
        elif ev.kind == schema.ARTIFACT:
            items.extend(
                artifact_wire_events(
                    [ev.payload],
                    session_id,
                    live=live,
                    live_routes=live_routes,
                    base_path=base_path,
                )
            )
    # What could follow the last turn, unless the user has gone on since.
    kinds = (schema.MESSAGE_USER, schema.NEXT_STEPS)
    last = next((ev for ev in reversed(events) if ev.kind in kinds), None)
    if last is not None and last.kind == schema.NEXT_STEPS:
        items.append(protocol.next_steps_to_wire(last.payload))
    return items


def recorded_setups(events: list[Any]) -> list[dict[str, Any]]:
    """Each time a REPL of the session got ready, as the live messages say it."""
    wires = []
    for ev in events:
        did = unwrapped(ev)
        if did.kind == schema.REPL_SETUP:
            setup = Setup.recorded(did.payload)
            name = str(did.payload.get("name"))
            wires.append(protocol.repl_setup_to_wire(name, task_of(ev), setup, setup.log))
    return wires


def _waiting_since(events: list[Any]) -> int | None:
    """The id of the event that began a turn now paused on an approval, or None
    when no approval is waiting for its answer."""
    prompt = asked = answered = 0
    for ev in events:
        if ev.kind == schema.MESSAGE_USER:
            prompt = ev.id
        elif ev.kind == schema.HITL_REQUEST:
            asked = ev.id
        elif ev.kind == schema.HITL_RESPONSE:
            answered = ev.id
    return prompt if asked > max(prompt, answered) else None


# What counts as working on a session, for ordering the history list.
_ACTIVITY_KINDS = (schema.MESSAGE_USER, schema.MESSAGE_ASSISTANT)


def _session_overview(state_dir: Path) -> tuple[list[str], str | None, str | None]:
    """A persisted session's plugins at its start, first user prompt, and
    last-activity time.

    Used to label the history list, give an untitled session a fallback title, and
    order the list by when each was last used. Read once for each time the trace was
    written: opening it costs milliseconds, and the page asks for the whole list every
    few seconds while another chat works. Returns ``([], None, None)`` on a
    missing/unreadable trace.
    """
    try:
        return _read_overview(state_dir, last_write(state_dir))
    except Exception:
        return [], None, None


@lru_cache(maxsize=512)
def _read_overview(
    state_dir: Path, _written: float | None
) -> tuple[list[str], str | None, str | None]:
    from makker.trace import TraceLog

    with TraceLog.open_readonly(state_dir / "trace.sqlite") as log:
        start = log.first_payload(schema.SESSION_START) or {}
        user = log.first_payload(schema.MESSAGE_USER) or {}
        plugins = schema.plugins_at_start(start)
        content = user.get("content")
        first_prompt = content if isinstance(content, str) else None
        # What was last *said*, not the last event of any kind: resuming a
        # session writes lifecycle events, and counting those sent a chat to
        # the top of the list just for being opened.
        last = log.last_timestamp_of(_ACTIVITY_KINDS) or log.last_timestamp()
        return plugins, first_prompt, last


# A session id is server-generated and shaped like ``2026-06-21-2315-3f2a`` (plus
# an optional title slug). Validate the shape so a client-supplied id can never be
# a path traversal (``..``, separators, encoded slashes) into ``mkdir`` or a read.
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _is_valid_session_id(session_id: str) -> bool:
    return bool(_SESSION_ID_RE.match(session_id)) and ".." not in session_id


def _stored_session(session_id: str) -> tuple[Path, Path] | None:
    """A (possibly not-loaded) session's state dir and the folder it ran in:
    the server's own folder, or another project's."""
    from makker import projects
    from makker.paths import workspace_root

    if not _is_valid_session_id(session_id):
        return None
    found = projects.find_session(session_id, first=workspace_root())
    if found is None:
        return None
    state_dir, _ = found
    # Belt-and-braces against traversal: the id names a folder of its own.
    if state_dir.resolve().parent != state_dir.parent.resolve():
        return None
    return found


def _session_state_dir(session_id: str) -> Path | None:
    """The on-disk state dir for a (possibly not-loaded) session, if it exists."""
    found = _stored_session(session_id)
    return found[0] if found else None


def _session_workspace(session_id: str) -> Path | None:
    """The folder a stored session ran in, if the session exists."""
    found = _stored_session(session_id)
    return found[1] if found else None
