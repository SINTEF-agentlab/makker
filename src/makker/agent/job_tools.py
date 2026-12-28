"""The tools an agent controls jobs with: start, list, wait, stop."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.tools import BaseTool

from makker.agent.tool_output import error_reply_tool
from makker.jobs.manager import (
    EvalJob,
    Job,
    Jobs,
    Reply,
    StillRunning,
    describe,
    duration,
    getting_ready,
    interrupted,
    lost_note,
    quiet_note,
    tail,
)
from makker.jobs.runner import line_break_refusal
from makker.trace.subagents import current_task

# How long `wait_job` holds its caller when it is not told.
DEFAULT_WAIT = 120.0
# How long `start_job` waits for a command that is over at once: one with a mistake in it,
# or a small run.
A_MOMENT = 2.0

MOVED = (
    "The user moved it to the background. Go on with what does not need its result, or tell "
    "them what you need it for."
)


def still_running(still: StillRunning) -> str:
    """The reply of a REPL call that became a job."""
    job = still.job
    text = f"Still running after {duration(job.seconds())} ({job.id}: {job.title})."
    text += job.so_far()
    if still.released:
        text += f"\n\n{MOVED}"
    note = quiet_note(job.repl, "stop_job") or (
        "The code keeps running in the session and other calls to this REPL wait their "
        "turn. `wait_job` waits for its result; `stop_job` interrupts it." + getting_ready(job.repl)
    )
    return f"{text}\n\n{note}"


async def bounded(
    session, tool: str, call: Callable[[Callable[[str], None] | None], Awaitable[Reply]]
) -> Reply:
    """The reply of a call into a REPL, ``call``, which is given where its live
    output goes. Where the session keeps jobs with a bounded wait, a call still
    running after it becomes a job, and the reply says so."""
    from makker.agent.tools import live_output_writer

    # Taken here, in the tool's context, so it stays valid when the kernel's
    # pump task (a different task) calls it.
    writer = live_output_writer()
    jobs = getattr(session, "jobs", None)
    if jobs is None or jobs.eval_wait is None:
        return await call(writer)
    repl = session.python if tool == "run_python" else session.julia
    try:
        return await jobs.run_eval(tool, call, on_output=writer, repl=repl)
    except StillRunning as still:
        _note_subagents(jobs, still.job.id)
        return still_running(still)


def _note_subagents(jobs: Jobs, job_id: str) -> None:
    if current_task() is not None:
        jobs.from_subagents.append(job_id)


def jobs_on(session, repl: Any, *, within_wait: bool = False) -> list[EvalJob]:
    """The calls into ``repl`` that became jobs and are still running.

    Not a call still within its wait, such as one made beside this one in the
    same turn: a call behind it waits its turn, as two `run_julia` calls do.
    ``within_wait`` counts those too, for what must not wait behind any.
    """
    jobs = getattr(session, "jobs", None)
    return [
        job
        for job in (jobs.eval_jobs() if jobs is not None else [])
        if job.repl is repl and (within_wait or job.outlasted_wait) and not job.task.done()
    ]


def stopped_with(session, repl: Any) -> str:
    """What a restart of ``repl`` says of the jobs it ends, asked before it."""
    ended = [job.id for job in jobs_on(session, repl)]
    were = "was" if len(ended) == 1 else "were"
    return f"\n\nThis stopped {' and '.join(ended)}, which {were} still running." * bool(ended)


def julia_busy(session) -> str | None:
    """The reply of a Julia tool that would wait behind a Julia call that
    became a job; ``None`` when there is none."""
    for job in jobs_on(session, session.julia):
        return (
            f"ERROR: Julia is still running {job.id} ({duration(job.seconds())} so far), "
            "and this would wait for it. `wait_job` waits for it; `stop_job` interrupts it."
        )
    return None


def _joined(replies: list[Reply]) -> Reply:
    """Replies as one: their texts, then the pictures they have."""
    texts: list[str] = []
    pictures: list[dict[str, Any]] = []
    for reply in replies:
        blocks = [{"type": "text", "text": reply}] if isinstance(reply, str) else reply
        texts += [block["text"] for block in blocks if block.get("type") == "text"]
        pictures += [block for block in blocks if block.get("type") != "text"]
    text = "\n\n".join(texts) if texts else "No job is running."
    return [{"type": "text", "text": text}, *pictures] if pictures else text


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
        """Start a shell command as a background job and return with its id and the file its
        output goes to, or with how it ended if that is within two seconds. For a command
        that runs for minutes or longer: a simulator's executable, a script, a build. `julia`
        and `python` in a job are the project's, as in its sessions. Jobs run together as far
        as their `cores` fit on the machine, and the rest wait their turn.

        Args:
            command: The command, run in the working directory. One line on Windows.
            description: A few words on what the job does.
            cores: How many CPU cores it uses (an `mpirun -np`, a solver's threads).
            keep: True only when the user wants the job to outlive this session.
            time_limit: Stop the job after this many seconds.
        """
        if refusal := line_break_refusal(command):
            return f"ERROR: {refusal}"
        made = None
        if session.python is not None:
            from makker.agent.backend import projects_python
            from makker.python.env import PythonEnvError

            try:
                made = await asyncio.to_thread(
                    projects_python, command, workspace, session.python.chosen
                )
            except (PythonEnvError, OSError) as exc:
                return f"ERROR: {exc}"
        job = jobs.start(command, title=description, cores=cores, keep=keep, limit=time_limit)
        _note_subagents(jobs, job.id)
        if job.state == "running":
            await jobs.hold([job.id], A_MOMENT)
            job = jobs.get(job.id) or job
        text = f"Started {describe(job, workspace)}" if job.running else report(job)
        return text + (f"\n\n[{made}]" if made else "")

    @error_reply_tool
    async def list_jobs() -> str:
        """List the project's jobs with state, running time and output file: those running or
        queued from any session, and those this session started.
        """
        listed = jobs.list()
        if not listed:
            return "No jobs."
        return "\n".join(describe(job, workspace) for job in listed)

    @error_reply_tool
    async def wait_job(job_id: str = "", seconds: float = DEFAULT_WAIT) -> Reply:
        """Wait for a job to end and return how it ended: a command's state, exit code and last
        output, or the result of a long session call. Returns after `seconds` with how far
        the job is when it has not ended.

        Args:
            job_id: The job. Empty waits for every running job.
            seconds: The longest to wait.
        """
        deadline = time.monotonic() + seconds
        evals = [job.id for job in jobs.eval_jobs()]
        if job_id in evals:
            evals, commands = [job_id], []
        elif job_id:
            if jobs.get(job_id) is None:
                return f"ERROR: there is no job `{job_id}`. `list_jobs` shows the jobs."
            evals, commands = [], [job_id]
        else:
            commands = [job.id for job in jobs.list() if job.kind == "process" and job.running]
        replies: list[Reply] = []
        write = live_output_writer()
        for eval_id in evals:
            try:
                left = max(0.0, deadline - time.monotonic())
                replies.append(await jobs.attend(eval_id, on_output=write, timeout=left))
            except StillRunning as still:
                replies.append(still_running(still))
                if still.released:  # from the wait for all of them
                    deadline = 0.0
            except asyncio.CancelledError:
                if write is not None:  # what the agent is told of a call the user stopped
                    write(f"\n{eval_id} was interrupted, and is no longer a job.")
                raise
        if commands:
            released = await jobs.hold(commands, deadline - time.monotonic())
            replies.extend(report(job) for job_id in commands if (job := jobs.get(job_id)))
            if released:
                replies.append(MOVED)
        return _joined(replies)

    @error_reply_tool
    async def stop_job(job_id: str) -> str:
        """Stop a job: interrupt a long session call, or end a command and all it started.

        Args:
            job_id: The job to stop.
        """
        if (job := next((j for j in jobs.eval_jobs() if j.id == job_id), None)) is not None:
            seconds = job.seconds()
            stopped, output = await jobs.stop_eval(job_id)
            if not stopped:
                return (
                    f"ERROR: {job_id} has not stopped. Its session is being restarted to "
                    "stop it, which clears the session's state."
                )
            kept = None
            if job.repl in (session.julia, session.python):
                kernel = getattr(job.repl, "kernel", job.repl)
                kept = getattr(kernel, "cancel_preserved_state", True)
            return interrupted(job_id, job.title, seconds, kept, output)
        job = jobs.get(job_id)
        if job is None:
            return f"ERROR: there is no job `{job_id}`. `list_jobs` shows the jobs."
        if not job.running:
            said = lost_note(job, workspace) or f"{job_id} had already ended."
            return f"{said}\n{report(job)}"
        jobs.stop(job_id)
        (ended,) = await jobs.wait([job_id], 30.0)
        if ended.running:
            return f"Asked {job_id} to stop; it has not ended yet.\n{describe(ended, workspace)}"
        return f"Stopped.\n{report(ended)}"

    return [start_job, list_jobs, wait_job, stop_job]
