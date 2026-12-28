"""Session lifecycle: create, resume, list and close sessions, the history of
sessions on disk, and a session's recorded conversation.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from makker.interfaces.server import protocol
from makker.interfaces.server.deps import (
    BasePathDep,
    DefaultsDep,
    ManagerDep,
    UpdaterDep,
    own_folder,
    request_folder,
)
from makker.interfaces.server.manager import SessionBusyError, SessionManager, busy_detail
from makker.interfaces.server.replay import (
    _is_valid_session_id,
    _session_overview,
    _session_state_dir,
    _stored_session,
    replay_events,
)
from makker.interfaces.server.stream import _stream_of
from makker.interfaces.server.updates import Updater
from makker.plugins.base import (
    HttpToolSpec,
    host_context_plugin,
    http_tool_plugin,
)
from makker.plugins.folder import PluginError

router = APIRouter()


class CreateSessionRequest(BaseModel):
    # Plugins to put on the project's list first, as `makker plugins add` does,
    # so the session starts with them. The list itself is the project's.
    plugins: list[str] | None = None
    model: str | None = None
    approval_mode: str | None = None
    workspace: str | None = None
    # The host app's declarative HTTP tools, validated straight into the domain
    # ``HttpToolSpec`` (one schema, no parallel request model to keep in sync).
    tools: list[HttpToolSpec] | None = None
    # What the host application currently has selected: an opaque JSON object of
    # its own identifiers, which the agent is told about and its tools can read.
    host_context: dict[str, Any] | None = None
    # Where the host application's own HTTP API listens, for this launch. Never
    # stored: it describes the application as it is running now, so a remembered
    # one could send the agent somewhere that has since moved or closed.
    host_api: str | None = None


class ResumeSessionRequest(BaseModel):
    model: str | None = None
    approval_mode: str | None = None
    workspace: str | None = None
    # The host's selection *now*, which supersedes what this session was last
    # told. Omitted (or null) means "unchanged": a front end opened outside the
    # host application has nothing to say about the selection, and must not be
    # able to erase it by resuming a session the host started.
    host_context: dict[str, Any] | None = None
    # Re-declared on resume for the same reason they are declared on create: the
    # tools belong to the running application, not to the stored session, and a
    # session resumed without them would come back with the host app's routines
    # missing from an otherwise intact conversation.
    tools: list[HttpToolSpec] | None = None
    host_api: str | None = None


def _host_api_url(value: str | None) -> str | None:
    """Validate the host application's API address, or raise a 400.

    This is the trust boundary: the bundled UI checks the value too, but a
    request can reach here without going through it. The address ends up in URLs
    the agent's tools call, and a plugin may interpolate it into code it
    evaluates, so only a plain http(s) origin (with an optional path prefix) is
    accepted: no credentials, no query, no fragment, and none of the characters
    that let a string escape the literal it is placed in.

    Rejection is an error rather than a silent ``None`` because a malformed
    address is always a caller bug: any real URL passes, and a session whose
    tools quietly cannot reach the application is harder to diagnose than a 400.
    """
    if value is None:
        return None
    candidate = value.strip().rstrip("/")
    if not candidate:
        return None
    parsed = urlparse(candidate)
    unsafe = set("\"'\\`$\n\r\t<>")
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or unsafe & set(candidate)
    ):
        raise HTTPException(
            status_code=400,
            detail=f"host_api must be a plain http(s) address, got {value!r}",
        )
    return candidate


def _request_plugins(
    tools: list[HttpToolSpec] | None, host_context: dict[str, Any] | None = None
) -> list:
    """The plugin layers a session-create request brings with it.

    Two things an embedding application declares per session: the routines it
    exposes to the agent (HTTP tool specs) and what it currently has selected.
    Both are request-scoped rather than installed, because they describe this
    launch, which is also why they travel as plugins instead of as
    arguments threaded through the session bootstrap.
    """
    layers = []
    if tools:
        layers.append(http_tool_plugin("host-app", tools))
    selection = host_context_plugin(host_context)
    if selection is not None:
        layers.append(selection)
    return layers


def _require_credential(model: str) -> None:
    """Raise a structured 400 if ``model``'s provider needs a key we don't have.

    ``model`` is the one the session will run (see ``ServerDefaults.new_session_model``).
    """
    from makker.credentials import missing_credential
    from makker.models import provider_info

    env_var = missing_credential(model)
    if env_var is None:
        return
    info = provider_info(model)
    raise HTTPException(
        status_code=400,
        detail=protocol.credential_required_to_wire(
            provider=info.name if info else "",
            label=info.label if info else model,
            env_var=env_var,
        ),
    )


def _approval_mode(requested: str | None, default: str | None) -> str | None:
    """The mode a request names, else ``default``; a 400 for one that is none."""
    from makker.agent.approval import parse_approval_mode

    try:
        return parse_approval_mode(requested).value if requested else default
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/sessions/history")
def session_history(
    manager: ManagerDep, limit: int = 40, workspace: str | None = None
) -> dict[str, Any]:
    """A project's resumable sessions on disk (default: the server's own
    folder), newest first, with a title and the plugins each started with.

    A session's title comes from its stored ``title`` file (the first-prompt or
    LLM name). When that is missing (its titling never persisted) we fall back to
    deriving a title from the first user prompt, so a real conversation still
    shows in history instead of vanishing. Only a session with no prompt at all
    (an abandoned new-chat) is omitted.

    Ordered by last activity (the most recently used first), from each trace's
    last event time, since that is what a user looks for — not when the session
    was first created.

    Each entry also says whether the session is still ``live``: its host is in
    memory, so its Julia kernel and REPL state survive a resume, where a session
    that has been evicted replays from disk against a fresh Julia. Read from the
    in-memory registry, so it costs no disk access and is only ever true for this
    server process.

    Deliberately not reported: whether a connection is attached. It is true of
    the session you just left until its disconnect teardown finishes, so a
    history refresh right after "New chat" would mark it as in use by someone
    else, and one browser client is the normal case anyway.
    """
    from makker.paths import workspace_state_dir
    from makker.session import derive_session_title, last_write, session_info, sessions_root

    folder = request_folder(workspace)
    live_ids = set(manager.list_ids())
    limit = max(0, limit)

    root = sessions_root(workspace_state_dir(folder))
    written = {d: at for d in root.iterdir() if (at := last_write(d))} if root.is_dir() else {}
    sessions: list[dict[str, Any]] = []
    for state_dir in sorted(written, key=written.__getitem__, reverse=True):
        # A chat was last used no later than its trace was last written. Once
        # ``limit`` chats were used after that, neither this one nor any older
        # one is among the newest, and their traces are left unopened.
        at = datetime.fromtimestamp(written[state_dir], UTC).isoformat()
        if sum(s["last_active"] >= at for s in sessions) >= limit:
            break
        info = session_info(state_dir)
        plugins, first_prompt, last_active = _session_overview(info.state_dir)
        title = info.title or (derive_session_title(first_prompt) if first_prompt else None)
        if not title:
            continue  # no stored title and no prompt: an empty/abandoned new-chat
        # A turn goes on without a page, so a chat left while it works still works.
        host = manager.get(info.session_id) if info.session_id in live_ids else None
        stream = host.turn_stream if host is not None else None
        sessions.append(
            {
                "id": info.session_id,
                "title": title,
                "started": info.started.isoformat(),
                "last_active": last_active or info.started.isoformat(),
                "plugins": plugins,
                "live": info.session_id in live_ids,
                "working": bool(stream is not None and stream.working),
                "waiting": bool(host is not None and host.awaits_approval),
            }
        )
    sessions.sort(key=lambda s: s["last_active"], reverse=True)
    return {"sessions": sessions[:limit]}


@router.get("/sessions/{session_id}/messages")
def session_messages(session_id: str, manager: ManagerDep, base_path: BasePathDep) -> Response:
    """The full conversation for replay on resume, in the live wire shape.

    Emits the same message types the WebSocket streams during a turn — user
    and assistant text, reasoning, tool calls paired with their results, and
    views — so a reopened chat reconstructs inline exactly as it looked when
    the user left it, tool cards and all. Whether replayed plots keep their
    live URLs depends on the session: a still-running host with a live plot
    server has the figures it still serves alive, while a from-disk resume
    restarted Julia, so its recorded live URLs are dead and the embeds fall
    back to their saved posters. A page that still holds a figure's frame (an
    in-page switch back) keeps it; one that doesn't (after a reload) opens a
    new view, which takes the figure over (see ``MakkerWebViews``).
    """
    host = manager.get(session_id)
    state_dir = host.session.state_dir if host else _session_state_dir(session_id)
    if state_dir is None:
        raise HTTPException(status_code=404, detail="no such session")
    from makker.trace import TraceLog

    with TraceLog.open_readonly(state_dir / "trace.sqlite") as log:
        events = list(log.iter_events())
    live = host is not None and host.session.web_plot_port is not None
    bp = host.session.base_path if host is not None else base_path
    routes = host.session.live_routes if live else None
    messages = replay_events(events, session_id, live=live, live_routes=routes, base_path=bp)
    return Response(protocol.wire_json({"messages": messages}), media_type="application/json")


def _refuse_while_updating(updater: Updater) -> None:
    if updater.running:
        raise HTTPException(
            status_code=409,
            detail="Makker is updating. Start a session when it has finished.",
        )


@router.post("/sessions")
async def create_session(
    req: CreateSessionRequest, manager: ManagerDep, updater: UpdaterDep, defaults: DefaultsDep
) -> dict[str, str]:
    _refuse_while_updating(updater)
    workspace = request_folder(req.workspace)
    if workspace is None and own_folder() is None:
        # Started outside a project: a session is in a folder the user opens.
        raise HTTPException(status_code=400, detail="Open a folder to start a chat in.")
    model = req.model or defaults.new_session_model(workspace)
    # Refuse before standing up the kernel if the model has no key: the UI
    # shows a key prompt on this structured error, then retries the create.
    _require_credential(model)
    # Likewise validate the rest up here, so a refusal cannot leave a live
    # session behind that no caller knows the id of.
    approval_mode = _approval_mode(req.approval_mode, defaults.new_session_approval())
    host_api = _host_api_url(req.host_api)
    try:
        if req.plugins:
            from makker.paths import workspace_root
            from makker.plugins import listing

            await asyncio.to_thread(listing.put_on, workspace or workspace_root(), req.plugins)
        host = await manager.create(
            model=model,
            approval_mode=approval_mode,
            workspace=workspace,
            plugins=_request_plugins(req.tools, req.host_context),
        )
    except (KeyError, PluginError) as exc:  # a plugin that is nothing
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # The agent already carries the selection (it was built with the layer
    # above); this records it on the session, so it is persisted for a later
    # resume, visible in the trace, and readable by plugin tools. The API
    # URL is only ever read from the session, so assigning it is all it needs.
    host.set_host_context(req.host_context, rebuild=False)
    host.session.host_api = host_api
    if host.model:
        from makker.recent_models import record_recent_model

        record_recent_model(host.model)
    return {"session_id": host.session_id}


@router.get("/sessions")
def list_sessions(manager: ManagerDep, updater: UpdaterDep) -> dict[str, Any]:
    """The live sessions, and whether something is at work that would be lost if the
    server stopped: a turn, a job or an update."""
    return {
        "sessions": manager.list_ids(),
        "busy": updater.running or any(host.busy or host.holds_work for host in manager.hosts()),
    }


@router.post("/sessions/{session_id}/resume")
async def resume_session(
    session_id: str,
    req: ResumeSessionRequest,
    manager: ManagerDep,
    updater: UpdaterDep,
    defaults: DefaultsDep,
) -> dict[str, Any]:
    if not _is_valid_session_id(session_id):
        raise HTTPException(status_code=404, detail="no such session")
    _refuse_while_updating(updater)
    # Validated before anything is reattached or rebuilt, so a bad address
    # cannot leave a session half-resumed.
    host_api = _host_api_url(req.host_api)
    existing = manager.get(session_id)
    if existing is not None:
        # Another connection is using it: re-resuming would build a fresh kernel
        # and tear the live one down under it, so refuse.
        if existing.attached:
            raise HTTPException(
                status_code=409, detail="session is already open in another connection"
            )
        # Still live (the user navigated away and came back, or the socket dropped
        # and reconnected): reattach as-is. The live host is authoritative
        # because an in-session model or approval change already updated it via the
        # set_model/set_approval command. Re-applying the resume request's values
        # here would let a stale UI value clobber the user's in-session choice on
        # every reconnect: the UI always reports the default model by name (it does
        # not know the server's --model), and it never sends the approval mode, so
        # the request's defaults do not reflect what the session is actually using.
        # The kernel, history, and live REPL are untouched.
        manager.promote(session_id)
        # The host's selection is the exception to "the live host is
        # authoritative": it describes the application right now, not this
        # session's earlier settings, so a reattach carries it over. A turn may
        # still be running (it outlives its socket), and the rebuild a change
        # triggers must not happen under it, so the stream applies it now or
        # when that turn ends.
        if req.host_context is not None:
            await _stream_of(existing).set_host_context(req.host_context)
        # Likewise the API URL, which moves whenever the application restarts:
        # a session reattached against a stale port would only find a closed
        # door. Sent on every resume, so its absence genuinely means "no host".
        existing.session.host_api = host_api
        return {"session_id": existing.session_id, "kernel_restarted": False}
    # Not live anymore (evicted, or a new server): resume from disk, which starts
    # a fresh kernel — the conversation is restored but in-memory REPL state is not.
    #
    # The selection the rebuilt agent is told about is the request's if the
    # front end is running inside the host application, and otherwise the one
    # stored with the session. It has to be resolved here, before the build,
    # because it is a system-prompt layer: reading it after start would mean
    # rebuilding the agent we just built.
    from makker.session import read_host_context, recorded_model, resumed_approval

    stored = _stored_session(session_id)
    if stored is None:  # before anything starts a kernel for it
        raise HTTPException(status_code=404, detail="no such session")
    state_dir, folder = stored
    # The folder its record is kept for is the one it ran in, and runs in again.
    workspace = request_folder(req.workspace or str(folder))
    # The model it last ran, unless the request names one.
    model = req.model or recorded_model(state_dir) or defaults.new_session_model(workspace)
    _require_credential(model)
    in_effect = resumed_approval(defaults.new_session_approval(), state_dir)
    approval_mode = _approval_mode(req.approval_mode, in_effect)
    host_context = req.host_context
    if host_context is None:
        host_context = read_host_context(state_dir)
    try:
        host = await manager.resume(
            session_id,
            model=model,
            approval_mode=approval_mode,
            workspace=workspace,
            plugins=_request_plugins(req.tools, host_context),
        )
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # The resumed session read its own stored selection on the way up. Defer to
    # that when the request carried none: a front end running outside the host
    # application has nothing to say about the selection, and adopting its
    # silence as "nothing selected" would erase what the session was working on.
    host.set_host_context(
        req.host_context if req.host_context is not None else host.session.host_context,
        rebuild=False,
    )
    host.session.host_api = host_api
    return {"session_id": host.session_id, "kernel_restarted": True}


async def _stop(manager: SessionManager, session_id: str) -> bool:
    """Stop a live session, turn and all; a 409 if another connection holds it."""
    try:
        return await manager.stop(session_id)
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=busy_detail(exc)) from exc


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str, manager: ManagerDep, force: bool = False
) -> dict[str, bool]:
    """Close a live session. Its record stays, so it can be resumed.

    Refuses to tear down a session a connection is still driving — closing its
    kernel/checkpointer under a running turn would crash that turn. The client
    closes its WebSocket first (which detaches), so this only blocks a stray
    delete of an in-use session. The check-and-close is one atomic step in the
    manager, so a connection can't attach in a gap and lose its kernel mid-turn.
    A session whose jobs still run is refused too: they would end with it.
    Shutdown still force-closes via manager.aclose.

    ``force`` is the user stopping the session: a turn still running is
    cancelled first, a connection that has only just been closed is waited for,
    and its jobs end with it.
    """
    if force:
        closed = await _stop(manager, session_id)
    else:
        try:
            closed = await manager.close(session_id, require_idle=True)
        except SessionBusyError as exc:
            detail = "session is open in a connection; close it first"
            raise HTTPException(
                status_code=409, detail=busy_detail(exc) if exc.jobs else detail
            ) from exc
    if not closed:
        raise HTTPException(status_code=404, detail="no such session")
    return {"ok": True}


class RenameSessionRequest(BaseModel):
    title: str


@router.patch("/sessions/history/{session_id}")
async def rename_session(
    session_id: str, req: RenameSessionRequest, manager: ManagerDep
) -> dict[str, str]:
    """Give a session, open or not, the title its listings show.

    On the event loop, not in a worker thread: an open session's trace is written
    from the thread that opened it.
    """
    from makker.session import clean_title, retitle_stored_session

    title = clean_title(req.title)
    if not title:
        raise HTTPException(status_code=400, detail="A title needs some text.")
    host = manager.get(session_id)
    if host is not None:
        host.titled = True  # the title a model would give must not replace this one
        host.session.retitle(title)
        return {"title": title}
    state_dir = _session_state_dir(session_id)
    if state_dir is None:
        raise HTTPException(status_code=404, detail="no such session")
    retitle_stored_session(state_dir, title)
    return {"title": title}


@router.delete("/sessions/history/{session_id}")
async def delete_session_history(session_id: str, manager: ManagerDep) -> dict[str, bool]:
    """Delete a session's record, closing the session first if it is live.

    What the session wrote under the project's output folder stays.
    """
    from makker.session import delete_session_record

    host = manager.get(session_id)
    state_dir = host.session.state_dir if host else _session_state_dir(session_id)
    if state_dir is None:
        raise HTTPException(status_code=404, detail="no such session")
    await _stop(manager, session_id)
    try:
        delete_session_record(state_dir)
    except OSError as exc:
        raise HTTPException(
            status_code=409, detail=f"Could not delete this session's files: {exc}"
        ) from exc
    return {"ok": True}
