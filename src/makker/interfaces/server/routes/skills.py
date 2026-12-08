"""The Skills dialog: a session's skills, one skill's page, and changes to the user's own.

Every change answers with the new list, so the dialog redraws from one reply. The
agent sees a change from its next message (the skills middleware lists the
folders again on every user turn).
"""

from __future__ import annotations

import asyncio
import html
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from makker.agent.skills import (
    SkillInstallError,
    install_skills,
    project_skills_dir,
    remove_skill,
    set_skill_enabled,
    skill_sources,
    skill_states,
    user_skills_dir,
    write_skill,
)
from makker.interfaces.server.deps import ManagerDep, require_host
from makker.interfaces.server.routes.artifacts import _doc_page
from makker.paths import workspace_root
from makker.plugins.base import collect_skill_dirs

router = APIRouter()

_SCOPES = {"Project": "project", "User": "user", "Agents": "agents"}
_MAX_UPLOAD = 50 * 1024 * 1024


class NewSkill(BaseModel):
    name: str
    description: str
    body: str = ""
    scope: str = "user"


class SkillToggle(BaseModel):
    enabled: bool


def _context(manager: Any, session_id: str) -> tuple[list[tuple[str, str]], Path]:
    host = require_host(manager, session_id)
    # The folder the agent reads project skills from (see build_agent).
    workspace = host.workspace or workspace_root()
    session = host.session
    sources = skill_sources(
        plugins=collect_skill_dirs(host.session_plugins),
        workspace=workspace,
        user_skills=session.user_skills,
    )
    return sources, workspace


def _listing(sources: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "folders": [
            {"label": label, "path": folder, "scope": _SCOPES.get(label, "bundled")}
            for folder, label in sources
        ],
        "skills": [
            {
                "name": state.skill.name,
                "description": state.skill.description,
                "source": state.skill.source,
                "scope": _SCOPES.get(state.skill.source, "bundled"),
                "path": str(state.skill.path),
                "enabled": state.enabled,
                "error": state.skill.error,
                "problems": list(state.skill.problems),
                "replaced_by": state.replaced_by,
                "replaces": list(state.replaces),
                "model_invocable": state.skill.model_invocable,
            }
            for state in skill_states(sources)
        ],
    }


def _destination(scope: str, workspace: Path) -> Path:
    if scope == "project":
        return project_skills_dir(workspace)
    if scope == "user":
        return user_skills_dir()
    raise HTTPException(status_code=400, detail=f"unknown scope {scope!r}")


@router.get("/sessions/{session_id}/skills")
def list_skills(session_id: str, manager: ManagerDep) -> dict[str, Any]:
    sources, _ = _context(manager, session_id)
    return _listing(sources)


@router.get("/sessions/{session_id}/skills/{name}/page")
def skill_page(
    session_id: str, name: str, manager: ManagerDep, source: str | None = None
) -> HTMLResponse:
    """One skill's ``SKILL.md`` as a page for the canvas: the one in use, or ``source``'s."""
    from makker.transcript.markdown_html import render_markdown_html, strip_yaml_frontmatter

    sources, _ = _context(manager, session_id)
    states = [s for s in skill_states(sources) if s.skill.name == name]
    if source is not None:
        states = [s for s in states if s.skill.source == source]
    in_use = [s for s in states if s.skill.error is None and not s.replaced_by]
    state = (in_use or states or [None])[-1]
    if state is None:
        raise HTTPException(status_code=404, detail="no such skill")
    skill = state.skill
    text = strip_yaml_frontmatter(skill.path.read_text(encoding="utf-8", errors="replace"))
    body = render_markdown_html(text) if text.strip() else ""
    meta = f"<p class='meta'><code>{html.escape(str(skill.path.parent))}</code></p>"
    return HTMLResponse(_doc_page(skill.name, meta + body))


@router.post("/sessions/{session_id}/skills")
def create_skill(session_id: str, req: NewSkill, manager: ManagerDep) -> dict[str, Any]:
    sources, workspace = _context(manager, session_id)
    try:
        write_skill(_destination(req.scope, workspace), req.name, req.description, req.body)
    except SkillInstallError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _listing(sources)


@router.post("/sessions/{session_id}/skills/upload")
async def upload_skill(
    session_id: str,
    manager: ManagerDep,
    file: Annotated[UploadFile, File()],
    scope: Annotated[str, Form()] = "user",
) -> dict[str, Any]:
    """Install the skill(s) in an uploaded ``.zip``, or a single ``SKILL.md``."""
    sources, workspace = _context(manager, session_id)
    dest = _destination(scope, workspace)
    filename = (file.filename or "").lower()
    if filename.endswith(".zip"):
        saved_name = "skill.zip"
    elif filename.endswith(".md"):
        saved_name = "SKILL.md"
    else:
        raise HTTPException(status_code=400, detail="upload a .zip of a skill folder or a SKILL.md")
    with tempfile.TemporaryDirectory(prefix="makker-upload-") as tmp:
        saved = Path(tmp) / saved_name
        written = 0
        with saved.open("wb") as fh:
            while chunk := await file.read(1024 * 1024):
                written += len(chunk)
                if written > _MAX_UPLOAD:
                    raise HTTPException(status_code=413, detail="upload too large (max 50 MB)")
                fh.write(chunk)
        try:
            # Unpacking and copying can take a while: keep the event loop free.
            await asyncio.to_thread(install_skills, saved, dest)
        except SkillInstallError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _listing(sources)


@router.patch("/sessions/{session_id}/skills/{name}")
def toggle_skill(
    session_id: str, name: str, req: SkillToggle, manager: ManagerDep
) -> dict[str, Any]:
    sources, _ = _context(manager, session_id)
    set_skill_enabled(name, req.enabled)
    return _listing(sources)


@router.delete("/sessions/{session_id}/skills/{name}")
def delete_skill(
    session_id: str, name: str, manager: ManagerDep, scope: str = "user"
) -> dict[str, Any]:
    """Delete one of the user's own skills, from the folder ``scope`` names."""
    sources, workspace = _context(manager, session_id)
    try:
        remove_skill(name, [_destination(scope, workspace)])
    except SkillInstallError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _listing(sources)
