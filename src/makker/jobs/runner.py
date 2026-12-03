"""Run one process job and record how it ended.

    python runner.py <job_dir>

A small supervisor of its own process, standard library only, so the record
does not depend on the session that started the job still being there:

    meta.json    what to run (written by whoever starts the job)
    output.log   the command's stdout and stderr, as they come
    pid          the command's process id, once it runs
    alive        touched every few seconds while the command runs
    stop         made by anyone who wants the job stopped
    exit.json    how it ended; its presence means the job is over

A job that is not kept ends with its session: the session holds this process's
stdin open, and its closing (the session ending, however it ends) stops the
command. A kept job has no such tie and is stopped only through ``stop`` or its
time limit.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

POLL = 0.2  # seconds between looks at the command, the stop file and the clock
HEARTBEAT = 2.0  # seconds between touches of `alive`
# After this long without a touch, a job with no exit record counts as lost.
HEARTBEAT_STALE = 15.0
STOP_GRACE = 5.0  # seconds a command gets to end itself before it is killed


def stop_tree(child: subprocess.Popen) -> None:
    """Ask the command and everything it started to end, then make them."""
    if os.name == "nt":
        with contextlib.suppress(OSError, ValueError):
            child.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        with contextlib.suppress(OSError):
            os.killpg(child.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(STOP_GRACE)
    if os.name == "nt":
        # The whole tree, whether or not the command itself has gone.
        subprocess.run(
            ["taskkill", "/PID", str(child.pid), "/T", "/F"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
    else:
        with contextlib.suppress(OSError):
            os.killpg(child.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(STOP_GRACE)


def write_json(path: Path, data: dict) -> None:
    """Whole or not at all: a reader never sees half a record."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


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

    # A group of its own, so stopping the job reaches what the command started.
    group: dict = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    started = time.time()
    with open(job_dir / "output.log", "ab") as log:
        try:
            child = subprocess.Popen(
                meta["command"],
                shell=True,
                cwd=meta.get("cwd"),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                **group,
            )
        except OSError as exc:
            log.write(f"could not start: {exc}\n".encode())
            write_json(
                job_dir / "exit.json",
                {"state": "failed", "code": None, "started": started, "ended": time.time()},
            )
            return 1
        (job_dir / "pid").write_text(str(child.pid), encoding="utf-8")
        alive = job_dir / "alive"
        alive.touch()
        state, beat = None, time.monotonic()
        while child.poll() is None:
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
                stop_tree(child)
                break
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
