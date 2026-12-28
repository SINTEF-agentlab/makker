"""The study a session is (``makker.study``), for the side panel: what was tried and
what the answer rests on. Read as it was last written, or brought up to date.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from makker.interfaces.server.deps import BasePathDep, ManagerDep, require_host
from makker.interfaces.server.replay import _artifact_url

router = APIRouter()


async def _told(host: Any, base_path: str) -> dict[str, Any]:
    from makker import study
    from makker.models import runs_here

    task, writing = host.study_task, host.writing_study
    ended = task is not None and not writing and not task.cancelled()
    failed = task.exception() if ended else None
    record, behind = await asyncio.to_thread(study.shown, host.session.state_dir, host.study_draft)
    for picture in record["pictures"].values() if record else ():
        picture["url"] = _artifact_url(
            host.session.session_id, picture.pop("path"), base_path=base_path
        )
    return {
        "study": record,
        "behind": behind,
        "writing": writing,
        "problem": (str(failed) or type(failed).__name__) if failed else None,
        "local": runs_here(host.model or ""),
    }


@router.get("/sessions/{session_id}/study")
async def show_study(session_id: str, manager: ManagerDep, base_path: BasePathDep) -> dict:
    """The study as it was last written, and whether the session went on since. While one is
    ``writing`` from the start, as far as it has come, and with ``problem`` where the last
    writing failed. ``local`` where the model runs on this computer: it takes minutes then,
    and the chat waits for it."""
    return await _told(require_host(manager, session_id), base_path)


@router.post("/sessions/{session_id}/study")
async def write_study(
    session_id: str, manager: ManagerDep, base_path: BasePathDep, anew: bool = False
) -> dict:
    """Have the study brought up to date with the session, or written anew. It asks the
    session's model once, which takes seconds to a minute; the answer does not wait for it."""
    host = require_host(manager, session_id)
    host.write_study(anew=anew)
    return await _told(host, base_path)


@router.get("/sessions/{session_id}/study/page")
def download_study(session_id: str, manager: ManagerDep) -> HTMLResponse:
    """The study as it was last written, as one HTML file to keep or send on
    (``makker.study_page``)."""
    from makker import study
    from makker.study_page import study_page

    session = require_host(manager, session_id).session
    written = study.load(session.state_dir)
    if written is None:
        raise HTTPException(status_code=404, detail="the study has not been written yet")
    return HTMLResponse(study_page(written, session), headers={"Content-Disposition": "attachment"})
