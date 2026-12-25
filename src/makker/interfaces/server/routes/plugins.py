"""The Plugins dialog: what a session works with, and changes to it.

A change answers with the new list. It rebuilds the session's agent, at once or,
while a turn runs, when the turn ends; it is refused while an approval waits or
another change is under way (``SessionHost.change_plugins``).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from makker.interfaces.server.deps import ManagerDep, require_host
from makker.paths import workspace_root
from makker.plugins import folder as plugin_folder
from makker.plugins import listing
from makker.plugins.folder import AgentCanAdd, PluginError
from makker.session_host import HostBusy
from makker.settings_files import SettingsFileError
from makker.workspace import load_workspace_config

router = APIRouter()


class PluginChange(BaseModel):
    name: str
    on: bool


def _need(need: Any) -> dict[str, Any]:
    return {
        "what": need.what.strip("`"),
        "ready": need.ready,
        "optional": need.optional,
        "detail": need.detail,
        "kind": need.kind,
    }


def _listing(host: Any) -> dict[str, Any]:
    workspace = host.workspace or workspace_root()
    entries = host.plugin_entries
    # What each needs, checked as the list is read: the agent may have installed
    # a package since the session started. As the session found it, when the
    # project's config cannot be read now.
    try:
        programs = load_workspace_config(workspace).executables
    except SettingsFileError:
        folders = {item.name: (item, needs) for item, needs in host.plugin_folders}
    else:
        julia = host.session.julia is not None
        folders = {
            item.name: (item, plugin_folder.requirements(item, workspace, programs, julia=julia))
            for item, _ in host.plugin_folders
        }
    running = host.julia_plugins
    loaded = plugin_folder.load(entries, workspace).folders
    # What another plugin of the list brings is on with it.
    brought = {name: item.label for item in loaded for name in item.brings}
    # The session's own first, as they are loaded: a plugin, then what it brings.
    order = {item.name: at for at, item in enumerate(loaded)}
    offers = listing.offers(workspace, entries)
    plugins = []
    for offer in sorted(offers, key=lambda offer: order.get(offer.folder, len(order))):
        on = offer.name in entries or offer.folder in brought
        item, needs = folders.get(offer.folder, (None, []))
        note = f"With {brought[offer.folder]}" if offer.name not in entries and on else ""
        if on and item is None and host.plugins_waiting:
            # On the list, and the agent gets it when its turn ends.
            note = "When this turn ends"
        elif offer.julia and on and offer.folder not in running:
            # Its Julia packages are not where this session's Julia finds them.
            julia = host.session.julia is not None
            note = "In its own Julia environment" if julia else "From the next session"
        plugins.append(
            {
                "name": offer.name,
                "label": offer.label,
                "description": offer.description,
                "origin": offer.origin,
                "on": on,
                "note": note,
                "needs": [_need(need) for need in needs] if on else [],
                "servers": sorted(item.servers) if on and item is not None else [],
            }
        )
    return {
        "plugins": plugins,
        "problems": list(host.plugin_problems),
        "repls": _repls(host),
        # The change under way, which a page that comes back to the chat shows
        # again: the plugin by the name it was asked with, and whether it goes on.
        "changing": host.changing_plugin,
    }


def _repls(host: Any) -> list[dict[str, Any]]:
    """The session's REPLs, each with the environment it is on: ``None`` for
    the project's, else the name or folder of the one the agent chose."""
    from makker.julia.repl import JuliaRepl
    from makker.python.session import PythonRepl

    found = []
    for name, repl in (("Julia", host.session.julia), ("Python", host.session.python)):
        if isinstance(repl, JuliaRepl | PythonRepl):
            chosen = None if repl.chosen is None else str(repl.chosen)
            # Not running once its process has gone: `exit()` in the REPL ends it.
            running = repl.kernel is not None and repl.kernel.running
            found.append({"name": name, "environment": chosen, "running": running})
    return found


@router.get("/sessions/{session_id}/plugins")
def list_plugins(session_id: str, manager: ManagerDep) -> dict[str, Any]:
    return _listing(require_host(manager, session_id))


@router.post("/sessions/{session_id}/plugins")
async def change_plugin(session_id: str, req: PluginChange, manager: ManagerDep) -> dict[str, Any]:
    """Turn a plugin on or off for this session; 409 when the session cannot take
    the change now, 400 for a name that is nothing."""
    host = require_host(manager, session_id)
    try:
        await host.change_plugins(**{"add" if req.on else "remove": req.name})
    except HostBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AgentCanAdd as exc:
        # The agent can do it: the page offers to ask it.
        raise HTTPException(status_code=400, detail={"message": str(exc), "agent": True}) from exc
    except PluginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _listing(host)
