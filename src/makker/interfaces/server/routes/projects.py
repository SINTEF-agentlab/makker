"""The projects a window lists: the folders Makker has had sessions in, and
"Open folder", which adds one.

Whoever may use this server can have the agent read and write any folder (see
``access.py``), so naming one here opens no door.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from makker import projects
from makker.interfaces.server.archive import download
from makker.interfaces.server.deps import own_folder, request_folder
from makker.paths import workspace_root

router = APIRouter()

# The most folders one completion lists.
_MAX_FOLDERS = 40
# What an archive of a project leaves out: the Python environment, which is
# large and made again on the machine that needs it, git's own folder, and the
# files that can hold keys (with every ``.env.*``).
_NOT_ARCHIVED = (Path(".makker") / "python-env", Path(".git"), Path(".env"), Path(".mcp.json"))


class OpenProject(BaseModel):
    path: str
    # Make the folder first; refused when there is one already.
    create: bool = False


def _wire(folder: Path, launch: Path | None) -> dict[str, Any]:
    return {
        "path": str(folder),
        "name": folder.name or str(folder),
        # The folder the server was started in: new chats start there until
        # another project is opened, and it cannot be taken off the list.
        "launch": folder == launch,
    }


@router.get("/projects")
def list_projects() -> dict[str, Any]:
    """The server's own folder, then the others, the one used last first. A
    server started outside a project (in the home folder) has only the others."""
    launch = own_folder()
    others = [p.path for p in projects.known() if p.path != launch]
    listed = [*([launch] if launch else []), *others]
    return {
        "projects": [_wire(folder, launch) for folder in listed],
        # No folder of its own: a chat needs one of these, or a folder opened.
        "needs_folder": launch is None,
    }


@router.post("/projects")
def open_project(req: OpenProject) -> dict[str, Any]:
    """Put a folder on the list, made first when ``create`` asks for it. A
    session starts there when a chat does."""
    path = Path(req.path.strip()).expanduser()
    if not req.path.strip() or not path.is_absolute():
        raise HTTPException(status_code=400, detail="Give the folder's full path.")
    if req.create:
        try:
            path.mkdir(parents=True)
        except FileExistsError as e:
            raise HTTPException(status_code=409, detail=f"{path} is already there.") from e
        except OSError as e:
            raise HTTPException(
                status_code=400, detail=f"Could not make {path}: {e.strerror}."
            ) from e
    launch = own_folder()
    folder = request_folder(str(path)) or workspace_root()
    projects.record(folder)
    return _wire(folder, launch)


@router.delete("/projects")
def close_project(path: str) -> dict[str, bool]:
    """Take a folder off the list. Its sessions stay, and come back with it."""
    folder = Path(path).expanduser()
    if not folder.is_absolute():
        raise HTTPException(status_code=400, detail="Give the folder's full path.")
    if folder.resolve() == workspace_root():
        raise HTTPException(status_code=400, detail="Makker was started in this folder.")
    projects.forget(folder.resolve())
    return {"ok": True}


@router.get("/projects/archive")
def download_project(path: str) -> StreamingResponse:
    """A listed project's files as one zip."""
    folder = Path(path).expanduser()
    listed = {own_folder(), *(p.path for p in projects.known())}
    if not folder.is_absolute() or folder.resolve() not in listed:
        raise HTTPException(status_code=404, detail="There is no such project.")
    folder = folder.resolve()
    keys = {Path(p.name) for p in folder.glob(".env.*")}
    return download(folder.name or "project", folder, skip={*_NOT_ARCHIVED, *keys})


@router.get("/folders")
def complete_folder(prefix: str = "") -> dict[str, Any]:
    """The folders a path typed so far can go on to, for the Open folder field.

    ``/data/re`` gives the folders of ``/data`` whose names start with ``re``
    (in either case), and ``/data/`` all of them. Hidden ones only when the name
    typed starts with a dot. Nothing for a path that is not absolute yet.
    """
    home = Path.home()
    text = prefix.strip()
    if text == "~" or text.startswith(("~/", "~\\")):
        text = str(home) + text[1:]
    typed = Path(text) if text else None
    if typed is None or not typed.is_absolute():
        return {"folders": [], "home": str(home)}
    whole = text.endswith(("/", "\\")) or typed == Path(typed.anchor)
    parent, stem = (typed, "") if whole else (typed.parent, typed.name.lower())
    found: list[str] = []
    with contextlib.suppress(OSError):
        for entry in sorted(parent.iterdir(), key=lambda e: e.name.lower()):
            name = entry.name
            if not name.lower().startswith(stem) or (name.startswith(".") and not stem):
                continue
            with contextlib.suppress(OSError):
                if entry.is_dir():
                    found.append(str(entry))
    return {
        "folders": found[:_MAX_FOLDERS],
        "more": max(0, len(found) - _MAX_FOLDERS),
        "home": str(home),
    }
