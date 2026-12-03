"""Jobs: commands that run on their own, and REPL calls that outlive their wait."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest
from langchain_core.tools import ToolException

from makker.agent.job_tools import make_job_tools
from makker.agent.tools import make_run_python_tool, session_tools
from makker.jobs import runner
from makker.jobs.manager import Jobs, StillRunning, read_jobs, request_stop, tail
from makker.lab.fakes import FakeJulia, make_fake_adapter
from makker.python.session import PythonRepl
from makker.session import Session

PY = f'"{sys.executable}"'


def _py(code: str) -> str:
    """A shell command that runs ``code`` in a Python of its own."""
    return f'{PY} -u -c "{code}"'


async def _ended(jobs: Jobs, job_id: str, timeout: float = 20.0):
    (job,) = await jobs.wait([job_id], timeout)
    assert not job.running, f"{job_id} is still {job.state}"
    return job


@pytest.fixture
async def jobs(tmp_path: Path):
    manager = Jobs(tmp_path, session_id="s1", cores=2)
    yield manager
    await manager.aclose()


async def test_a_command_runs_as_a_job_with_its_output_on_disk(jobs: Jobs, tmp_path: Path) -> None:
    job = jobs.start(_py("print('hello from the job')"), title="say hello")
    assert job.id == "job-1" and job.running and job.session == "s1"
    job = await _ended(jobs, job.id)
    assert (job.state, job.code) == ("done", 0)
    assert job.log == tmp_path / ".makker" / "jobs" / "1" / "output.log"
    assert tail(job) == "hello from the job"
    assert [j.id for j in read_jobs(tmp_path)] == ["job-1"]


async def test_a_failing_command_keeps_its_exit_code(jobs: Jobs) -> None:
    job = await _ended(jobs, jobs.start(_py("import sys; print('bad'); sys.exit(3)")).id)
    assert (job.state, job.code) == ("failed", 3) and tail(job) == "bad"


async def test_a_job_is_stopped_with_what_it_started(jobs: Jobs, tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    child = tmp_path / "child.py"
    child.write_text(
        "import sys, time\n"
        "while True:\n"
        "    open(sys.argv[1], 'w').write('x')\n"
        "    time.sleep(0.1)\n"
    )
    # The command starts a process of its own, which has to end with it.
    job = jobs.start(
        f'{PY} -c "import subprocess, sys; subprocess.run(sys.argv[1:])" {PY} "{child}" "{beat}"'
    )
    for _ in range(100):
        if beat.exists():
            break
        await asyncio.sleep(0.1)
    assert beat.exists()
    jobs.stop(job.id)
    job = await _ended(jobs, job.id)
    assert job.state == "stopped"
    await asyncio.sleep(0.5)
    last = beat.stat().st_mtime_ns
    await asyncio.sleep(0.5)
    assert beat.stat().st_mtime_ns == last, "the command's child ran on after the stop"


async def test_a_time_limit_stops_a_job(jobs: Jobs) -> None:
    job = jobs.start(_py("import time; time.sleep(60)"), limit=0.5)
    job = await _ended(jobs, job.id)
    assert job.state == "timed_out" and "time limit" in tail(job)


async def test_jobs_queue_for_cores_and_start_as_they_come_free(jobs: Jobs) -> None:
    # Two cores: the first two run together, the third waits for one of them.
    sleeper = _py("import time; time.sleep(1.0)")
    first, second, third = (jobs.start(sleeper) for _ in range(3))
    assert jobs.get(first.id).state == jobs.get(second.id).state == "running"
    assert jobs.get(third.id).state == "queued"
    started = time.monotonic()
    done = await jobs.wait([first.id, second.id, third.id], 30.0)
    assert [job.state for job in done] == ["done", "done", "done"]
    assert time.monotonic() - started > 1.5  # the third ran after, not beside


async def test_a_job_wider_than_the_machine_runs_alone(jobs: Jobs) -> None:
    wide = jobs.start(_py("print('wide')"), cores=64)
    assert (await _ended(jobs, wide.id)).state == "done"


async def test_a_queued_job_can_be_stopped_before_it_starts(jobs: Jobs) -> None:
    sleeper = _py("import time; time.sleep(5)")
    running = [jobs.start(sleeper) for _ in range(2)]
    queued = jobs.start(sleeper)
    assert jobs.stop(queued.id).state == "stopped"
    for job in running:
        jobs.stop(job.id)


async def test_jobs_end_with_their_session_unless_kept(tmp_path: Path) -> None:
    session = Jobs(tmp_path, session_id="first")
    sleeper = _py("import time; time.sleep(60)")
    tied = session.start(sleeper)
    kept = session.start(sleeper, keep=True)
    await asyncio.sleep(0.5)
    await session.aclose()

    later = Jobs(tmp_path, session_id="second")
    try:
        assert later.get(tied.id).state == "stopped"
        assert "session that started this job ended" in tail(later.get(tied.id))
        # The kept one runs on, and the next session sees it and can stop it.
        assert later.get(kept.id).state == "running"
        assert [job.id for job in later.list()] == [kept.id]
        later.stop(kept.id)
        assert (await _ended(later, kept.id)).state == "stopped"
    finally:
        request_stop(tmp_path, kept.id)
        await later.aclose()


def test_a_job_whose_runner_died_is_lost_not_running(tmp_path: Path) -> None:
    job_dir = tmp_path / ".makker" / "jobs" / "1"
    job_dir.mkdir(parents=True)
    old = time.time() - 10 * runner.HEARTBEAT_STALE
    runner.write_json(job_dir / "meta.json", {"command": "x", "created": old, "session": "s"})
    (job,) = read_jobs(tmp_path)
    assert job.state == "lost"


# ---- eval jobs ---------------------------------------------------------------


async def test_an_eval_past_its_wait_becomes_a_job_and_is_collected() -> None:
    jobs = Jobs(Path.cwd(), session_id="s", eval_wait=0.2)
    heard: list[str] = []

    async def evaluate(sink) -> str:
        sink("working\n")
        await asyncio.sleep(0.6)
        return "the result"

    with pytest.raises(StillRunning) as still:
        await jobs.run_eval("run_julia", evaluate, on_output=heard.append)
    job = still.value.job
    assert job.id == "eval-1" and job.output() == "working" and heard == ["working\n"]
    assert [j.id for j in jobs.list() if j.kind == "eval"] == ["eval-1"]
    assert await jobs.attend("eval-1", timeout=5) == "the result"
    assert jobs.eval_jobs() == []


async def test_a_quick_eval_just_returns_and_an_error_is_raised() -> None:
    jobs = Jobs(Path.cwd(), session_id="s", eval_wait=5)

    async def ok(sink) -> str:
        return "42"

    async def bad(sink) -> str:
        raise ToolException("ERROR: boom")

    assert await jobs.run_eval("run_julia", ok) == "42"
    with pytest.raises(ToolException):
        await jobs.run_eval("run_julia", bad)
    assert jobs.eval_jobs() == []


async def test_cancelling_the_caller_stops_the_eval() -> None:
    jobs = Jobs(Path.cwd(), session_id="s", eval_wait=30)
    cancelled = asyncio.Event()

    async def evaluate(sink) -> str:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "never"

    call = asyncio.create_task(jobs.run_eval("run_julia", evaluate))
    await asyncio.sleep(0.1)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert cancelled.is_set() and jobs.eval_jobs() == []


async def test_a_closing_session_lets_an_interrupted_eval_clean_up() -> None:
    jobs = Jobs(Path.cwd(), session_id="s", eval_wait=0.1)
    cleaned = asyncio.Event()

    async def evaluate(sink) -> str:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)  # the interrupt landing, the code's `finally`
            cleaned.set()
            raise
        return "never"

    with pytest.raises(StillRunning):
        await jobs.run_eval("run_julia", evaluate)
    await jobs.aclose()
    assert cleaned.is_set()


# ---- the tools ---------------------------------------------------------------


def _session(tmp_path: Path, *, eval_wait: float | None = None) -> Session:
    session = Session.create(
        julia=FakeJulia(),
        state_root=tmp_path / "state",
        simulator=make_fake_adapter(tmp_path),
        session_id="jobs-test",
    )
    session.jobs = Jobs(tmp_path, session_id="jobs-test", eval_wait=eval_wait)
    return session


async def _call(tool, **args) -> str:
    msg = await tool.ainvoke({"type": "tool_call", "name": tool.name, "id": "c1", "args": args})
    return str(getattr(msg, "content", msg))


async def test_the_job_tools_start_list_wait_and_stop(tmp_path: Path) -> None:
    session = _session(tmp_path)
    tools = {tool.name: tool for tool in make_job_tools(session)}
    try:
        assert await _call(tools["list_jobs"]) == "No jobs."
        started = await _call(
            tools["start_job"],
            command=_py("print('step 1'); print('step 2')"),
            description="two steps",
        )
        assert started.startswith("Started job-1") and "two steps" in started
        assert ".makker/jobs/1/output.log" in started.replace("\\", "/")
        waited = await _call(tools["wait_job"], job_id="job-1", seconds=20)
        assert "job-1  done (exit code 0)" in waited and waited.endswith("step 1\nstep 2")

        await _call(tools["start_job"], command=_py("import time; time.sleep(60)"))
        assert "job-2  running" in await _call(tools["list_jobs"])
        still = await _call(tools["wait_job"], seconds=0.3)
        assert "job-2  running" in still and "job-1" not in still  # only what was running
        stopped = await _call(tools["stop_job"], job_id="job-2")
        assert stopped.startswith("Stopped.") and "job-2  stopped" in stopped

        assert (await _call(tools["wait_job"], job_id="job-9")).startswith("ERROR: there is no job")
        assert await _call(tools["wait_job"]) == "No job is running."
    finally:
        await session.jobs.aclose()


def test_the_job_tools_are_offered_only_when_the_session_keeps_jobs(tmp_path: Path) -> None:
    session = _session(tmp_path)
    names = {tool.name for tool in session_tools(session, surface="cli")}
    assert {"start_job", "list_jobs", "wait_job", "stop_job"} <= names
    session.jobs = None
    assert "start_job" not in {tool.name for tool in session_tools(session, surface="cli")}


async def test_a_long_repl_call_answers_still_running_and_is_waited_for(tmp_path: Path) -> None:
    session = _session(tmp_path, eval_wait=0.5)
    session.python = PythonRepl(tmp_path, prepare=lambda ws: (Path(sys.executable), False))
    run = make_run_python_tool(session)
    tools = {tool.name: tool for tool in make_job_tools(session)}
    try:
        assert await _call(run, code="x = 5\nx + 1") == "6"  # a quick call is as before

        reply = await _call(run, code="import time\nprint('started')\ntime.sleep(1.5)\nx * 2")
        assert reply.startswith("Still running after") and "eval-2: run_python" in reply
        assert "Output so far:\nstarted" in reply and "wait_job" in reply
        assert "eval-2  running" in await _call(tools["list_jobs"])
        assert await _call(tools["wait_job"], job_id="eval-2", seconds=20) == "started\n10"

        reply = await _call(run, code="import time\ntime.sleep(60)")
        assert "eval-3" in reply
        stopped = await _call(tools["stop_job"], job_id="eval-3")
        assert stopped.startswith("Interrupted eval-3") and "intact" in stopped
        assert await _call(run, code="x") == "5"  # the session's state survived
    finally:
        await session.jobs.aclose()
        await session.python.aclose()


# ---- what the user and the next turn see -------------------------------------


async def test_the_next_turn_is_told_of_jobs_that_ended_meanwhile(jobs: Jobs) -> None:

    from makker.agent.turns import TurnRunner
    from makker.lab.fakes import ScriptedV3Agent, v3_values_event

    assert jobs.news_note() is None
    job = await _ended(jobs, jobs.start(_py("print('x')"), title="a run").id)
    untold = await _ended(jobs, jobs.start(_py("import sys; sys.exit(2)")).id)
    jobs.seen(jobs.get(job.id))  # the agent waited for this one itself

    agent = ScriptedV3Agent([v3_values_event([])])
    told: list[str] = []

    async def aupdate_state(config: dict, update: dict) -> None:
        told.extend(message.content for message in update["messages"])

    agent.aupdate_state = aupdate_state
    runner = TurnRunner(agent, thread_id="t", news=jobs.news_note)
    await runner.run_prompt("hi")
    await runner.run_prompt("again")
    (note,) = told  # once, and only the one it had not heard about
    assert note.startswith("[harness] Jobs that ended since they were last reported:")
    assert f"{untold.id}  failed (exit code 2)" in note and job.id not in note


async def test_makker_jobs_lists_stops_and_clears(tmp_path: Path, capsys) -> None:
    from makker.interfaces.cli.main import main

    def makker_jobs(*args: str) -> tuple[int, str]:
        code = main(["jobs", *args, "--workspace", str(tmp_path), "--state-home", str(tmp_path)])
        return code, capsys.readouterr().out

    assert makker_jobs() == (0, "No jobs in this workspace.\n")
    session = Jobs(tmp_path, session_id="s")
    try:
        await _ended(session, session.start(_py("print('first')"), title="quick").id)
        session.start(_py("import time; time.sleep(60)"), keep=True)
        code, out = await asyncio.to_thread(makker_jobs)
        assert code == 0 and "job-1  done (exit code 0)" in out and "job-2  running" in out
        assert await asyncio.to_thread(makker_jobs, "log", "job-1") == (0, "first\n")
        code, out = await asyncio.to_thread(makker_jobs, "stop", "job-2")
        assert code == 0 and "job-2  stopped" in out
        assert await asyncio.to_thread(makker_jobs, "stop", "job-7") == (
            2,
            "error: there is no job `job-7` here. `makker jobs` lists them.\n",
        )
        assert await asyncio.to_thread(makker_jobs, "clear") == (0, "Cleared 2 ended jobs.\n")
        assert read_jobs(tmp_path) == []
    finally:
        await session.aclose()


def test_a_shell_command_that_runs_out_of_time_points_at_jobs(tmp_path: Path) -> None:
    from makker.agent.backend import WorkspaceShellBackend

    def reply(jobs: bool) -> str:
        shell = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False, jobs=jobs)
        return shell.execute(_py("import time; time.sleep(5)"), timeout=1).output

    assert reply(jobs=True).endswith("background job (`start_job`), which has no time limit.")
    assert "start_job" not in reply(jobs=False)


async def test_a_job_is_approved_like_a_shell_command_and_keeps_julia_out(tmp_path: Path) -> None:
    from makker.agent.approval import ApprovalPolicy, interrupt_on_config
    from makker.approval_preview import _tool_sections

    assert "start_job" in interrupt_on_config(ApprovalPolicy("ask", workspace=tmp_path))
    card = _tool_sections(
        "start_job", {"command": "flow CASE.DATA", "keep": True}, workspace_root=tmp_path
    )
    assert "flow CASE.DATA" in card[0] and card[1] == "Keeps running after this session ends."

    session = _session(tmp_path)
    tools = {tool.name: tool for tool in make_job_tools(session)}
    try:
        refused = await _call(tools["start_job"], command="julia script.jl")
        assert refused.startswith("ERROR: spawning `julia` through the shell is disabled")
        assert await _call(tools["list_jobs"]) == "No jobs."
    finally:
        await session.jobs.aclose()


async def test_a_jobs_python_is_the_projects(tmp_path: Path) -> None:
    from makker.python.env import env_python, python_env_dir

    jobs = Jobs(tmp_path, session_id="s")
    try:
        assert "VIRTUAL_ENV" not in jobs._job_env() or not python_env_dir(tmp_path).exists()
        python = env_python(python_env_dir(tmp_path))
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")
        env = jobs._job_env()
        assert env["PATH"].split(os.pathsep)[0] == str(python.parent)
        assert env["VIRTUAL_ENV"] == str(python_env_dir(tmp_path))
    finally:
        await jobs.aclose()
