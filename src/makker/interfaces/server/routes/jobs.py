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


def _entry(job: Job) -> dict[str, Any]:
    ran = job.started and job.state != "queued"  # one that waits has no time yet
    return {
        "id": job.id,
        "kind": job.kind,
        "title": job.title,
        "command": job.command,
        "state": job.state,
        "elapsed": duration(job.seconds()) if ran else "",
        "cores": job.cores,
    }


# ``async`` so they run on the loop the session's tools use the same ``Jobs`` from.
@router.get("/sessions/{session_id}/jobs")
async def list_jobs(session_id: str, manager: ManagerDep) -> dict[str, Any]:
    """The session's jobs, newest first."""
    jobs = require_host(manager, session_id).session.jobs
    if jobs is None:
        return {"enabled": False, "jobs": []}
    return {"enabled": True, "jobs": [_entry(job) for job in reversed(jobs.list())]}


@router.get("/sessions/{session_id}/jobs/{job_id}")
async def show_job(session_id: str, job_id: str, manager: ManagerDep) -> dict[str, Any]:
    """One job with the end of its output."""
    jobs = require_host(manager, session_id).session.jobs
    job = _job(jobs, job_id)
    live = next((e.output() for e in jobs.eval_jobs() if e.id == job_id), None)
    return {**_entry(job), "output": tail(job) if live is None else live}


@router.post("/sessions/{session_id}/jobs/{job_id}/stop")
async def stop_job(session_id: str, job_id: str, manager: ManagerDep) -> dict[str, Any]:
    """Stop a command that runs or waits its turn; 409 for a call in the session,
    which its chat stops."""
    jobs = require_host(manager, session_id).session.jobs
    job = _job(jobs, job_id)
    if job.kind != "process":
        raise HTTPException(status_code=409, detail="Stop this one from its chat.")
    return _entry(jobs.stop(job_id) or job)
