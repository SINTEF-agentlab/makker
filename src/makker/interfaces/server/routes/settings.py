"""The Settings dialog: what the user's and the project's config files hold.

Each setting is sent as ``{value, default, set_by}``: what is saved (``None`` when
nothing is), what counts without it, and the flag or variable that fixes it for
this launch, whose value is then the one sent. A saved change is read where it is
used, so it counts from the next session with no restart.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from makker.context_budget import COMPACT_PERCENT_RANGE, DEFAULT_COMPACT_PERCENT
from makker.display import has_display
from makker.interfaces.server.deps import (
    DefaultsDep,
    ManagerDep,
    ServerDefaults,
    own_folder,
    request_folder,
)
from makker.interfaces.server.manager import DEFAULT_MAX_LIVE, MAX_LIVE_ENV_VAR, max_live_from_env
from makker.julia import machine
from makker.user_config import UserConfig, load_user_config, set_program, update_user_config
from makker.workspace import (
    WorkspaceConfig,
    load_workspace_config,
    update_workspace_config,
    workspace_config_path,
)

router = APIRouter()

Count = Annotated[int, Field(ge=1)]
Percent = Annotated[int, Field(ge=COMPACT_PERCENT_RANGE[0], le=COMPACT_PERCENT_RANGE[1])]


class UserSettings(BaseModel):
    """The settings to change; ``null`` goes back to the default."""

    model: str | None = None
    approval_mode: Literal["ask", "workspace", "auto"] | None = None
    compact_at: Percent | None = None
    julia_threads: Count | Literal["auto"] | None = None
    job_cores: Count | None = None
    max_live_sessions: Count | None = None
    update_check: bool | None = None
    next_steps: bool | None = None
    computer_use: bool | None = None


class ProjectSettings(BaseModel):
    model: str | None = None
    python: bool | None = None
    sysimage: bool | None = None


class ProgramPath(BaseModel):
    name: str
    path: str | None


def _setting(value: Any, default: Any, fixed: Any = None, by: str = "") -> dict[str, Any]:
    if fixed is not None:
        return {"value": fixed, "default": default, "set_by": by}
    return {"value": value, "default": default, "set_by": None}


def _user(config: UserConfig, defaults: ServerDefaults) -> dict[str, Any]:
    from makker.julia.threads import default_threads, fixed_threads
    from makker.models import resolve_model
    from makker.update_check import DISABLE_ENV_VAR, disabled_by_env

    threads, threads_by = fixed_threads(defaults.threads) or (None, "")
    return {
        "model": _setting(config.model, resolve_model(), defaults.model, "--model"),
        "approval_mode": _setting(
            config.approval_mode, "ask", defaults.approval_mode, "--approval-mode"
        ),
        "compact_at": _setting(config.compact_at, DEFAULT_COMPACT_PERCENT),
        "julia_threads": _setting(config.julia_threads, default_threads(), threads, threads_by),
        "job_cores": _setting(config.job_cores, machine.cpus()),
        "max_live_sessions": _setting(
            config.max_live_sessions, DEFAULT_MAX_LIVE, max_live_from_env(), MAX_LIVE_ENV_VAR
        ),
        "update_check": _setting(
            config.update_check, True, False if disabled_by_env() else None, DISABLE_ENV_VAR
        ),
        "next_steps": _setting(config.next_steps, True),
        # A server without a desktop has no programs to use.
        "computer_use": _setting(config.computer_use, False) if has_display() else None,
    }


def _programs(workspace: Path, user: UserConfig, project: WorkspaceConfig) -> list[dict[str, Any]]:
    """The programs the plugins here can use, and where each is on this machine."""
    from makker.plugins import finding, listing
    from makker.plugins.requirements import find_executable

    # The project can name a folder by its path too, which is on no other list.
    named = finding.load(listing.project_list(workspace, project), workspace).folders
    items = finding.available(workspace) | {item.name: item for item in named}
    found: dict[str, dict[str, Any]] = {}
    for item in items.values():
        for program in item.executables:
            entry = found.setdefault(
                program.name,
                {
                    "name": program.name,
                    "used_by": [],
                    "path": find_executable(program, project.executables),
                    "saved": user.executables.get(program.name),
                    "project": project.executables.get(program.name),
                },
            )
            entry["used_by"].append(item.label)
    return [found[name] for name in sorted(found)]


def _project(
    workspace: Path, user: UserConfig, config: WorkspaceConfig, defaults: ServerDefaults
) -> dict[str, Any]:
    from makker.models import resolve_model
    from makker.plugins import finding, listing
    from makker.sysimage import resolve_enabled, sysimage_path

    plugins = finding.load(listing.project_list(workspace, config), workspace).folders
    image = None
    if config.sysimage is not None or sysimage_path(workspace).is_file():
        flag = "--no-sysimage" if defaults.sysimage is False else "--sysimage"
        image = _setting(config.sysimage, resolve_enabled(), defaults.sysimage, flag)
    return {
        "folder": str(workspace),
        "file": str(workspace_config_path(workspace)),
        "model": _setting(
            config.model, resolve_model(user_model=user.model), defaults.model, "--model"
        ),
        "python": _setting(config.python, True),
        # Plugins that need the Python REPL: a session with one has it either way.
        "python_for": [item.label for item in plugins if item.python_packages],
        "sysimage": image,
        # What a new session here starts on, all told.
        "start_model": defaults.new_session_model(workspace),
    }


def _listing(workspace: str | None, defaults: ServerDefaults) -> dict[str, Any]:
    from makker.paths import user_config_path, workspace_root

    user = load_user_config()
    folder = request_folder(workspace) or own_folder()
    project = WorkspaceConfig() if folder is None else load_workspace_config(folder)
    return {
        "file": str(user_config_path()),
        "cores": machine.cpus(),
        "user": _user(user, defaults),
        "programs": _programs(folder or workspace_root(), user, project),
        "project": None if folder is None else _project(folder, user, project, defaults),
    }


def _known_model(model: str | None) -> None:
    from makker.models import missing_provider_error

    if model is not None and (problem := missing_provider_error(model)) is not None:
        raise HTTPException(status_code=400, detail=problem)


@router.get("/settings")
def get_settings(defaults: DefaultsDep, workspace: str | None = None) -> dict[str, Any]:
    return _listing(workspace, defaults)


@router.post("/settings")
async def change_settings(
    req: UserSettings, defaults: DefaultsDep, manager: ManagerDep, workspace: str | None = None
) -> dict[str, Any]:
    """Save the settings the request names, for every project."""
    _known_model(req.model)
    update_user_config(**req.model_dump(exclude_unset=True))
    if "computer_use" in req.model_fields_set:
        for host in manager.hosts():
            host.recheck_plugins()  # the open chats have it, or not, from now on
    return _listing(workspace, defaults)


@router.post("/settings/project")
def change_project_settings(
    req: ProjectSettings, defaults: DefaultsDep, workspace: str | None = None
) -> dict[str, Any]:
    """Save the settings the request names in the project's own config."""
    folder = request_folder(workspace) or own_folder()
    if folder is None:
        raise HTTPException(status_code=400, detail="Open a folder first.")
    _known_model(req.model)
    update_workspace_config(folder, **req.model_dump(exclude_unset=True))
    return _listing(workspace, defaults)


@router.post("/settings/programs")
async def change_program(
    req: ProgramPath, defaults: DefaultsDep, manager: ManagerDep, workspace: str | None = None
) -> dict[str, Any]:
    """Save where a program is on this machine, or forget it (``path: null``). The
    sessions with a plugin that uses it look again."""
    try:
        set_program(req.name, req.path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    for host in manager.hosts():
        folders = [item for item, _ in host.plugin_folders]
        if any(program.name == req.name for item in folders for program in item.executables):
            host.recheck_plugins()
    return _listing(workspace, defaults)
