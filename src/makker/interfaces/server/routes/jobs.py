"""The Jobs dialog: a session's jobs, the end of one's output, and a stop.

All of it reads the session's own ``Jobs``. A session that keeps none
(``MAKKER_JOBS=0``) answers ``enabled: false``, and the page shows no Jobs item.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from makker.interfaces.server.deps import ManagerDep, require_host
from makker.jobs.manager import Job, duration, tail

router = APIRouter()


def _job(jobs: Any, job_id: str) -> Job:
    """One of the jobs the list shows, so an id never names a path of its own."""
    listed = jobs.list() if jobs is not None else []
    job = next((job for job in listed if job.id == job_id), None)
    if job is None:
        raise HTTPException(status_code=404, detail="no such job")
    return job


def _entry(session: Any, job: Job) -> dict[str, Any]:
    ran = job.started and job.state != "queued"  # one that waits has no time yet
    # The agent's REPL it is a call in: a subagent has its own.
    on = next((call.repl for call in session.jobs.eval_jobs() if call.id == job.id), None)
    repls = (("Julia", session.julia), ("Python", session.python))
    return {
        "id": job.id,
        "kind": job.kind,
        "title": job.title,
        "command": job.command,
        "state": job.state,
        "elapsed": duration(job.seconds()) if ran else "",
        "cores": job.cores,
        "repl": next((name for name, repl in repls if on is not None and repl is on), None),
    }


# ``async`` so they run on the loop the session's tools use the same ``Jobs`` from.
@router.get("/sessions/{session_id}/jobs")
async def list_jobs(session_id: str, manager: ManagerDep) -> dict[str, Any]:
    """The session's jobs, newest first."""
    session = require_host(manager, session_id).session
    if session.jobs is None:
        return {"enabled": False, "jobs": []}
    return {
        "enabled": True,
        "jobs": [_entry(session, job) for job in reversed(session.jobs.list())],
    }


@router.get("/sessions/{session_id}/jobs/{job_id}")
async def show_job(session_id: str, job_id: str, manager: ManagerDep) -> dict[str, Any]:
    """One job with the end of its output."""
    session = require_host(manager, session_id).session
    job = _job(session.jobs, job_id)
    live = next((e.output() for e in session.jobs.eval_jobs() if e.id == job_id), None)
    return {**_entry(session, job), "output": tail(job) if live is None else live}


@router.post("/sessions/{session_id}/jobs/{job_id}/stop")
async def stop_job(session_id: str, job_id: str, manager: ManagerDep) -> dict[str, Any]:
    """Stop a command that runs or waits its turn; 409 for a call in the session,
    which its chat stops."""
    session = require_host(manager, session_id).session
    job = _job(session.jobs, job_id)
    if job.kind != "process":
        raise HTTPException(status_code=409, detail="Stop this one from its chat.")
    return _entry(session, session.jobs.stop(job_id) or job)
