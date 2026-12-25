"""What the routes share, read from ``app.state``, where ``create_app`` puts it.

A route asks for the pieces it needs by type: the session manager, the updater,
the launch's defaults, and the public base path.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, HTTPException
from starlette.requests import HTTPConnection

from makker.interfaces.server.manager import SessionManager
from makker.interfaces.server.updates import Updater

if TYPE_CHECKING:
    from makker.session_host import SessionHost


@dataclass(frozen=True)
class ServerDefaults:
    """What the launch fixed for every request: the model and approval mode a
    request may override, and the flags the settings show as fixed."""

    model: str | None = None
    approval_mode: str | None = None
    threads: str | None = None
    sysimage: bool | None = None

    def new_session_approval(self) -> str | None:
        """The approval mode of a session that names none: the launch's
        ``--approval-mode``, else the user's."""
        from makker.user_config import load_user_config

        return self.approval_mode or load_user_config().approval_mode

    def new_session_model(self, workspace: Path | None = None) -> str:
        """The model a new session in ``workspace`` (default: the server's folder)
        starts on: the launch's ``--model``, else the folder's, the user's,
        ``MAKKER_MODEL`` or the catalog default. Read when asked, so a model chosen
        since the launch counts."""
        from makker.models import resolve_model
        from makker.paths import workspace_root
        from makker.user_config import load_user_config
        from makker.workspace import load_workspace_config

        folder = load_workspace_config(workspace or workspace_root())
        return resolve_model(
            self.model, workspace_model=folder.model, user_model=load_user_config().model
        )


def own_folder() -> Path | None:
    """The folder the server was started in, or ``None`` when that is no project
    (the home folder): the server then has the listed projects and none of its own."""
    from makker.interfaces.cli._helpers import not_a_project
    from makker.paths import workspace_root

    folder = workspace_root()
    return None if not_a_project(folder) is not None else folder


def request_folder(requested: str | None) -> Path | None:
    """The project a request names, or ``None`` for the server's own folder
    (also when that is the one named). An error for what cannot be a project."""
    from makker.interfaces.cli._helpers import not_a_project
    from makker.paths import workspace_root

    if not requested:
        return None
    folder = Path(requested).expanduser()
    if not folder.is_absolute():
        raise HTTPException(status_code=400, detail="Give the folder's full path.")
    if not folder.is_dir():
        raise HTTPException(status_code=404, detail=f"There is no folder {folder}.")
    folder = folder.resolve()
    if (refusal := not_a_project(folder)) is not None:
        raise HTTPException(status_code=400, detail=refusal)
    return None if folder == workspace_root() else folder


def require_host(manager: SessionManager, session_id: str) -> SessionHost:
    """The running session ``session_id``; a 404 when there is none."""
    host = manager.get(session_id)
    if host is None:
        raise HTTPException(status_code=404, detail="no such session")
    return host


# Async so that reading them never waits for a threadpool slot.
async def _manager(conn: HTTPConnection) -> SessionManager:
    return conn.app.state.manager


async def _updater(conn: HTTPConnection) -> Updater:
    return conn.app.state.updater


async def _defaults(conn: HTTPConnection) -> ServerDefaults:
    return conn.app.state.defaults


async def _base_path(conn: HTTPConnection) -> str:
    return getattr(conn.app.state, "base_path", "") or ""


ManagerDep = Annotated[SessionManager, Depends(_manager)]
UpdaterDep = Annotated[Updater, Depends(_updater)]
DefaultsDep = Annotated[ServerDefaults, Depends(_defaults)]
BasePathDep = Annotated[str, Depends(_base_path)]
