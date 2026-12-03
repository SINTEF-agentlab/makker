"""The tools an agent controls jobs with: start, list, wait, stop."""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.tools import BaseTool

from makker.agent.tool_output import error_reply_tool
from makker.jobs.manager import EvalJob, Job, Jobs, StillRunning, tail

# How long `wait_job` holds its caller when it is not told.
DEFAULT_WAIT = 120.0


def _duration(seconds: int) -> str:
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {secs} s" if minutes else f"{secs} s"


def _log_path(job: Job, workspace: Path) -> str:
    try:
        return os.path.relpath(job.log, workspace)
    except ValueError:  # another drive
        return str(job.log)


def describe(job: Job, workspace: Path) -> str:
    """One line on a job: what it is, how it stands, where its output is."""
    state = job.state.replace("_", " ")
    if job.state in {"failed", "done"} and job.code is not None:
        state += f" (exit code {job.code})"
    parts = [job.id, state]
    if job.started is not None:
        parts.append(_duration(job.seconds()))
    what = job.title or job.command or ""
    if job.command and job.title:
        what = f"{job.title}: {job.command}"
    parts.append(what)
    if job.kind == "process":
        parts.append(f"log: {_log_path(job, workspace)}")
    return "  ".join(part for part in parts if part)


def still_running(job: EvalJob) -> str:
    """The reply of a REPL call that became a job."""
    text = f"Still running after {_duration(job.seconds())} ({job.id}: {job.title})."
    if output := job.output():
        text += f"\n\nOutput so far:\n{output}"
    return (
        f"{text}\n\nThe code keeps running in the session and other calls to this REPL "
        f"wait their turn. `wait_job` waits for its result; `stop_job` interrupts it."
    )


def make_job_tools(session) -> list[BaseTool]:
    from makker.agent.tools import live_output_writer

    jobs: Jobs = session.jobs
    workspace = jobs.workspace

    def report(job: Job) -> str:
        """A process job in full: its line, and the end of its output."""
        text = describe(job, workspace)
        if output := tail(job):
            text += f"\n{output}"
        jobs.seen(job)
        return text

    @error_reply_tool
    async def start_job(
        command: str,
        description: str = "",
        cores: int = 1,
        keep: bool = False,
        time_limit: float | None = None,
    ) -> str:
        """Start a shell command as a background job and return at once.

        For a command that runs for minutes or longer (a simulator's executable,
        a build). It keeps running while you do other work, and its output goes to
        a log file you can read at any time. Several jobs run together as far as
        their `cores` fit on this machine; the rest wait their turn.

        Args:
            command: The shell command, run in the working directory.
            description: What the job does, in a few words.
            cores: How many CPU cores the command uses (the `-np` of an `mpirun`,
                a solver's thread count).
            keep: Leave the job running when this session ends. By default a job
                ends with its session.
            time_limit: Stop the job after this many seconds.

        Returns:
            The job's id, its state, and the file its output is written to.
        """
        job = jobs.start(command, title=description, cores=cores, keep=keep, limit=time_limit)
        return f"Started {describe(job, workspace)}"

    @error_reply_tool
    async def list_jobs() -> str:
        """List this project's jobs with state, running time and output file.

        Shows every job that is running or queued, whichever session started it,
        and the ones this session started.
        """
        listed = jobs.list()
        if not listed:
            return "No jobs."
        return "\n".join(describe(job, workspace) for job in listed)

    @error_reply_tool
    async def wait_job(job_id: str = "", seconds: float = DEFAULT_WAIT) -> str:
        """Wait for a job to end and return how it ended.

        For a command: its state, exit code and the end of its output. For a REPL
        call that was still running: its result. Returns after `seconds` if the
        job has not ended by then, with how far it is.

        Args:
            job_id: The job to wait for. Empty waits for every running job.
            seconds: The longest to wait.
        """
        evals = [job.id for job in jobs.eval_jobs()]
        if job_id in evals:
            evals, commands = [job_id], []
        elif job_id:
            if jobs.get(job_id) is None:
                return f"ERROR: there is no job `{job_id}`. `list_jobs` shows the jobs."
            evals, commands = [], [job_id]
        else:
            commands = [job.id for job in jobs.list() if job.kind == "process" and job.running]
        replies: list[str] = []
        for eval_id in evals:
            try:
                replies.append(
                    await jobs.attend(eval_id, on_output=live_output_writer(), timeout=seconds)
                )
            except StillRunning as still:
                replies.append(still_running(still.job))
        if commands:
            replies.extend(report(job) for job in await jobs.wait(commands, seconds))
        return "\n\n".join(replies) if replies else "No job is running."

    @error_reply_tool
    async def stop_job(job_id: str) -> str:
        """Stop a job: interrupt a REPL call, or end a command and all it started.

        Args:
            job_id: The job to stop.
        """
        if any(job.id == job_id for job in jobs.eval_jobs()):
            job = next(job for job in jobs.eval_jobs() if job.id == job_id)
            seconds = job.seconds()
            stopped, output = await jobs.stop_eval(job_id)
            if not stopped:
                return (
                    f"ERROR: {job_id} has not stopped. Its session is being restarted to "
                    "stop it, which clears the session's state."
                )
            repl = session.python.kernel if job.title == "run_python" else session.julia
            kept = getattr(repl, "cancel_preserved_state", True)
            text = f"Interrupted {job_id} ({job.title}) after {_duration(seconds)}. " + (
                "Variables and loaded packages are intact."
                if kept
                else "The session had to be restarted to stop it, so its state is gone."
            )
            return text + (f"\n\nOutput before the interrupt:\n{output}" if output else "")
        job = jobs.get(job_id)
        if job is None:
            return f"ERROR: there is no job `{job_id}`. `list_jobs` shows the jobs."
        if not job.running:
            return f"{job_id} had already ended.\n{report(job)}"
        jobs.stop(job_id)
        (ended,) = await jobs.wait([job_id], 30.0)
        if ended.running:
            return f"Asked {job_id} to stop; it has not ended yet.\n{describe(ended, workspace)}"
        return f"Stopped.\n{report(ended)}"

    return [start_job, list_jobs, wait_job, stop_job]
