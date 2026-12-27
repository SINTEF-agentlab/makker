"""Run one process job and record how it ended.

    python runner.py <job_dir>

A small supervisor of its own process, standard library only (with
``makker.procgroup``, which is too), so the record does not depend on the session
that started the job still being there:

    meta.json    what to run (written by whoever starts the job)
    output.log   the command's stdout and stderr, as they come
    pid          the command's process id, once it runs
    alive        touched every few seconds while the command runs
    stop         made by anyone who wants the job stopped
    exit.json    how it ended; its presence means the job is over
    reported     made once the agent of its session was told how it ended

A job that is not kept ends with its session: the session holds this process's
stdin open, and its closing (the session ending, however it ends) stops the
command. A kept job has no such tie and is stopped only through ``stop`` or its
time limit.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from makker.paths import write_json
from makker.procgroup import Tree, spawn_kwargs

POLL = 0.2  # seconds between looks at the command, the stop file and the clock
HEARTBEAT = 2.0  # seconds between touches of `alive`
# After this long without a touch, a job with no exit record counts as lost.
HEARTBEAT_STALE = 15.0
STOP_GRACE = 5.0  # seconds a command gets to end itself before it is killed

# `cmd.exe /c` stops at the first line break, even inside a quoted argument, and
# reports the exit code of what it ran: `python -c "…"` with code on several
# lines would run its first line and end with success. A `.cmd` file or joining
# the lines with `&` can't help, since a quoted argument spans no line in either.
# So on Windows a command with a line break is refused, here, by `start_job` and
# by the shell tool alike.
WINDOWS_LINE_BREAK = (
    "This command has more than one line. On Windows a command runs through "
    "cmd.exe, which stops at the first line break, so only the first line would "
    "run. Put multi-line code in a script file and run that (`python script.py`, "
    "`julia script.jl`), or chain the commands on one line with `&&`."
)


def line_break_refusal(command: str, *, windows: bool | None = None) -> str | None:
    """Why ``command`` can't run as it is on Windows; ``None`` when it can.

    ``windows`` defaults to whether this is Windows. Line breaks at either end
    don't count: :func:`for_shell` trims them before the command runs.
    """
    if windows is None:
        windows = os.name == "nt"
    if windows and any(c in command.strip() for c in "\r\n"):
        return WINDOWS_LINE_BREAK
    return None


def for_shell(command: str) -> str:
    """``command`` as it goes to the shell: on Windows without the blank lines and
    spaces around it, since a leading line break leaves `cmd.exe` nothing to run, and
    with UTF-8 as the character set its programs write (65001). Unchanged elsewhere."""
    return f"chcp 65001>nul 2>&1 & {command.strip()}" if os.name == "nt" else command


def stop_tree(child: subprocess.Popen, tree: Tree) -> None:
    """Ask the command and everything it started to end, then make them.

    The grace is for the whole tree: the shell alone is not the command, and one
    that did not become it (`a && b`, a pipe) ends at the signal at once while the
    command is still ending itself.
    """
    tree.ask_to_end()
    deadline = time.monotonic() + STOP_GRACE
    while time.monotonic() < deadline:
        child.poll()  # an ended shell stays in its group until it is collected
        if not tree.left():
            break
        time.sleep(0.05)
    tree.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(STOP_GRACE)


def main(job_dir: Path) -> int:
    meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
    limit = meta.get("limit")
    session_gone = threading.Event()
    if not meta.get("keep"):

        def watch_session() -> None:
            with contextlib.suppress(Exception):
                sys.stdin.buffer.read()
            session_gone.set()

        threading.Thread(target=watch_session, daemon=True).start()

    started = time.time()
    with open(job_dir / "output.log", "ab") as log:
        if refusal := line_break_refusal(meta["command"]):
            log.write(f"not started: {refusal}\n".encode())
            write_json(
                job_dir / "exit.json",
                {"state": "failed", "code": None, "started": started, "ended": time.time()},
            )
            return 1
        try:
            child = subprocess.Popen(
                for_shell(meta["command"]),
                shell=True,
                cwd=meta.get("cwd"),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                # A group of its own, so stopping the job reaches what the
                # command started.
                **spawn_kwargs(),
            )
        except OSError as exc:
            log.write(f"could not start: {exc}\n".encode())
            write_json(
                job_dir / "exit.json",
                {"state": "failed", "code": None, "started": started, "ended": time.time()},
            )
            return 1
        tree = Tree(child.pid)
        (job_dir / "pid").write_text(str(child.pid), encoding="utf-8")
        alive = job_dir / "alive"
        alive.touch()
        state, beat = None, time.monotonic()
        # What the command left running is the job's too, one it put in the
        # background (`sim &`, `start /b sim`) or one its own children left: the
        # job ends with the last of it, and a stop, the time limit or the
        # session's end reaches all of it.
        while child.poll() is None or tree.left():
            time.sleep(POLL)
            if time.monotonic() - beat >= HEARTBEAT:
                with contextlib.suppress(OSError):
                    alive.touch()
                beat = time.monotonic()
            if (job_dir / "stop").exists():
                state = "stopped"
            elif session_gone.is_set():
                state = "stopped"
                log.write(b"\n[stopped: the session that started this job ended]\n")
            elif limit and time.time() - started > limit:
                state = "timed_out"
                log.write(f"\n[stopped: over its time limit of {limit:g} s]\n".encode())
            if state is not None:
                log.flush()
                stop_tree(child, tree)
                break
        tree.close()
    code = child.returncode
    if state is None:
        state = "done" if code == 0 else "failed"
    write_json(
        job_dir / "exit.json",
        {"state": state, "code": code, "started": started, "ended": time.time()},
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
