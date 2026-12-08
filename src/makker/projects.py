"""The folders Makker has had sessions in: the projects a window lists.

A folder's sessions are kept in the state home under a hash of its path
(``paths.workspace_state_dir``), which cannot be read back. So the path is
written beside them when a session starts there, and that file is the list:
one project for each folder that has one, newest use first.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path

from makker.paths import state_home, workspace_hash, workspace_state_dir

_PATH_FILE = "path"


@dataclass(frozen=True)
class Project:
    path: Path
    last_used: float  # when a session last started there, or it was opened


def record(workspace: Path) -> None:
    """Note that ``workspace`` is in use now. Never fails: the list is a convenience."""
    with contextlib.suppress(OSError):
        folder = workspace_state_dir(workspace)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _PATH_FILE).write_text(f"{workspace.resolve()}\n", encoding="utf-8")


def forget(workspace: Path) -> None:
    """Take ``workspace`` off the list. Its sessions stay, and come back with it."""
    with contextlib.suppress(OSError):
        (workspace_state_dir(workspace) / _PATH_FILE).unlink()


def _recorded(state_dir: Path) -> Path | None:
    """The folder ``state_dir`` keeps the sessions of, when it says so and is right."""
    try:
        path = Path((state_dir / _PATH_FILE).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    # A state home that was copied from elsewhere names folders that hash otherwise.
    if not path.is_absolute() or workspace_hash(path) != state_dir.name:
        return None
    return path


def known() -> list[Project]:
    """The listed folders that still exist, the one used last first."""
    root = state_home() / "workspaces"
    projects = []
    with contextlib.suppress(OSError):
        for state_dir in root.iterdir():
            # A folder that cannot be looked at is left out, and the rest are listed.
            with contextlib.suppress(OSError):
                path = _recorded(state_dir)
                if path is not None and path.is_dir():
                    projects.append(Project(path, (state_dir / _PATH_FILE).stat().st_mtime))
    return sorted(projects, key=lambda project: project.last_used, reverse=True)


def find_session(session_id: str, first: Path | None = None) -> tuple[Path, Path] | None:
    """Where a stored session is: its state dir and the folder it ran in.

    ``first`` is looked in before the listed folders (the folder a server was
    started in, which need not be listed yet). The caller has checked that
    ``session_id`` is a plain name.
    """
    folders = [*([first.resolve()] if first is not None else []), *(p.path for p in known())]
    for folder in folders:
        state_dir = workspace_state_dir(folder) / "sessions" / session_id
        if (state_dir / "trace.sqlite").exists():
            return state_dir, folder
    return None
