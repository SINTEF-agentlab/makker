"""The session's jobs: external commands and REPL calls that outlive a tool call.

Process jobs live on disk under the workspace (``.makker/jobs/<n>/``, see
:mod:`.runner`), so any session of the workspace, and the command line, can list
and stop them. Eval jobs live in the session: they are calls into a REPL, which
ends with it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from makker.jobs import runner
from makker.julia import machine
from makker.kernel.text import render_terminal_output
from makker.procgroup import spawn_kwargs

# What a REPL call answers: its text, or its text and the pictures it made.
Reply = str | list[dict[str, Any]]

JOBS_DIRNAME = "jobs"
_RUNNER = Path(runner.__file__).resolve()
# How much of a REPL call's live output is kept, and how much a reply shows.
_OUTPUT_KEPT = 16_000
OUTPUT_SHOWN = 2_000
# How long a stop waits for an eval to unwind. The kernel's own recovery is
# bounded (it restarts the process when an interrupt is ignored).
_STOP_GRACE = 60.0

# How long work that a message from the user cuts the wait for still has to end:
# a call about to return is not worth making a job of.
CUT_SHORT_GRACE = 5.0

# How long a REPL may compute nothing and print nothing before the wait for its call
# ends, once: the agent, or the user, can tell whether that is right and nobody else can.
# One that loads packages for the first time can look like that for 20 s.
QUIET_S = 30.0
# How old the last output of what runs is before a reply says how old.
_OLD_OUTPUT_S = 30

# The tool call that is being run, by which the user has its wait ended (``release``).
current_call: ContextVar[str | None] = ContextVar("current_call", default=None)

RUNNING_STATES = frozenset({"queued", "running"})


@dataclass
class Job:
    """One job, as anyone looking at it sees it."""

    id: str
    kind: str  # "process" | "eval"
    title: str
    state: str  # queued | running | done | failed | stopped | timed_out | lost
    command: str | None = None
    started: float | None = None
    ended: float | None = None
    code: int | None = None
    log: Path | None = None  # a process job's output, growing as it runs
    cores: int = 1
    keep: bool = False
    session: str | None = None  # the session that started it

    @property
    def running(self) -> bool:
        return self.state in RUNNING_STATES

    def seconds(self) -> int:
        """How long it has run (or ran)."""
        if self.started is None:
            return 0
        return round((self.ended or time.time()) - self.started)


def jobs_dir(workspace: Path) -> Path:
    return workspace / ".makker" / JOBS_DIRNAME


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_job(job_dir: Path) -> Job | None:
    """The job recorded in ``job_dir``. One that has no ``alive`` yet waits in its
    session's queue for cores, and the session keeps its ``meta.json`` fresh."""
    meta = _read_json(job_dir / "meta.json")
    if meta is None:
        return None
    job = Job(
        id=f"job-{job_dir.name}",
        kind="process",
        title=meta.get("title") or "",
        state="queued",
        command=meta.get("command"),
        log=job_dir / "output.log",
        cores=meta.get("cores", 1),
        keep=bool(meta.get("keep")),
        session=meta.get("session"),
    )
    ended = _read_json(job_dir / "exit.json")
    if ended is not None:
        job.state, job.code = ended.get("state", "done"), ended.get("code")
        job.started, job.ended = ended.get("started"), ended.get("ended")
        return job
    # Whoever launches the runner touches `alive` first, and the runner keeps
    # touching it: one that has gone quiet died without leaving a record.
    try:
        beat = (job_dir / "alive").stat().st_mtime
    except OSError:
        with contextlib.suppress(OSError):
            if time.time() - (job_dir / "meta.json").stat().st_mtime >= runner.HEARTBEAT_STALE:
                job.state = "lost"  # its session ended without starting it
        return job
    try:
        job.started = (job_dir / "pid").stat().st_mtime
    except OSError:
        job.started = beat
    job.state = "running" if time.time() - beat < runner.HEARTBEAT_STALE else "lost"
    return job


def read_jobs(workspace: Path) -> list[Job]:
    """Every process job recorded in the workspace, oldest first."""
    root = jobs_dir(workspace)
    if not root.is_dir():
        return []
    numbered = sorted((int(p.name), p) for p in root.iterdir() if p.name.isdigit())
    return [job for _, path in numbered if (job := read_job(path)) is not None]


def request_stop(workspace: Path, job_id: str) -> bool:
    """Ask a process job's runner to stop it; whether there was such a job."""
    job_dir = jobs_dir(workspace) / job_id.removeprefix("job-")
    if not (job_dir / "meta.json").exists():
        return False
    (job_dir / "stop").touch()
    return True


def lost_note(job: Job, workspace: Path) -> str | None:
    """What to answer when a lost job is to be stopped: nothing here reaches its
    command, which ran in a process group of its own and may have outlived what
    ran it. ``None`` for any other job, and for one that was never started.

    The process id is said, not used: by now it may be another program's.
    """
    if job.state != "lost":
        return None
    try:
        pid = (jobs_dir(workspace) / job.id.removeprefix("job-") / "pid").read_text("utf-8")
    except OSError:
        return None
    return (
        f"{job.id} is lost: what ran it is gone, so it cannot be stopped from here. "
        f"Its command may still be running; it had process id {pid.strip()}."
    )


def tail(job: Job, chars: int = OUTPUT_SHOWN) -> str:
    """The end of a process job's output, as a terminal would show it."""
    if job.log is None:
        return ""
    try:
        with open(job.log, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4 * chars))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return render_terminal_output(text).strip()[-chars:]


def duration(seconds: int) -> str:
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {secs} s" if minutes else f"{secs} s"


def interrupted(name: str, tool: str, seconds: int, kept: bool | None, output: str) -> str:
    """What the agent is told of a REPL call it stopped, from a job or over MCP.
    ``kept`` says whether the REPL kept its state: None where it ends with the call."""
    state = {
        True: "Variables and loaded packages are intact.",
        False: "Its REPL had to be restarted to stop it, so its variables and loaded "
        "packages are gone.",
        None: "It ran in the session of a subagent that is done, which ends now.",
    }
    text = f"Interrupted {name} ({tool}) after {duration(seconds)}. {state[kept]}"
    return text + (f"\n\nOutput before the interrupt:\n{output}" if output else "")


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
        parts.append(duration(job.seconds()))
    if job.running and job.log is not None:
        with contextlib.suppress(OSError):
            printed = job.log.stat()
            if printed.st_size and (ago := _ago(printed.st_mtime)):
                parts.append(f"last output {ago}")
    what = job.title or job.command or ""
    if job.command and job.title:
        what = f"{job.title}: {job.command}"
    parts.append(what)
    if job.kind == "process":
        parts.append(f"log: {_log_path(job, workspace)}")
    return "  ".join(part for part in parts if part)


def _ago(when: float) -> str:
    """How long ago the last output came at ``when``; empty for a moment ago."""
    seconds = round(time.time() - when)
    return f"{duration(seconds)} ago" if seconds >= _OLD_OUTPUT_S else ""


def trace_payload(event: str, job: Job) -> dict[str, Any]:
    """A job's start or end as the session's trace records it."""
    return {
        "event": event,
        "id": job.id,
        "title": job.title,
        "command": job.command,
        "state": job.state,
        "cores": job.cores,
        "keep": job.keep,
        "code": job.code,
        "seconds": job.seconds() if job.ended is not None else None,
    }


@dataclass(eq=False)
class LiveOutput:
    """The live output of a call that runs: its tail is kept, and each fragment
    goes to whoever waits on the call."""

    listeners: list[Callable[[str], None]] = field(default_factory=list, kw_only=True)
    _output: str = field(default="", kw_only=True)
    _heard: float = field(default=0.0, kw_only=True)  # when the last of it came

    def write(self, text: str) -> None:
        """Take a fragment of live output: keep its tail, pass it to whoever waits."""
        self._output = (self._output + text)[-_OUTPUT_KEPT:]
        self._heard = time.time()
        for listener in list(self.listeners):
            listener(text)

    def output(self) -> str:
        """The end of the output so far, as a terminal would show it."""
        return render_terminal_output(self._output).strip()[-OUTPUT_SHOWN:]

    def so_far(self) -> str:
        """What a reply says of the output of a call that still runs; empty without any."""
        if not (output := self.output()):
            return ""
        ago = _ago(self._heard)
        return f"\n\nOutput so far{ago and f', the last of it {ago}'}:\n{output}"


@dataclass
class EvalJob(LiveOutput):
    """A REPL call, from when it is made until its result is collected."""

    id: str
    title: str  # the tool that made the call
    task: asyncio.Task[Reply]
    repl: Any = None  # the one it runs on
    started: float = field(default_factory=time.time)
    # Whether a wait for it ran out: from then on it is a job the agent was told of.
    outlasted_wait: bool = False
    told_quiet: bool = False  # the agent knows that nothing seemed to happen

    def seconds(self) -> int:
        return round(time.time() - self.started)

    def as_job(self) -> Job:
        return Job(
            id=self.id,
            kind="eval",
            title=self.title,
            state=(
                "running"
                if not self.task.done()
                else "stopped"
                if self.task.cancelled()
                else "done"
            ),
            started=self.started,
        )


def quiet_for(repl: Any) -> float:
    """For how many seconds the calls that run on ``repl`` have computed and printed
    nothing."""
    asked = getattr(repl, "quiet_for", None)
    return asked() if asked is not None else 0.0


async def goes_quiet(repl: Callable[[], Any]) -> None:
    while quiet_for(repl()) < QUIET_S:
        await asyncio.sleep(1)


def quiet_note(repl: Any, stop: str) -> str | None:
    """What the agent is told of a call that seems to do nothing; ``None`` for one that
    works. ``stop`` is the tool that ends it."""
    if (quiet := quiet_for(repl)) < QUIET_S:
        return None
    return (
        f"Its REPL has computed nothing and printed nothing for {duration(round(quiet))}: "
        "it waits for something (input, a download, a lock, packages it loads for the first "
        "time, other code that runs in the same session), or it is stuck. If it should be "
        f"computing by now, `{stop}` ends it, and then find out what it waited for. Other "
        "calls to this REPL wait their turn."
    )


def getting_ready(repl: Any) -> str:
    """What ``repl`` is at while it gets ready for the call that waits for it; empty for
    one that is."""
    setup = getattr(getattr(repl, "progress", None), "setup", None)
    return f" The session is not ready yet: {setup.at()}." if setup is not None else ""


class StillRunning(Exception):
    """A wait ended before the job did. Carries the job, to say how far it is, and
    whether it was the user who ended the wait."""

    def __init__(self, job: EvalJob, *, released: bool = False) -> None:
        super().__init__(job.id)
        self.job = job
        self.released = released


class Jobs:
    """The jobs of one session in one workspace."""

    def __init__(
        self,
        workspace: Path,
        *,
        session_id: str,
        env: Mapping[str, str] | None = None,
        julia_project: Callable[[], Path | None] | None = None,
        cores: int | None = None,
        eval_wait: float | None = None,
    ) -> None:
        self.workspace = workspace
        self.session_id = session_id
        # What a command has set on top of this process's environment, read
        # when it starts, and the Julia environment it runs on, if not the
        # project's.
        self._env = env or {}
        self._julia_project = julia_project
        # How many cores the process jobs of this session may use together.
        self.cores = cores or machine.cpus()
        # How long a REPL call holds its caller before it becomes a job.
        self.eval_wait = eval_wait
        self._procs: dict[str, subprocess.Popen] = {}  # job id -> its runner
        self._queued: list[str] = []
        self._evals: dict[str, EvalJob] = {}
        self._eval_count = 0
        # The REPL calls the agent was told have ended. For a command that is
        # on disk (`reported` in its folder), where the session finds it when
        # it is resumed.
        self._reported: set[str] = set()
        # What subagents started, until the agent, which only gets their reports, has
        # been told of what still runs.
        self.from_subagents: list[str] = []
        self._closed = False
        self._ticker: asyncio.Task[None] | None = None
        # Told when a command of this session starts ("started") and when it is
        # seen to have ended ("ended"): the session's record of its jobs.
        self.on_event: Callable[[str, Job], None] | None = None
        self._untold: set[str] = set()  # started, and not yet told of as ended
        # Returns once something is worth ending a wait for: the user has sent the
        # agent a message, which it only sees when the call it waits in returns.
        self.cut_short: Callable[[], Awaitable[None]] | None = None
        self._waits = 0  # under way, and none is to be: see ``let_go``
        self._let_go = asyncio.Event()
        self._held: dict[str, asyncio.Event] = {}  # tool call -> set to end its wait

    # ---- process jobs --------------------------------------------------------

    def start(
        self,
        command: str,
        *,
        title: str = "",
        cores: int = 1,
        keep: bool = False,
        limit: float | None = None,
    ) -> Job:
        """Record a command as a job and run it as soon as there are cores for it."""
        job_dir = self._new_dir()
        meta = {
            "command": command,
            "title": title,
            "cwd": str(self.workspace),
            "cores": max(1, int(cores)),
            "keep": keep,
            "limit": limit,
            "session": self.session_id,
        }
        runner.write_json(job_dir / "meta.json", meta)
        job_id = f"job-{job_dir.name}"
        self._queued.append(job_id)
        self._pump()
        if self._queued and (self._ticker is None or self._ticker.done()):
            # Someone has to start the queued ones as cores come free, whether or
            # not anybody asks about the jobs meanwhile.
            self._ticker = asyncio.get_running_loop().create_task(self._tick())
        job = self.get(job_id)
        self._untold.add(job_id)
        self._tell("started", job)
        return job

    async def _tick(self) -> None:
        while self._queued and not self._closed:
            await asyncio.sleep(0.5)
            for job_id in self._queued:  # still waiting, for every other reader
                with contextlib.suppress(OSError):
                    os.utime(self._dir(job_id) / "meta.json")
            with contextlib.suppress(OSError):  # a full disk, say: tried again
                self._pump()

    def _new_dir(self) -> Path:
        root = jobs_dir(self.workspace)
        root.mkdir(parents=True, exist_ok=True)
        number = max((int(p.name) for p in root.iterdir() if p.name.isdigit()), default=0)
        while True:
            number += 1
            try:
                (root / str(number)).mkdir()
            except FileExistsError:
                continue  # another session of this workspace took the number
            return root / str(number)

    def _dir(self, job_id: str) -> Path:
        return jobs_dir(self.workspace) / job_id.removeprefix("job-")

    def _meta(self, job_id: str) -> dict:
        return _read_json(self._dir(job_id) / "meta.json") or {}

    def _pump(self) -> None:
        """Start queued jobs, oldest first, while their cores fit.

        A job that asks for more cores than there are runs alone, so it is not
        left waiting for ever.
        """
        self._reap()
        # One stopped from outside the session (`makker jobs stop`, another
        # session) is over now, not when its turn would have come.
        for job_id in [job for job in self._queued if (self._dir(job) / "stop").exists()]:
            self._queued.remove(job_id)
            self._never_started(job_id)
        while self._queued and not self._closed:
            job_id = self._queued[0]
            wanted = self._meta(job_id).get("cores", 1)
            used = sum(self._meta(running).get("cores", 1) for running in self._procs)
            if self._procs and used + wanted > self.cores:
                return
            self._queued.pop(0)
            if (self._dir(job_id) / "meta.json").is_file():  # not cleared meanwhile
                self._start_or_fail(job_id)

    def _start_or_fail(self, job_id: str) -> None:
        try:
            self._launch(job_id)
        except OSError as exc:
            log = self._dir(job_id) / "output.log"
            log.write_text(f"The job could not be started: {exc}\n", encoding="utf-8")
            self._never_started(job_id, "failed")

    def _never_started(self, job_id: str, state: str = "stopped") -> None:
        runner.write_json(
            self._dir(job_id) / "exit.json",
            {"state": state, "code": None, "started": None, "ended": time.time()},
        )

    def _launch(self, job_id: str) -> None:
        job_dir = self._dir(job_id)
        keep = bool(self._meta(job_id).get("keep"))
        (job_dir / "alive").touch()
        # A group of its own either way: an interrupt of the front end (Ctrl-C in a
        # terminal) must not reach the job. One that is not kept is tied to this
        # session through its stdin instead (see the runner). Not a `Tree`: a
        # kept job must outlive the session, which a tree's job object would end.
        self._procs[job_id] = subprocess.Popen(
            [sys.executable, str(_RUNNER), str(job_dir)],
            stdin=subprocess.DEVNULL if keep else subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=self._job_env(),
            cwd=str(self.workspace),
            **spawn_kwargs(window=False),
        )

    def _job_env(self) -> dict[str, str]:
        """The environment a command runs in: the session's, with the project's
        Python first on the path and its Julia environment the active one, once
        the project has them, so `python script.py` and `julia script.jl` in a
        job run where the project's REPLs do."""
        from makker.credentials import safe_environ
        from makker.julia.precompile import julia_defaults
        from makker.python.env import activated
        from makker.workspace import user_owns_root_project, workspace_julia_env

        env = activated({**julia_defaults(), **safe_environ(), **self._env}, self.workspace)
        julia = self._julia_project() if self._julia_project else None
        if julia is None:
            own = workspace_julia_env(self.workspace)
            if user_owns_root_project(self.workspace):
                julia = self.workspace
            elif (own / "Project.toml").is_file():
                julia = own
        if julia is not None:
            env["JULIA_PROJECT"] = str(julia)
        return env

    def _reap(self) -> None:
        for job_id, proc in list(self._procs.items()):
            if proc.poll() is not None:
                del self._procs[job_id]
        for job_id in list(self._untold):
            job = self.get(job_id)
            if job is None or not job.running:
                self._untold.discard(job_id)
                self._tell("ended", job)

    def _tell(self, event: str, job: Job | None) -> None:
        if job is not None and self.on_event is not None:
            with contextlib.suppress(Exception):  # the record never costs a job
                self.on_event(event, job)

    def get(self, job_id: str) -> Job | None:
        if job_id in self._evals:
            return self._evals[job_id].as_job()
        if not job_id.startswith("job-"):
            return None
        return self._checked(read_job(self._dir(job_id)))

    def _checked(self, job: Job | None) -> Job | None:
        """``job`` as its folder gives it, unless that calls lost a command whose
        runner this session holds and can ask: a heartbeat that reads late (the
        machine slept, a file server's clock is behind) is not the runner's end."""
        if job is not None and job.state == "lost":
            proc = self._procs.get(job.id)
            if proc is not None and proc.poll() is None:
                job.state = "running"
        return job

    def _read_jobs(self) -> list[Job]:
        return [self._checked(job) for job in read_jobs(self.workspace)]

    def list(self) -> list[Job]:
        """Every job of the workspace that is of interest now: the ones still going
        (whoever started them), and the ones this session started."""
        self._pump()
        jobs = []
        for job in self._read_jobs():
            if job.running or job.session == self.session_id:
                jobs.append(job)
        return [*jobs, *(job.as_job() for job in self._evals.values())]

    def stop(self, job_id: str) -> Job | None:
        """Stop a process job: unqueue it, or ask its runner to end it."""
        job = self.get(job_id)
        if job is None or job.kind != "process" or not job.running:
            return job
        if job_id in self._queued:
            self._queued.remove(job_id)
            self._never_started(job_id)
        else:
            request_stop(self.workspace, job_id)
        return self.get(job_id)

    async def wait(self, job_ids: Sequence[str], timeout: float) -> list[Job]:
        """The named process jobs, once they have all ended or ``hold`` ends."""
        await self.hold(job_ids, timeout)
        return [job for job_id in job_ids if (job := self.get(job_id)) is not None]

    async def hold(self, job_ids: Sequence[str], timeout: float) -> bool:
        """Wait until the named process jobs have all ended, ``timeout`` passes, or
        the wait is cut short (``cut_short``). Whether the user ended it (``release``)."""

        async def ended() -> None:
            while any((job := self.get(job_id)) and job.running for job_id in job_ids):
                await asyncio.sleep(0.2)
                self._pump()

        self._pump()
        waiting = asyncio.ensure_future(ended())
        try:
            return await self._hold(waiting, timeout)
        finally:
            waiting.cancel()
            self._pump()

    async def _hold(
        self,
        work: asyncio.Future[Any],
        timeout: float | None,
        until: Awaitable[None] | None = None,
    ) -> bool:
        """Wait for ``work``, at most ``timeout`` seconds, not past ``until``, and not on
        past a message from the user, though work about to end is given the time to.
        Whether the user ended this very wait (``release``)."""

        async def message() -> None:
            assert self.cut_short is not None
            await self.cut_short()
            await asyncio.sleep(CUT_SHORT_GRACE)

        call, released = current_call.get(), asyncio.Event()
        cut = {asyncio.ensure_future(event.wait()) for event in (self._let_go, released)}
        if self.cut_short is not None:
            cut.add(asyncio.ensure_future(message()))
        if until is not None:
            cut.add(asyncio.ensure_future(until))
        self._waits += 1
        if call is not None:
            self._held[call] = released
        try:
            await asyncio.wait({work, *cut}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._waits -= 1
            if call is not None:
                self._held.pop(call, None)
            for waiting in cut:
                waiting.cancel()
        return released.is_set()

    def release(self, call: str | None = None) -> bool:
        """End the wait that the tool call ``call`` is in, or every one: the agent goes on,
        and so does the work. Whether there was one."""
        ended = [event for held, event in self._held.items() if call in (held, None)]
        for released in ended:
            released.set()
        return bool(ended)

    @contextlib.contextmanager
    def let_go(self) -> Iterator[bool]:
        """End the waits under way, and let none begin meanwhile: the work itself runs
        on, also if the turn is stopped. Gives whether there was a wait to end."""
        self._let_go.set()
        try:
            yield self._waits > 0
        finally:
            self._let_go.clear()

    def news(self) -> list[Job]:
        """Jobs of this session that ended since they were last reported on."""
        self._reap()
        ended = [
            job
            for job in self._read_jobs()
            if job.session == self.session_id
            and not job.running
            and not (self._dir(job.id) / "reported").exists()
        ]
        for job in ended:
            self.seen(job)
        return ended

    def news_note(self) -> str | None:
        """What to tell the agent about jobs that ended while it was not looking,
        commands and REPL calls whose result is not collected yet, and about those a
        subagent left running."""
        started, self.from_subagents = self.from_subagents, []
        going = [
            describe(job, self.workspace)
            for job_id in started
            if (job := self.get(job_id)) is not None and job.running
        ]
        lines = [describe(job, self.workspace) for job in self.news()]
        for job in self._evals.values():
            if job.task.done() and job.id not in self._reported:
                self._reported.add(job.id)
                lines.append(
                    f"{job.id}  {job.as_job().state}  {job.title}: `wait_job` gives its result"
                )
        notes = []
        if going:
            notes += [
                "[harness] A subagent started these jobs, and they still run. Use "
                "`wait_job` for their results instead of starting the work again:",
                *going,
            ]
        if lines:
            notes += ["[harness] Jobs that ended since they were last reported:", *lines]
        return "\n".join(notes) or None

    def seen(self, job: Job) -> None:
        """The agent has been told how ``job`` ended; ``news`` leaves it out."""
        if not job.running and job.session == self.session_id:
            with contextlib.suppress(OSError):  # cleared meanwhile
                (self._dir(job.id) / "reported").touch()

    # ---- eval jobs -----------------------------------------------------------

    async def run_eval(
        self,
        title: str,
        evaluate: Callable[[Callable[[str], None]], Awaitable[Reply]],
        *,
        on_output: Callable[[str], None] | None = None,
        repl: Any = None,
    ) -> Reply:
        """Run a call on ``repl``, holding the caller for at most ``eval_wait`` seconds.

        ``evaluate`` is given a sink for live output and returns the call's reply
        (or raises its error). Past the wait the call goes on as a job and this
        raises :class:`StillRunning`; ``attend`` collects it later.
        """
        self._eval_count += 1
        job_id = f"eval-{self._eval_count}"

        async def run() -> Reply:
            # Under an eager task factory, as the TUI's loop (Textual) has, the
            # task starts as it is made, before the job below holds it: let that
            # come first.
            await asyncio.sleep(0)
            return await evaluate(self._evals[job_id].write)

        self._evals[job_id] = EvalJob(job_id, title, asyncio.ensure_future(run()), repl)
        return await self.attend(job_id, on_output=on_output)

    async def attend(
        self,
        job_id: str,
        *,
        on_output: Callable[[str], None] | None = None,
        timeout: float | None = None,
    ) -> Reply:
        """Wait on an eval job; its reply, or :class:`StillRunning`.

        A caller that is itself cancelled (the user stopped the turn) stops the
        eval too: nobody is left to collect it. A REPL that goes quiet ends the wait
        as well, the first time.
        """
        job = self._evals[job_id]
        if on_output is not None:
            job.listeners.append(on_output)
        try:
            wait = self.eval_wait if timeout is None else timeout
            until = None if job.told_quiet else goes_quiet(lambda: job.repl)
            released = await self._hold(job.task, wait, until)
        except asyncio.CancelledError:
            job.task.cancel()
            with contextlib.suppress(BaseException):
                await job.task
            self._evals.pop(job_id, None)
            raise
        finally:
            if on_output is not None:
                job.listeners.remove(on_output)
        if not job.task.done():
            job.outlasted_wait = True
            job.told_quiet = job.told_quiet or quiet_for(job.repl) >= QUIET_S
            raise StillRunning(job, released=released)
        self._evals.pop(job_id, None)
        if job.task.cancelled():  # stopped, and slower to end than stop_job waited
            raise RuntimeError(f"{job_id} was stopped before it finished.")
        return job.task.result()

    async def stop_eval(self, job_id: str) -> tuple[bool, str]:
        """Interrupt an eval job; whether it stopped in time, and its last output."""
        job = self._evals[job_id]
        output = job.output()
        job.task.cancel()
        done, _ = await asyncio.wait({job.task}, timeout=_STOP_GRACE)
        if done:
            self._evals.pop(job_id, None)
        return bool(done), output

    def eval_jobs(self) -> list[EvalJob]:
        return list(self._evals.values())

    def kept(self) -> list[Job]:
        """The jobs of this session that go on running when it ends."""
        return [
            job
            for job in self._read_jobs()
            if job.session == self.session_id and job.keep and job.running
        ]

    # ---- the end of the session ----------------------------------------------

    def unfinished(self) -> bool:
        """Whether ending the session now would end work of its own: a REPL call
        still going, or a command it runs or has queued and did not keep."""
        if any(not job.task.done() for job in self._evals.values()):
            return True
        return any(
            (job := self.get(job_id)) is not None and job.running and not job.keep
            for job_id in (*self._queued, *self._procs)
        )

    async def aclose(self) -> None:
        """End what belongs to the session: its evals, and the jobs it did not keep.

        Closing a runner's stdin is what stops its command, which also covers a
        session that dies without getting here.
        """
        self._closed = True
        # A kept job goes on without the session, so one still waiting for
        # cores starts now; the others never will.
        for job_id in self._queued:
            if self._meta(job_id).get("keep"):
                self._start_or_fail(job_id)
            else:
                self._never_started(job_id)
        self._queued.clear()
        evals = [job.task for job in self._evals.values()]
        for task in evals:
            task.cancel()
        tied = [proc for proc in self._procs.values() if proc.stdin is not None]
        for proc in tied:
            with contextlib.suppress(OSError):
                proc.stdin.close()
        if evals:
            # The interrupt gets to land before the kernel goes, so the code's own
            # cleanup runs (an ensemble removes its workers).
            await asyncio.wait(evals, timeout=runner.STOP_GRACE)
        for proc in tied:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(proc.wait, 3 * runner.STOP_GRACE)
        self._reap()  # how each ended goes on the record before the session does
        self._procs.clear()
