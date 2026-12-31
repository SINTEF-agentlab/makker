"""Jobs: commands that run on their own, and REPL calls that outlive their wait."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from langchain_core.tools import ToolException

from makker.agent.job_tools import make_job_tools, still_running
from makker.agent.pictures import saved_note
from makker.agent.tools import make_run_python_tool, session_tools
from makker.interfaces.server.routes.jobs import _entry
from makker.jobs import runner
from makker.jobs.manager import (
    EvalJob,
    Job,
    Jobs,
    StillRunning,
    describe,
    interrupted,
    read_jobs,
    request_stop,
    tail,
)
from makker.lab.fakes import FakeJulia
from makker.progress import Setup
from makker.python.repl import PythonRepl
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


async def test_a_jobs_start_and_end_go_on_the_sessions_record(jobs: Jobs) -> None:
    from makker.jobs.manager import trace_payload

    seen = []
    jobs.on_event = lambda event, job: seen.append(trace_payload(event, job))
    job = jobs.start(_py("import sys; sys.exit(3)"), title="fail")
    await _ended(jobs, job.id)
    started, ended = seen
    assert (started["event"], started["id"], started["title"]) == ("started", "job-1", "fail")
    assert started["state"] == "running" and started["seconds"] is None
    assert (ended["event"], ended["state"], ended["code"]) == ("ended", "failed", 3)
    assert ended["seconds"] is not None
    # A record that cannot be written costs the job nothing.
    jobs.on_event = lambda event, job: 1 / 0
    assert (await _ended(jobs, jobs.start(_py("print('fine')")).id)).state == "done"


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


def _in_background(command: str) -> str:
    """``command`` put in the background, and the shell going on at once."""
    return f'start "" /b {command} &' if os.name == "nt" else f"{command} &"


async def test_what_a_command_left_running_is_part_of_its_job(jobs: Jobs, tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    child = tmp_path / "child.py"
    child.write_text(
        "import sys, time\n"
        "for _ in range(600):\n"
        "    open(sys.argv[1], 'w').write('x')\n"
        "    time.sleep(0.1)\n"
    )
    # The shell ends at once; the program it put in the background goes on.
    job = jobs.start(_in_background(f'{PY} "{child}" "{beat}"') + " echo started")
    for _ in range(100):
        if beat.exists():
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.5)
    assert jobs.get(job.id).running, "the job ended while what it started still ran"
    jobs.stop(job.id)
    job = await _ended(jobs, job.id)
    assert job.state == "stopped" and tail(job) == "started"
    await asyncio.sleep(0.5)
    last = beat.stat().st_mtime_ns
    await asyncio.sleep(0.5)
    assert beat.stat().st_mtime_ns == last, "the background program ran on after the stop"

    # It is done once the last of it ends.
    quick = await _ended(
        jobs, jobs.start(_in_background(_py("import time; time.sleep(1)")) + " echo off").id
    )
    assert (quick.state, quick.code) == ("done", 0)
    assert quick.ended - quick.started >= 1


@pytest.mark.skipif(
    os.name == "nt",
    reason="a POSIX shell ends at SIGTERM before the command it waits for; cmd waits for it",
)
async def test_a_stopped_command_behind_a_shell_gets_time_to_end_itself(
    jobs: Jobs, tmp_path: Path
) -> None:
    ready, cleaned = tmp_path / "ready", tmp_path / "cleaned"
    script = tmp_path / "simulator.py"
    script.write_text(
        "import signal, sys, time\n"
        "def on_term(*_):\n"
        "    time.sleep(0.3)  # writing its results\n"
        "    open(sys.argv[2], 'w').write('x')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "open(sys.argv[1], 'w').write('x')\n"
        "while True:\n"
        "    time.sleep(0.1)\n"
    )
    # The shell does not become the command when another follows it, so it is
    # the shell that ends at once when the job is stopped.
    job = jobs.start(f'{PY} "{script}" "{ready}" "{cleaned}" && echo finished')
    deadline = time.monotonic() + 30
    while not ready.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    assert ready.exists()
    jobs.stop(job.id)
    assert (await _ended(jobs, job.id)).state == "stopped"
    assert cleaned.exists(), "the command was killed before it could end itself"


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


async def test_a_job_that_cannot_be_started_has_failed_and_the_queue_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = Jobs(tmp_path, session_id="s", cores=1)
    try:
        first = session.start(_py("import time; time.sleep(0.5)"))
        broken, last = session.start("broken"), session.start(_py("print('last')"))
        environment = session._job_env

        def once() -> dict[str, str]:
            monkeypatch.setattr(session, "_job_env", environment)
            raise OSError("no more processes")

        monkeypatch.setattr(session, "_job_env", once)
        states: dict[str, str] = {}
        deadline = time.monotonic() + 20
        while states.get(last.id) != "done" and time.monotonic() < deadline:
            await asyncio.sleep(0.1)  # nobody asks the session, which starts them itself
            states = {job.id: job.state for job in read_jobs(tmp_path)}
        assert states == {first.id: "done", broken.id: "failed", last.id: "done"}
        assert "no more processes" in tail(session.get(broken.id))
    finally:
        await session.aclose()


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


async def test_a_queued_job_stopped_from_outside_its_session_does_not_wait_its_turn(
    tmp_path: Path,
) -> None:
    session = Jobs(tmp_path, session_id="s", cores=1)
    sleeper = _py("import time; time.sleep(60)")
    try:
        running, second, third = (session.start(sleeper) for _ in range(3))
        # `makker jobs stop`, or another session: all they can do is ask.
        assert request_stop(tmp_path, third.id)
        states: dict[str, str] = {}
        deadline = time.monotonic() + 20
        while states.get(third.id) != "stopped" and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            states = {job.id: job.state for job in read_jobs(tmp_path)}
        assert states == {running.id: "running", second.id: "queued", third.id: "stopped"}
        # The one ahead of it still starts when the cores come free.
        session.stop(running.id)
        await _ended(session, running.id)
        deadline = time.monotonic() + 20
        while session.get(second.id).state == "queued" and time.monotonic() < deadline:
            await asyncio.sleep(0.1)  # the first one's runner is leaving
        assert session.get(second.id).state == "running"
    finally:
        await session.aclose()


async def test_jobs_end_with_their_session_unless_kept(tmp_path: Path) -> None:
    session = Jobs(tmp_path, session_id="first")
    sleeper = _py("import time; time.sleep(60)")
    tied = session.start(sleeper)
    kept = session.start(sleeper, keep=True)
    await asyncio.sleep(0.5)
    await session.aclose()

    # What goes on without the session, for a front end to say as it leaves.
    assert [job.id for job in session.kept()] == [kept.id]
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


def test_a_command_on_several_lines_is_refused_on_windows_only() -> None:
    """`cmd.exe` stops at the first line break, quoted or not, and would report
    success for the part it ran."""
    code = 'python -c "import time\nprint(1)"'
    assert runner.line_break_refusal(code, windows=True) == runner.WINDOWS_LINE_BREAK
    assert runner.line_break_refusal("a\r\nb", windows=True) == runner.WINDOWS_LINE_BREAK
    assert runner.line_break_refusal(code, windows=False) is None
    # A line break at either end is trimmed, not refused.
    assert runner.line_break_refusal("\n  echo hi\r\n", windows=True) is None


async def test_what_a_job_prints_is_logged_with_all_its_letters(jobs: Jobs, tmp_path: Path) -> None:
    (tmp_path / "say.py").write_text("print('høyde → 2')", encoding="utf-8")
    command = f'echo målinger æøå&& "{sys.executable}" say.py'
    job = await _ended(jobs, jobs.start(command).id)
    assert tail(job).split() == ["målinger", "æøå", "høyde", "→", "2"]


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe")
async def test_what_cmd_says_itself_in_a_job_has_all_its_letters(
    jobs: Jobs, tmp_path: Path
) -> None:
    (tmp_path / "målinger → 2.csv").touch()
    job = await _ended(jobs, jobs.start('dir /b *.csv & echo "a & b" !x! & exit 3').id)
    assert tail(job).split() == ["målinger", "→", "2.csv", '"a', "&", 'b"', "!x!"]
    assert (job.state, job.code) == ("failed", 3)
    long = await _ended(jobs, jobs.start("echo " + "x" * 9000).id)
    assert (long.state, tail(long).strip()) == ("failed", "The command line is too long.")


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe's first-line limit")
async def test_a_job_on_several_lines_fails_with_why_instead_of_running_its_first_line(
    jobs: Jobs, tmp_path: Path
) -> None:
    ran = tmp_path / "ran"
    job = await _ended(jobs, jobs.start("type nul > ran\necho second").id)
    assert (job.state, job.code) == ("failed", None)
    assert not ran.exists()
    assert tail(job) == f"not started: {runner.WINDOWS_LINE_BREAK}"
    # Line breaks around a one-line command are no reason to refuse it.
    assert (await _ended(jobs, jobs.start("\r\ntype nul > ran\r\n").id)).state == "done"
    assert ran.exists()


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe's first-line limit")
async def test_start_job_refuses_a_command_on_several_lines_on_windows(tmp_path: Path) -> None:
    session = _session(tmp_path)
    start = {tool.name: tool for tool in make_job_tools(session)}["start_job"]
    try:
        reply = await _call(start, command=_py("import time\nprint(1)"))
        assert reply == f"ERROR: {runner.WINDOWS_LINE_BREAK}"
        assert session.jobs.list() == []
    finally:
        await session.jobs.aclose()


def test_a_job_whose_runner_died_is_lost_not_running(tmp_path: Path) -> None:
    job_dir = tmp_path / ".makker" / "jobs" / "1"
    job_dir.mkdir(parents=True)
    old = time.time() - 10 * runner.HEARTBEAT_STALE
    runner.write_json(job_dir / "meta.json", {"command": "x", "created": old, "session": "s"})
    # Not started yet: it waits in its session's queue, however long that takes,
    # while the session keeps its record fresh.
    assert read_jobs(tmp_path)[0].state == "queued"
    os.utime(job_dir / "meta.json", (old, old))
    assert read_jobs(tmp_path)[0].state == "lost"
    (job_dir / "alive").touch()
    os.utime(job_dir / "alive", (old, old))
    (job,) = read_jobs(tmp_path)
    assert job.state == "lost"


async def test_a_late_heartbeat_does_not_make_a_job_lost_while_its_runner_is_there(
    jobs: Jobs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str]] = []
    jobs.on_event = lambda event, job: seen.append((event, job.state))
    job = jobs.start(_py("import time; time.sleep(60)"))
    # The machine slept, or the file server's clock is behind this one's: every
    # heartbeat reads as too old.
    monkeypatch.setattr(runner, "HEARTBEAT_STALE", 0.0)
    assert read_jobs(tmp_path)[0].state == "lost"  # by the files alone
    # Its session holds the runner, and asks that instead.
    assert [listed.state for listed in jobs.list()] == ["running"]
    assert jobs.news() == [] and seen == [("started", "running")]
    jobs.stop(job.id)
    assert (await _ended(jobs, job.id)).state == "stopped"
    # So its real end is what goes on the record and to the agent.
    assert [(told.id, told.state) for told in jobs.news()] == [(job.id, "stopped")]
    assert seen == [("started", "running"), ("ended", "stopped")]

    # A runner that died is lost as before, whoever asks.
    orphan = jobs.start(_py("import time; time.sleep(2)"))
    jobs._procs[orphan.id].kill()
    jobs._procs[orphan.id].wait(20)
    assert jobs.get(orphan.id).state == "lost"
    assert [(told.id, told.state) for told in jobs.news()] == [(orphan.id, "lost")]


async def test_a_queued_job_reads_as_queued_everywhere_and_a_kept_one_starts_at_the_end(
    tmp_path: Path,
) -> None:
    session = Jobs(tmp_path, session_id="s", cores=1)
    sleeper = _py("import time; time.sleep(60)")
    running = session.start(sleeper)
    kept = session.start(sleeper, keep=True)
    dropped = session.start(sleeper)
    old = time.time() - 10 * runner.HEARTBEAT_STALE
    for job in (kept, dropped):  # queued for longer than a heartbeat
        meta = tmp_path / ".makker" / "jobs" / job.id.removeprefix("job-") / "meta.json"
        runner.write_json(meta, {**json.loads(meta.read_text()), "created": old})
        os.utime(meta, (old, old))
    await asyncio.sleep(1.2)  # the session says they still wait
    # A reader that does not hold the queue sees them queued, not lost.
    states = {job.id: job.state for job in read_jobs(tmp_path)}
    assert states == {running.id: "running", kept.id: "queued", dropped.id: "queued"}
    assert session.news() == []
    # A kept job goes on without the session, so it starts when the session ends.
    await session.aclose()
    later = Jobs(tmp_path, session_id="later")
    try:
        assert later.get(kept.id).state == "running"
        assert later.get(dropped.id).state == "stopped"
    finally:
        request_stop(tmp_path, kept.id)
        await _ended(later, kept.id)
        await later.aclose()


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


async def test_a_wait_of_no_time_on_a_long_repl_call_answers_at_once() -> None:
    jobs = Jobs(Path.cwd(), session_id="s", eval_wait=0.05)
    release = asyncio.Event()

    async def evaluate(sink) -> str:
        await release.wait()
        return "the result"

    try:
        with pytest.raises(StillRunning):
            await jobs.run_eval("run_julia", evaluate)
        jobs.eval_wait = 60.0  # what a wait takes that is not told how long
        with pytest.raises(StillRunning):
            await asyncio.wait_for(jobs.attend("eval-1", timeout=0), 10)
        release.set()
        assert await jobs.attend("eval-1", timeout=5) == "the result"
    finally:
        await jobs.aclose()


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


async def test_an_eval_runs_on_a_loop_that_starts_tasks_at_once() -> None:
    # The TUI's loop (Textual) has asyncio's eager task factory: a task runs up
    # to its first await as it is made.
    asyncio.get_running_loop().set_task_factory(asyncio.eager_task_factory)
    try:
        jobs = Jobs(Path.cwd(), session_id="s", eval_wait=5)
        heard: list[str] = []

        async def ok(sink) -> str:
            sink("out\n")
            return "42"

        assert await jobs.run_eval("run_python", ok, on_output=heard.append) == "42"
        assert heard == ["out\n"] and jobs.eval_jobs() == []
    finally:
        asyncio.get_running_loop().set_task_factory(None)


async def test_an_eval_that_ends_after_its_stop_gave_up_reads_as_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from makker.jobs import manager

    monkeypatch.setattr(manager, "_STOP_GRACE", 0.1)
    jobs = Jobs(Path.cwd(), session_id="s", eval_wait=0.05)

    async def evaluate(sink) -> str:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0.3)  # a slow interrupt
            raise
        return "never"

    with pytest.raises(StillRunning):
        await jobs.run_eval("run_julia", evaluate)
    assert await jobs.stop_eval("eval-1") == (False, "")
    await asyncio.sleep(0.4)
    assert [job.state for job in jobs.list() if job.kind == "eval"] == ["stopped"]
    with pytest.raises(RuntimeError, match="stopped before it finished"):
        await jobs.attend("eval-1", timeout=1)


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
        session_id="jobs-test",
    )
    session.jobs = Jobs(tmp_path, session_id="jobs-test", eval_wait=eval_wait)
    return session


async def _call(tool, **args) -> str:
    msg = await tool.ainvoke({"type": "tool_call", "name": tool.name, "id": "c1", "args": args})
    return str(getattr(msg, "content", msg))


async def test_a_command_that_ends_at_once_is_answered_in_full(tmp_path: Path) -> None:
    session = _session(tmp_path)
    start = {tool.name: tool for tool in make_job_tools(session)}["start_job"]
    try:
        failed = await _call(start, command=_py("import sys; print('no DATES'); sys.exit(3)"))
        assert "job-1  failed (exit code 3)" in failed and failed.endswith("no DATES")
        assert session.jobs.news() == []  # told already
    finally:
        await session.jobs.aclose()


async def test_the_job_tools_start_list_wait_and_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent import job_tools

    monkeypatch.setattr(job_tools, "A_MOMENT", 0.0)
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


@pytest.mark.usefixtures("matplotlib_ready")
async def test_a_long_calls_figures_are_shown_when_it_ends(tmp_path: Path) -> None:
    from makker.trace.schema import ARTIFACT

    session = _session(tmp_path, eval_wait=0.3)
    session.python = PythonRepl(
        tmp_path,
        prepare=lambda ws: (Path(sys.executable), None),
        figures_dir=tmp_path / "figures",
    )
    run = make_run_python_tool(session)
    wait = {tool.name: tool for tool in make_job_tools(session)}["wait_job"]
    code = (
        "import time, matplotlib.pyplot as plt\ntime.sleep(1.5)\nplt.plot([1, 2])\nprint('drawn')"
    )
    try:
        assert (await _call(run, code=code)).startswith("Still running after")
        assert session.trace.events_of(ARTIFACT) == []
        msg = await wait.ainvoke(
            {"type": "tool_call", "name": "wait_job", "id": "c2", "args": {"job_id": "eval-1"}}
        )
        (shown,) = session.trace.events_of(ARTIFACT)
        # The figure is named, and given to look at, as from a call that ends in time.
        text, picture = msg.content
        assert text["text"] == f"drawn\n{saved_note(session, shown.payload['path'], 'figure')}"
        assert picture["type"] == "image"
    finally:
        await session.jobs.aclose()
        await session.python.aclose()


async def test_a_plot_does_not_wait_behind_a_long_julia_call_and_a_reset_says_it_stopped_it(
    tmp_path: Path,
) -> None:
    from makker.agent.plot_julia import make_close_julia_plots_tool
    from makker.agent.tools import make_reset_julia_tool, make_run_julia_tool
    from makker.kernel.result import EvalResult

    release = asyncio.Event()

    async def slow(code: str) -> EvalResult:
        if code == "solve()":
            await release.wait()
        return EvalResult(output="")

    session = _session(tmp_path, eval_wait=0.1)
    session.julia = FakeJulia(eval_handler=slow)
    try:
        assert (await _call(make_run_julia_tool(session), code="solve()")).startswith("Still")
        closed = await _call(make_close_julia_plots_tool(session, surface="cli"))
        assert closed.startswith("ERROR: Julia is still running eval-1") and "wait_job" in closed
        # A reset refused before Julia is touched stops nothing.
        refused = await _call(make_reset_julia_tool(session), environment="nowhere")
        assert refused.startswith("ERROR") and "stopped" not in refused
        reset = await _call(make_reset_julia_tool(session))
        assert reset.endswith("This stopped eval-1, which was still running.")
    finally:
        release.set()
        await session.jobs.aclose()


async def test_a_reset_of_python_says_which_run_it_stopped(tmp_path: Path) -> None:
    from makker.agent.tools import make_reset_python_tool

    session = _session(tmp_path, eval_wait=60)
    session.python = PythonRepl(tmp_path, prepare=lambda ws: (Path(sys.executable), None))
    run, reset = make_run_python_tool(session), make_reset_python_tool(session)
    try:
        assert await _call(run, code="6 * 7") == "42"
        assert "stopped" not in await _call(reset)
        session.jobs.eval_wait = 0.3
        assert (await _call(run, code="import time; time.sleep(60)")).startswith("Still")
        assert (await _call(reset)).endswith("This stopped eval-2, which was still running.")
    finally:
        await session.jobs.aclose()
        await session.python.aclose()


async def test_a_plot_made_beside_a_julia_call_within_its_wait_is_not_refused(
    tmp_path: Path,
) -> None:
    """Two calls of one turn: the second waits its turn, as a second `run_julia`
    does, and is not told to wait for a job there is none of."""
    from makker.agent.plot_julia import make_close_julia_plots_tool
    from makker.agent.tools import make_run_julia_tool
    from makker.kernel.result import EvalResult

    release = asyncio.Event()

    async def slow(code: str) -> EvalResult:
        if code == "solve()":
            await release.wait()
        return EvalResult(output="")

    session = _session(tmp_path, eval_wait=30)
    session.julia = FakeJulia(eval_handler=slow)
    try:
        solving = asyncio.ensure_future(_call(make_run_julia_tool(session), code="solve()"))
        await asyncio.sleep(0.05)  # running, well within its wait
        closing = asyncio.ensure_future(_call(make_close_julia_plots_tool(session, surface="cli")))
        await asyncio.sleep(0.05)
        release.set()
        assert not (await closing).startswith("ERROR")
        assert not (await solving).startswith(("ERROR", "Still"))
    finally:
        release.set()
        await session.jobs.aclose()


def test_the_job_tools_are_offered_only_when_the_session_keeps_jobs(tmp_path: Path) -> None:
    session = _session(tmp_path)
    names = {tool.name for tool in session_tools(session, surface="cli")}
    assert {"start_job", "list_jobs", "wait_job", "stop_job"} <= names
    session.jobs = None
    assert "start_job" not in {tool.name for tool in session_tools(session, surface="cli")}


async def test_a_long_repl_call_answers_still_running_and_is_waited_for(tmp_path: Path) -> None:
    session = _session(tmp_path, eval_wait=60)
    session.python = PythonRepl(tmp_path, prepare=lambda ws: (Path(sys.executable), None))
    run = make_run_python_tool(session)
    tools = {tool.name: tool for tool in make_job_tools(session)}
    try:
        # A quick call is as before, here with the start of Python.
        assert await _call(run, code="x = 5\nx + 1") == "6"

        session.jobs.eval_wait = 0.5
        reply = await _call(run, code="import time\nprint('started')\ntime.sleep(1.5)\nx * 2")
        assert reply.startswith("Still running after") and "eval-2: run_python" in reply
        assert "Output so far:\nstarted" in reply and "wait_job" in reply
        assert "eval-2  running" in await _call(tools["list_jobs"])
        assert _entry(session, session.jobs.list()[-1])["repl"] == "Python"
        assert await _call(tools["wait_job"], job_id="eval-2", seconds=20) == "started\n10"

        reply = await _call(run, code="import time\ntime.sleep(60)")
        assert "eval-3" in reply
        stopped = await _call(tools["stop_job"], job_id="eval-3")
        assert stopped.startswith("Interrupted eval-3") and "intact" in stopped
        assert await _call(run, code="x") == "5"  # the session's state survived
    finally:
        await session.jobs.aclose()
        await session.python.aclose()


def test_the_web_ui_finds_a_long_calls_result_in_the_replies() -> None:
    """Its REPL view knows a call that became a job, and how it ended, by what the
    job tools say (`webapp/src/repl.ts`)."""
    webapp = Path(__file__).parents[1] / "src/makker/interfaces/server/webapp"
    source = (webapp / "src/repl.ts").read_text(encoding="utf-8")
    pattern = dict(re.findall(r"^const ([A-Z_]+) =\s*/(.*)/g?;$", source, re.MULTILINE))

    job = EvalJob("eval-3", "run_julia", task=None)
    found = re.fullmatch(pattern["STILL_RUNNING"], still_running(StillRunning(job)))
    assert found.groups() == ("eval-3", None)
    job.write("step 1\n\nstep 2\n")
    compiling = Setup(step="Compiling Julia packages", total=341, left=["A", "B", "C"])
    getting_ready = SimpleNamespace(progress=SimpleNamespace(setup=compiling))
    stuck = SimpleNamespace(quiet_for=lambda: 60.0)
    for repl in (None, stuck, getting_ready):
        job.repl = repl
        for released in (False, True):
            reply = still_running(StillRunning(job, released=released))
            found = re.fullmatch(pattern["STILL_RUNNING"], reply)
            assert found.groups() == ("eval-3", "step 1\n\nstep 2")
            job._heard -= 100  # and with output that is some minutes old
    assert "so far, the last of it 8 min 20 s ago:" in reply
    assert reply.endswith("is not ready yet: Compiling Julia packages, 338 of 341.")

    kept = interrupted("eval-3", "run_julia", 5, True, "step 1")
    assert re.search(pattern["AT_STOP"], kept)[1] == "step 1"

    session = SimpleNamespace(surface="web", output_dir=webapp, workspace=webapp)
    noted = f"42\n{saved_note(session, 'a.png', 'figure')}\n\n[harness] The environment is new."
    assert re.sub(pattern["FOR_THE_AGENT"], "", noted) == "42"


def test_a_running_job_tells_when_its_last_output_came(tmp_path: Path) -> None:
    log = tmp_path / "output.log"
    log.write_text("step 1\n")
    now = time.time()
    job = Job("job-1", "process", "sweep", "running", started=now - 300, log=log)
    assert describe(job, tmp_path) == "job-1  running  5 min 0 s  sweep  log: output.log"
    os.utime(log, (now - 240, now - 240))
    assert "5 min 0 s  last output 4 min 0 s ago  sweep" in describe(job, tmp_path)


async def test_a_wait_ends_early_once_the_repl_does_nothing(tmp_path: Path, monkeypatch) -> None:
    """The agent is told, once, that a call waits or is stuck: it can tell which, and a
    wait to its end told it only that the code "keeps running"."""
    monkeypatch.setattr("makker.jobs.manager.QUIET_S", 3.0)
    monkeypatch.setattr("makker.kernel.work._LOOK_S", 0.5)
    session = _session(tmp_path, eval_wait=60)
    session.python = PythonRepl(tmp_path, prepare=lambda ws: (Path(sys.executable), None))
    run = make_run_python_tool(session)
    tools = {tool.name: tool for tool in make_job_tools(session)}
    busy = "import time\nend = time.time() + 5\nwhile time.time() < end: pass\n'computed'"
    try:
        assert await _call(run, code=busy) == "'computed'"

        started = time.monotonic()
        reply = await _call(run, code="import time\ntime.sleep(60)")
        assert "computed nothing" in reply and "`stop_job`" in reply
        # One that waits behind it is told at once.
        behind = await _call(run, code="1 + 1")
        assert "computed nothing" in behind
        assert time.monotonic() - started < 20
        # Told of it, the agent may still wait as long as it asks to.
        started = time.monotonic()
        assert "computed nothing" in await _call(tools["wait_job"], job_id="eval-2", seconds=2)
        assert time.monotonic() - started >= 2
        assert "intact" in await _call(tools["stop_job"], job_id="eval-2")
    finally:
        await session.jobs.aclose()
        await session.python.aclose()


async def test_the_user_moves_a_call_to_the_background(tmp_path: Path) -> None:
    from makker.jobs.manager import current_call

    session = _session(tmp_path, eval_wait=60)
    session.python = PythonRepl(tmp_path, prepare=lambda ws: (Path(sys.executable), None))
    run = make_run_python_tool(session)
    tools = {tool.name: tool for tool in make_job_tools(session)}
    try:
        await _call(run, code="1")  # started
        current_call.set("call-7")
        call = asyncio.ensure_future(_call(run, code="import time\ntime.sleep(2)\n'done'"))
        await asyncio.sleep(0.3)
        assert not session.jobs.release("another")
        assert session.jobs.release("call-7")
        assert "The user moved it to the background" in await asyncio.wait_for(call, 1)
        assert await _call(tools["wait_job"], job_id="eval-2", seconds=20) == "'done'"
        assert not session.jobs.release("call-7")
    finally:
        await session.jobs.aclose()
        await session.python.aclose()


async def test_a_wait_for_every_job_is_one_wait(tmp_path: Path) -> None:
    from makker.agent.tools import tool_output_writer
    from makker.jobs.manager import current_call

    session = _session(tmp_path, eval_wait=0.01)
    tools = {tool.name: tool for tool in make_job_tools(session)}
    ends = asyncio.Event()

    async def long(_sink) -> str:
        await ends.wait()
        return "ended"

    try:
        for title in ("run_julia", "run_python"):
            with pytest.raises(StillRunning):
                await session.jobs.run_eval(title, long)
        await _call(tools["start_job"], command=_py("import time; time.sleep(60)"))
        started = time.monotonic()
        waited = await _call(tools["wait_job"], seconds=1)
        assert time.monotonic() - started < 2
        assert waited.count("Still running after") == 2 and "job-1  running" in waited

        # The user has the agent go on: that ends the wait for each of them.
        current_call.set("call-1")
        for job_id in ("", "job-1"):
            waiting = asyncio.ensure_future(_call(tools["wait_job"], job_id=job_id, seconds=60))
            await asyncio.sleep(0.1)
            assert session.jobs.release("call-1")
            waited = await asyncio.wait_for(waiting, 2)
            assert waited.count("The user moved it to the background") == 1
            assert "job-1  running" in waited

        # The user stops the call: the agent is told which run was stopped with it.
        told: list[str] = []
        tool_output_writer.set(told.append)
        waiting = asyncio.ensure_future(_call(tools["wait_job"], seconds=60))
        await asyncio.sleep(0.1)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert "eval-1 was interrupted" in "".join(told)
        assert [job.id for job in session.jobs.eval_jobs()] == ["eval-2"]
    finally:
        ends.set()
        await session.jobs.aclose()


# ---- what the user and the next turn see -------------------------------------


async def test_the_next_turn_is_told_of_jobs_that_ended_meanwhile(jobs: Jobs) -> None:

    from makker.agent.turns import TurnRunner
    from makker.lab.fakes import ScriptedAgent, values_part

    assert jobs.news_note() is None
    job = await _ended(jobs, jobs.start(_py("print('x')"), title="a run").id)
    untold = await _ended(jobs, jobs.start(_py("import sys; sys.exit(2)")).id)
    jobs.seen(jobs.get(job.id))  # the agent waited for this one itself

    agent = ScriptedAgent([values_part([])])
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


async def test_the_next_turn_is_told_of_a_long_repl_call_that_ended_meanwhile(
    tmp_path: Path,
) -> None:
    jobs = Jobs(tmp_path, session_id="s", eval_wait=0.05)
    release = asyncio.Event()

    async def evaluate(sink) -> str:
        await release.wait()
        return "42"

    try:
        with pytest.raises(StillRunning):
            await jobs.run_eval("run_julia", evaluate)
        assert jobs.news_note() is None  # still running
        release.set()
        await asyncio.sleep(0.05)
        note = jobs.news_note()
        assert note is not None and "eval-1  done  run_julia: `wait_job` gives its result" in note
        assert jobs.news_note() is None  # told once
        assert await jobs.attend("eval-1") == "42"
    finally:
        await jobs.aclose()


async def test_a_resumed_session_is_told_only_of_jobs_it_has_not_heard_about(
    tmp_path: Path,
) -> None:
    first = Jobs(tmp_path, session_id="s1")
    told = await _ended(first, first.start(_py("print('x')")).id)
    assert [job.id for job in first.news()] == [told.id]
    waited = await _ended(first, first.start(_py("print('y')")).id)
    first.seen(waited)  # the agent waited for this one itself
    cut_short = first.start(_py("import time; time.sleep(60)"))
    await first.aclose()
    # Another session's agent looking at a job is not this one's being told.
    Jobs(tmp_path, session_id="s2").seen(first.get(cut_short.id))

    # Resumed, after the server made room or restarted: the same session id.
    resumed = Jobs(tmp_path, session_id="s1")
    try:
        # Only the one that ended with the session, which nobody was told of.
        assert [(job.id, job.state) for job in resumed.news()] == [(cut_short.id, "stopped")]
        assert resumed.news() == []
    finally:
        await resumed.aclose()


async def test_a_job_number_given_again_after_a_clear_is_reported_too(
    jobs: Jobs, tmp_path: Path, capsys
) -> None:
    from makker.interfaces.cli.main import main

    first = await _ended(jobs, jobs.start(_py("print('x')")).id)
    assert [job.id for job in jobs.news()] == [first.id]
    clear = ["jobs", "clear", "--workspace", str(tmp_path), "--state-home", str(tmp_path)]
    assert await asyncio.to_thread(main, clear) == 0
    again = await _ended(jobs, jobs.start(_py("print('y')")).id)
    assert again.id == first.id  # the number is free again
    assert [job.id for job in jobs.news()] == [again.id]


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


async def test_stopping_a_lost_job_says_its_command_may_still_run(tmp_path: Path, capsys) -> None:
    """What ran it is gone, and nothing here reaches its command: said, with the
    process id it had, instead of "had already ended"."""
    from makker.interfaces.cli.main import main

    old = time.time() - 10 * runner.HEARTBEAT_STALE
    for number, started in (("1", True), ("2", False)):
        job_dir = tmp_path / ".makker" / "jobs" / number
        job_dir.mkdir(parents=True)
        meta = {"command": "flow CASE.DATA", "created": old, "session": "jobs-test"}
        runner.write_json(job_dir / "meta.json", meta)
        os.utime(job_dir / "meta.json", (old, old))
        if started:
            (job_dir / "alive").touch()
            os.utime(job_dir / "alive", (old, old))
            (job_dir / "pid").write_text("4242", encoding="utf-8")
    said = (
        "job-1 is lost: what ran it is gone, so it cannot be stopped from here. "
        "Its command may still be running; it had process id 4242."
    )

    session = _session(tmp_path)
    tools = {tool.name: tool for tool in make_job_tools(session)}
    try:
        reply = await _call(tools["stop_job"], job_id="job-1")
        assert reply.startswith(said + "\njob-1  lost")
        # One that was never started has no command to speak of.
        reply = await _call(tools["stop_job"], job_id="job-2")
        assert reply.startswith("job-2 had already ended.")
    finally:
        await session.jobs.aclose()

    stop = ["jobs", "stop", "job-1", "--workspace", str(tmp_path), "--state-home", str(tmp_path)]
    assert (main(stop), capsys.readouterr().out) == (1, said + "\n")
    stop[2] = "job-2"
    assert (main(stop), capsys.readouterr().out) == (0, "job-2 had already ended (lost).\n")


def test_a_shell_command_that_runs_out_of_time_points_at_jobs(tmp_path: Path) -> None:
    from makker.agent.backend import WorkspaceShellBackend

    def reply(jobs: bool) -> str:
        shell = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False, jobs=jobs)
        return shell.execute(_py("import time; time.sleep(5)"), timeout=1).output

    assert reply(jobs=True).endswith("background job (`start_job`), which has no time limit.")
    assert "start_job" not in reply(jobs=False)


def test_a_session_without_jobs_is_not_sent_to_start_job(tmp_path: Path) -> None:
    """With jobs turned off there is no such tool: neither the prompt nor a refusal names it."""
    from makker.agent.backend import WorkspaceShellBackend
    from makker.agent.prompts import assemble_session_prompt

    def refused(jobs: bool) -> str:
        shell = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False, jobs=jobs)
        reply = shell.execute("julia run.jl")
        assert reply.exit_code == 2
        return reply.output

    assert refused(jobs=True).endswith("A long run goes to `start_job`.")
    assert "start_job" not in refused(jobs=False)

    assert "`start_job` runs a shell command" in assemble_session_prompt([], julia=True)
    without = assemble_session_prompt([], julia=True, python=True, jobs=False)
    assert "start_job" not in without and "job" not in without
    assert "Run all Julia there, never as a `julia` process" in without


async def test_a_job_is_approved_like_a_shell_command_and_may_run_julia(tmp_path: Path) -> None:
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
        # Refused in the shell, where it would be another Julia beside the session's.
        assert "job-1" in await _call(tools["start_job"], command="julia --version")
    finally:
        await session.jobs.aclose()


async def test_a_jobs_python_and_julia_are_the_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.python.env import env_python, python_env_dir
    from makker.workspace import workspace_julia_env

    for name in ("JULIA_PROJECT", "VIRTUAL_ENV"):
        monkeypatch.delenv(name, raising=False)
    jobs = Jobs(tmp_path, session_id="s")
    try:
        env = jobs._job_env()
        assert "VIRTUAL_ENV" not in env and "JULIA_PROJECT" not in env
        # A Julia started in a job keeps the caches of the project's environment.
        assert env.get("JULIA_MAX_NUM_PRECOMPILE_FILES") == os.environ.get(
            "JULIA_MAX_NUM_PRECOMPILE_FILES", "30"
        )
        python = env_python(python_env_dir(tmp_path))
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")
        julia = workspace_julia_env(tmp_path)
        julia.mkdir(parents=True)
        (julia / "Project.toml").write_text("[deps]\n", encoding="utf-8")
        env = jobs._job_env()
        assert env["PATH"].split(os.pathsep)[0] == str(python.parent)
        assert env["VIRTUAL_ENV"] == str(python_env_dir(tmp_path))
        assert env["JULIA_PROJECT"] == str(julia)
    finally:
        await jobs.aclose()


async def test_a_job_that_names_python_has_the_projects_made_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent import backend
    from makker.python.env import PythonEnvError

    asked: list[tuple[str, Path, Path | None]] = []

    def make(command: str, workspace: Path, chosen: Path | None) -> str | None:
        asked.append((command, workspace, chosen))
        if len(asked) > 1:
            raise PythonEnvError("no uv")
        return "Made the environment."

    monkeypatch.setattr(backend, "projects_python", make)
    session = _session(tmp_path)
    start = next(tool for tool in make_job_tools(session) if tool.name == "start_job")
    try:
        assert "[Made" not in await _call(start, command="echo 1") and not asked
        session.python = SimpleNamespace(chosen=None)
        assert (await _call(start, command="echo 2")).endswith("\n\n[Made the environment.]")
        assert await _call(start, command="echo 3") == "ERROR: no uv"
        assert asked == [("echo 2", tmp_path, None), ("echo 3", tmp_path, None)]
    finally:
        session.python = None
        await session.jobs.aclose()


async def test_a_job_runs_as_the_repls_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A job has the session's settings, read when it starts (a display comes
    later), the Julia environment the REPL is on now, and no credentials."""
    monkeypatch.setenv("SOME_SERVICE_API_KEY", "secret")
    session_env = {"OPENBLAS_NUM_THREADS": "2"}
    on = tmp_path / "other-env"
    jobs = Jobs(tmp_path, session_id="s", env=session_env, julia_project=lambda: on)
    try:
        session_env["DISPLAY"] = ":99"
        env = jobs._job_env()
        assert env["OPENBLAS_NUM_THREADS"] == "2" and env["DISPLAY"] == ":99"
        assert env["JULIA_PROJECT"] == str(on)
        assert "SOME_SERVICE_API_KEY" not in env
    finally:
        await jobs.aclose()


async def test_the_jobs_routes_list_show_and_stop(jobs: Jobs) -> None:
    """What the web UI's Jobs dialog reads: the list newest first, one job's
    output, and a stop for a command that runs or waits."""
    from makker.interfaces.server.routes import jobs as routes

    host = SimpleNamespace(session=SimpleNamespace(jobs=jobs, julia=None, python=None))
    manager = SimpleNamespace(get=lambda sid: host if sid == "s1" else None)
    first = jobs.start(_py("print('first out')"), title="first")
    await _ended(jobs, first.id)
    long = jobs.start(_py("import time; time.sleep(60)"), title="long", cores=2)
    while jobs.get(long.id).state == "queued":  # the first one's runner is leaving
        await asyncio.sleep(0.05)
    waits = jobs.start(_py("print('never')"), title="waits")

    listing = await routes.list_jobs("s1", manager)
    assert listing["enabled"]
    assert [(job["title"], job["state"]) for job in listing["jobs"]] == [
        ("waits", "queued"),
        ("long", "running"),
        ("first", "done"),
    ]
    assert listing["jobs"][1]["cores"] == 2 and listing["jobs"][0]["elapsed"] == ""
    assert (await routes.show_job("s1", first.id, manager))["output"] == "first out"

    assert (await routes.stop_job("s1", waits.id, manager))["state"] == "stopped"
    await routes.stop_job("s1", long.id, manager)
    assert (await _ended(jobs, long.id)).state == "stopped"

    for missing in (("s1", "job-99"), ("s1", "job-../1"), ("nobody", first.id)):
        with pytest.raises(HTTPException) as refused:
            await routes.show_job(*missing, manager)
        assert refused.value.status_code == 404
    # A session that keeps no jobs says so, and the page shows no Jobs item.
    host.session.jobs = None
    assert await routes.list_jobs("s1", manager) == {"enabled": False, "jobs": []}
