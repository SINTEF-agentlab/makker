"""The MCP servers dialog: a session's servers, and changes to them.

Every change answers with the new list. A change that starts or stops a server
restarts the session's servers and rebuilds its agent, so it is refused, before
anything is saved, while a turn runs or waits on an approval, or another change
is under way (``SessionHost.restart_mcp``). Adding a server that is a program
starts that program on this machine, which anyone who can use this server could
already do through the agent's shell.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from makker.interfaces.server.deps import ManagerDep
from makker.mcp_servers import (
    ORIGIN_PROJECT,
    McpConfigError,
    ServerEntry,
    add_server,
    disabled_servers,
    load_servers,
    project_config_file,
    read_servers,
    remove_server,
    safe_server_name,
    set_server_allowed,
    set_server_enabled,
    transport_of,
    trust_server,
    user_config_file,
)
from makker.paths import workspace_root
from makker.session_host import HostBusy

router = APIRouter()


class NewServer(BaseModel):
    name: str
    config: dict[str, Any]
    scope: str = "user"


class ServerChange(BaseModel):
    enabled: bool | None = None
    allowed: bool | None = None
    trusted: bool | None = None
    digest: str | None = None  # with trusted: the entry the user was shown


def _host(manager: Any, session_id: str) -> Any:
    host = manager.get(session_id)
    if host is None:
        raise HTTPException(status_code=404, detail="no such session")
    return host


def _entries(host: Any) -> list[ServerEntry]:
    workspace = host.workspace or workspace_root()
    return load_servers(workspace, launch=host.mcp_launch or ())


def _listing(host: Any) -> dict[str, Any]:
    workspace = host.workspace or workspace_root()
    try:
        entries = _entries(host)
        problem = None
    except McpConfigError as exc:
        entries, problem = [], str(exc)
    # How each fared in this session, while its entry is the one that started.
    statuses = {status.name: status for status in host.mcp_servers}
    allowed = host.approval.allowlist
    servers = []
    for entry in entries:
        status = statuses.get(entry.name)
        if status is not None and status.digest != entry.digest:
            status = None
        config = entry.config
        servers.append(
            {
                "name": entry.name,
                "origin": entry.origin,
                "transport": transport_of(config),
                "target": config.get("url")
                or " ".join([str(config.get("command", "")), *map(str, config.get("args") or ())]),
                "enabled": entry.enabled,
                "trusted": entry.trusted,
                "allowed": f"mcp:{safe_server_name(entry.name)}" in allowed,
                # The entry itself, for the user to read before trusting it.
                "config": dict(config),
                "digest": entry.digest,
                # How it fared in this session; "" when the config changed since.
                "state": status.state if status else "",
                "detail": status.detail if status else "",
                "tools": list(status.tools) if status else [],
            }
        )
    return {
        "servers": servers,
        # Started with --no-mcp: changes are saved, and used from the next session.
        "off": host.mcp_launch is None,
        "problem": problem,
        "files": {"user": str(user_config_file()), "project": str(project_config_file(workspace))},
    }


async def _restart(host: Any, change: Any = None) -> dict[str, Any]:
    """Make ``change`` and start the servers again; 409, with nothing saved, when the
    session cannot take it now, and 400 for an entry that is not right."""
    try:
        await host.restart_mcp(change)
    except HostBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except McpConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _listing(host)


def _file(workspace: Any, scope: str) -> Any:
    if scope not in ("user", "project"):
        raise HTTPException(status_code=400, detail=f"unknown scope {scope!r}")
    return project_config_file(workspace) if scope == "project" else user_config_file()


@router.get("/sessions/{session_id}/mcp")
def list_servers(session_id: str, manager: ManagerDep) -> dict[str, Any]:
    return _listing(_host(manager, session_id))


@router.post("/sessions/{session_id}/mcp")
async def add(session_id: str, req: NewServer, manager: ManagerDep) -> dict[str, Any]:
    host = _host(manager, session_id)
    workspace = host.workspace or workspace_root()
    path = _file(workspace, req.scope)

    def add_it() -> None:
        add_server(req.name, req.config, path=path)
        if req.scope == "project":
            trust_server(workspace, ServerEntry(req.name, req.config, origin=ORIGIN_PROJECT))
        if req.name in disabled_servers():
            set_server_enabled(req.name, True)

    return await _restart(host, add_it)


@router.patch("/sessions/{session_id}/mcp/{name}")
async def change(
    session_id: str, name: str, req: ServerChange, manager: ManagerDep
) -> dict[str, Any]:
    host = _host(manager, session_id)
    workspace = host.workspace or workspace_root()
    try:
        entry = next((e for e in _entries(host) if e.name == name), None)
    except McpConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if entry is None:
        raise HTTPException(status_code=404, detail=f"no server named {name!r}")
    toggle = req.enabled is not None and req.enabled != entry.enabled
    trust = req.trusted is not None and entry.origin == ORIGIN_PROJECT
    if trust and req.trusted and req.digest != entry.digest:
        raise HTTPException(status_code=409, detail="its entry changed: look at it again")

    def change_it() -> None:
        if toggle:
            set_server_enabled(name, bool(req.enabled))
        if trust:
            trust_server(workspace, entry, bool(req.trusted))

    if toggle or trust:
        await _restart(host, change_it)
    if req.allowed is not None:
        # A folder's server is allowed for this session only: the lasting choice
        # is by name, and the same name in another folder is another program.
        if entry.origin != ORIGIN_PROJECT:
            set_server_allowed(name, req.allowed)
        if req.allowed:
            host.approval.allow(f"mcp:{name}")
        else:
            host.approval.disallow(f"mcp:{name}")
    return _listing(host)


@router.delete("/sessions/{session_id}/mcp/{name}")
async def delete(
    session_id: str, name: str, manager: ManagerDep, scope: str = "user"
) -> dict[str, Any]:
    host = _host(manager, session_id)
    path = _file(host.workspace or workspace_root(), scope)
    if name not in read_servers(path):
        raise HTTPException(status_code=404, detail=f"no server named {name!r} there")
    return await _restart(host, lambda: remove_server(name, path=path))


@router.post("/sessions/{session_id}/mcp/restart")
async def restart(session_id: str, manager: ManagerDep) -> dict[str, Any]:
    """Start every server again: after a change made outside, or one that went away."""
    return await _restart(_host(manager, session_id))
