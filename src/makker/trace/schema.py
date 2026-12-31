"""Single home for the trace event vocabulary.

Writers and readers import these constants instead of restating string
literals, so a typo is an ImportError instead of a silently dropped or
never-rendered event. Payload shapes are documented in docs/trace.md
(kept additive: new fields and kinds only, no migrations); the payload
constructors below cover the two shapes built in several places.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

SESSION_START = "session_start"
SESSION_RESUME = "session_resume"
SESSION_TITLE = "session_title"
SESSION_END = "session_end"
# A REPL was started again while the session went on, whoever or whatever did it:
# the variables of the calls before it are gone, as they are after a resume.
REPL_RESTART = "repl_restart"
# A REPL got ready, or failed to: how long it took, its steps and what they printed.
REPL_SETUP = "repl_setup"

MESSAGE_USER = "message_user"
MESSAGE_ASSISTANT = "message_assistant"
MESSAGE_REASONING = "message_reasoning"
MODEL_USAGE = "model_usage"
# The model an agent was built with for this session, its settings and window:
# recorded at the start, on a resume and on every switch.
MODEL = "model"

TOOL_CALL = "tool_call"
TOOL_RESULT = "tool_result"
# Something a subagent said or did: one of the message, usage and tool kinds
# above, wrapped with the ``task`` call it works for (see ``trace.subagents``).
SUBAGENT = "subagent"
# The tool that hands a task to a subagent.
TASK_TOOL = "task"
HITL_REQUEST = "hitl_request"
HITL_RESPONSE = "hitl_response"
CONTEXT_COMPACTION = "context_compaction"
# The note every front end shows when the conversation was compacted, by /compact
# or automatically. The trace and transcripts keep the details.
COMPACTION_NOTE = "Context compacted."
# Older tool results moved out of the conversation into files to free context.
CONTEXT_OFFLOAD = "context_offload"
# A turn ended on a model reply with no text and no tool call; every reader shows
# it as ``NO_REPLY_NOTE``.
TURN_NO_REPLY = "turn_no_reply"
NO_REPLY_NOTE = "The model stopped without a reply."

ARTIFACT = "artifact"
UPLOAD = "upload"
# The two directions of the user-interface channel: a tool appends UI_COMMAND to
# drive the front end, the front end reports back as UI_EVENT.
UI_COMMAND = "ui"
UI_EVENT = "ui_event"
# The host application's current selection, recorded whenever it is adopted or
# changes, so a session's transcript shows which of the app's objects the agent
# was working on at each point.
HOST_CONTEXT = "host_context"
# The MCP servers a session started with and how each fared, so a transcript
# says which outside tools were there.
MCP_SERVERS = "mcp_servers"
# The session's plugin list after a change, with what was added or removed and
# by whom (the user or the agent).
PLUGINS = "plugins"
# A command the session ran as a job: one event when it starts and one when it
# is seen to have ended, with how (``jobs.manager.trace_payload``).
JOB = "job"
# Where the work stood after a turn and what could follow (``agent.next_steps``): a front
# end shows it until the user goes on.
NEXT_STEPS = "next_steps"

EVAL_TARGET = "eval_target"
EVAL_RESULT = "eval_result"

ALL_KINDS: frozenset[str] = frozenset(
    {
        SESSION_START,
        SESSION_RESUME,
        SESSION_TITLE,
        SESSION_END,
        REPL_RESTART,
        REPL_SETUP,
        MESSAGE_USER,
        MESSAGE_ASSISTANT,
        MESSAGE_REASONING,
        MODEL_USAGE,
        MODEL,
        TOOL_CALL,
        TOOL_RESULT,
        SUBAGENT,
        HITL_REQUEST,
        HITL_RESPONSE,
        CONTEXT_COMPACTION,
        CONTEXT_OFFLOAD,
        TURN_NO_REPLY,
        ARTIFACT,
        UPLOAD,
        UI_COMMAND,
        UI_EVENT,
        HOST_CONTEXT,
        MCP_SERVERS,
        PLUGINS,
        JOB,
        NEXT_STEPS,
        EVAL_TARGET,
        EVAL_RESULT,
    }
)


def plugins_at_start(payload: Any) -> list[str]:
    """The plugins a session's ``session_start`` event says it works with, or
    the simulator a trace from before plugins names."""
    if not isinstance(payload, dict):
        return []
    plugins = payload.get("plugins")
    if isinstance(plugins, list) and plugins:
        return [str(name) for name in plugins]
    return [str(payload["simulator"])] if payload.get("simulator") else []


def plugins_in_session(start: Any, changes: Iterable[Any] = ()) -> list[str]:
    """Every plugin a session worked with: those it started with (``start`` is
    its ``session_start`` payload), then those its ``plugins`` events added."""
    names = dict.fromkeys(plugins_at_start(start))
    for payload in changes:
        if isinstance(payload, dict):
            names.update(dict.fromkeys(str(name) for name in payload.get("plugins") or []))
    return list(names)


def started_with(payload: Any) -> str:
    """What a session's ``session_start`` event says it works with, as a line."""
    return ", ".join(plugins_at_start(payload))


def plugins_after(payload: Any) -> str:
    """What a session works with after a ``plugins`` event, as a line."""
    plugins = payload.get("plugins") if isinstance(payload, dict) else None
    return ", ".join(str(name) for name in plugins or [])


def plugins_changed(payload: Any) -> str:
    """A ``plugins`` event as a line: what changed, by whom, and the list after."""
    if not isinstance(payload, dict):
        return ""
    added, removed, by = payload.get("added"), payload.get("removed"), payload.get("by")
    what = f"added {added}" if added else f"removed {removed}" if removed else "changed"
    return what + (f" by the {by}" if by else "") + f"; now {plugins_after(payload) or 'none'}"


def model_payload(
    *,
    model: str,
    window: int,
    window_source: str,
    compact_at: int,
    offload_at: int,
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Payload for a ``MODEL`` event.

    ``window`` is the input window in tokens and ``window_source`` where it came
    from (``provider``, ``ollama`` or ``assumed``); ``compact_at`` is the context
    size at which automatic compaction runs, and ``offload_at`` the one at which
    older tool results start moving to files; ``settings`` are the reasoning and
    output settings the model was built with.
    """
    return {
        "model": model,
        "window": window,
        "window_source": window_source,
        "compact_at": compact_at,
        "offload_at": offload_at,
        "settings": settings,
    }


# The tools that say they failed with an "ERROR: …" reply. Sessions recorded
# before that reply also set the result's error status have it as a success.
_ERROR_REPLY_TOOLS = frozenset(
    {
        "run_julia",
        "reset_julia",
        "plot_julia",
        "recapture_julia_plot",
        "close_julia_plots",
        # Their names before 0.7.0.
        "recapture_plot",
        "close_plots",
        "run_python",
        "reset_python",
        "start_job",
        "list_jobs",
        "wait_job",
        "stop_job",
    }
)


def result_failed(payload: dict[str, Any]) -> bool:
    """Whether a ``TOOL_RESULT`` says its call failed."""
    if payload.get("status") == "error":
        return True
    content = payload.get("content")
    return (
        payload.get("name") in _ERROR_REPLY_TOOLS
        and isinstance(content, str)
        and content.startswith("ERROR:")
    )


def offload_payload(*, count: int, freed_tokens: int) -> dict[str, Any]:
    """Payload for a ``CONTEXT_OFFLOAD`` event: how many tool results moved to
    files, and about how many tokens that freed."""
    return {"count": count, "freed_tokens": freed_tokens}


def compaction_payload(
    *,
    summarized: int | None,
    kept: int | None,
    offloaded: bool,
    manual: bool = False,
    cutoff: int | None = None,
    freed_tokens: int | None = None,
) -> dict[str, Any]:
    """Payload for a ``CONTEXT_COMPACTION`` event.

    ``summarized``/``kept`` are message counts (None when a writer cannot
    know one); ``offloaded`` says whether the summarized turns were saved
    to a recoverable file. ``cutoff`` is the compaction's position in the
    checkpointed message list. It only grows from one compaction to the next,
    so it identifies a compaction and keeps any one from being recorded twice.
    ``freed_tokens`` is about how much smaller the summary made the context.
    """
    return {
        "summarized": summarized,
        "kept": kept,
        "offloaded": offloaded,
        "manual": manual,
        "cutoff": cutoff,
        "freed_tokens": freed_tokens,
    }


def tool_call_payload(*, id: str | None, name: str | None, args: Any) -> dict[str, Any]:
    """Payload for a ``TOOL_CALL`` event: the call as it was made."""
    return {"id": id, "name": name, "args": args}


def tool_result_payload(
    *, tool_call_id: str | None, name: str | None, content: str, status: str | None
) -> dict[str, Any]:
    """Payload for a ``TOOL_RESULT`` event: the result text and its status."""
    return {"tool_call_id": tool_call_id, "name": name, "content": content, "status": status}


def subagent_payload(*, task: str | None, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Payload for a ``SUBAGENT`` event: an event as the agent's own would be
    recorded, and the id of the ``task`` call the subagent works for."""
    return {"task": task, "kind": kind, "payload": payload}


def artifact_payload(
    *,
    path: str,
    mime: str,
    caption: str,
    tool_call_id: str | None = None,
    task: str | None = None,
    format: str | None = None,
    kind: str | None = None,
    size_px: Sequence[int] | None = None,
    authored_px: Sequence[int] | None = None,
    dpi: int | None = None,
    slot: str | None = None,
    source_code: str | None = None,
    poster: str | None = None,
    live_url: str | None = None,
    linked_from: str | None = None,
) -> dict[str, Any]:
    """Payload for an ``ARTIFACT`` event: one field set for every writer.

    ``path`` is relative to the session output dir. ``task`` is the ``task``
    call of the subagent whose call made it, None for the agent's own: a call's
    id is not always its own across them. ``kind`` routes the
    browser viz ("plot", "page"), while anything else ("snapshot", for
    what the agent shows) shows inline; ``poster`` and ``live_url`` carry the
    interactive plot's thumbnail and live view when they exist. Kind "step"
    is a picture a call made on the way, which stays beside that call. Kind
    "linked" is the copy of a picture a reply links, which the reply itself
    shows; ``linked_from`` is the file a copy was made from.
    """
    return {
        "path": path,
        "mime": mime,
        "caption": caption,
        "tool_call_id": tool_call_id,
        "task": task,
        "format": format,
        "kind": kind,
        "size_px": list(size_px) if size_px is not None else None,
        # The size the figure's code built it at, before any panel fit resized
        # it: what a later re-fit anchors its squash floor to, so repeated
        # refits never ratchet a wide layout narrower and narrower.
        "authored_px": list(authored_px) if authored_px is not None else None,
        "dpi": dpi,
        "slot": slot,
        "source_code": source_code,
        "poster": poster,
        "live_url": live_url,
        "linked_from": linked_from,
    }
