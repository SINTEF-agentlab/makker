"""The tools an agent controls jobs with: start, list, wait, stop."""

from __future__ import annotations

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
    interrupted,
    lost_note,
    tail,
)
from makker.jobs.runner import line_break_refusal

# How long `wait_job` holds its caller when it is not told.
DEFAULT_WAIT = 120.0


def still_running(job: EvalJob) -> str:
    """The reply of a REPL call that became a job."""
    text = f"Still running after {duration(job.seconds())} ({job.id}: {job.title})."
    if output := job.output():
        text += f"\n\nOutput so far:\n{output}"
    return (
        f"{text}\n\nThe code keeps running in the session and other calls to this REPL "
        f"wait their turn. `wait_job` waits for its result; `stop_job` interrupts it."
    )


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
    try:
        return await jobs.run_eval(tool, call, on_output=writer)
    except StillRunning as still:
        return still_running(still.job)


# The tools whose calls run in Julia and can become jobs.
JULIA_CALLS = ("run_julia", "plot_julia")


def julia_jobs(session, *, within_wait: bool = False) -> list[EvalJob]:
    """The Julia calls that became jobs and are still running.

    Not a call still within its wait, such as one made beside this one in the
    same turn: a call behind it waits its turn, as two `run_julia` calls do.
    ``within_wait`` counts those too, for what must not wait behind any.
    """
    jobs = getattr(session, "jobs", None)
    running = jobs.eval_jobs() if jobs is not None else []
    return [
        job
        for job in running
        if job.title in JULIA_CALLS and (within_wait or job.outlasted_wait) and not job.task.done()
    ]


def julia_busy(session) -> str | None:
    """The reply of a Julia tool that would wait behind a Julia call that
    became a job; ``None`` when there is none."""
    for job in julia_jobs(session):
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
        """Start a shell command as a background job and return at once.

        For a command that runs for minutes or longer (a simulator's executable,
        a script, a build). It keeps running while you do other work, and its
        output goes to a log file you can read at any time. Several jobs run
        together as far as their `cores` fit on this machine; the rest wait their
        turn. `julia` and `python` in a job are the project's, as in its REPLs;
        `julia --project=<folder>` or another interpreter by its path runs on
        another environment.

        Args:
            command: The shell command, run in the working directory. On
                Windows it runs through cmd.exe and must be one line.
            description: What the job does, in a few words.
            cores: How many CPU cores the command uses (the `-np` of an `mpirun`,
                a solver's thread count).
            keep: Only when the user wants the job to outlive this session. By
                default a job ends with its session.
            time_limit: Stop the job after this many seconds.

        Returns:
            The job's id, its state, and the file its output is written to.
        """
        if refusal := line_break_refusal(command):
            return f"ERROR: {refusal}"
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
    async def wait_job(job_id: str = "", seconds: float = DEFAULT_WAIT) -> Reply:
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
        replies: list[Reply] = []
        for eval_id in evals:
            try:
                replies.append(
                    await jobs.attend(eval_id, on_output=live_output_writer(), timeout=seconds)
                )
            except StillRunning as still:
                replies.append(still_running(still.job))
        if commands:
            replies.extend(report(job) for job in await jobs.wait(commands, seconds))
        return _joined(replies)

    @error_reply_tool
    async def stop_job(job_id: str) -> str:
        """Stop a job: interrupt a REPL call, or end a command and all it started.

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
            repl = session.python.kernel if job.title == "run_python" else session.julia
            kept = getattr(repl, "cancel_preserved_state", True)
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
