"""A server that runs on by itself, for the desktop app on another computer.

The app reaches it over SSH (``desktop/src/remote.js``), and a connection ends with a
closed laptop or a lost network, which must not end a simulation. So the server is its
own: ``makker web --background`` starts it, or finds the one that runs, and says where
it answers. It ends by ``--stop``, or once nobody has used it for a while and nothing
runs.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil

from makker.file_lock import file_lock
from makker.interfaces.server.access import server_token
from makker.paths import state_home, write_json

# How long a server that nobody uses and that has nothing to do goes on: over a night,
# so that a session is as it was left the next morning.
IDLE_S = 16 * 60 * 60
_START_S = 60.0


def _record() -> Path:
    """Where the server of this computer is written down. By the computer's name: the
    machines of a cluster share a home folder."""
    return state_home() / f"server-{socket.gethostname()}.json"


def _answers(port: int) -> bool | None:
    """Whether this user's Makker is on ``port``; ``None`` when what is there takes too
    long to say."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/sessions", headers={"Authorization": f"Bearer {server_token()}"}
    )
    try:
        # Not through a proxy, which the machines of a cluster may be set to use.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=5) as reply:
            return "sessions" in json.load(reply)
    except TimeoutError:
        return None
    except (OSError, ValueError):
        return False


def _running() -> dict[str, Any] | None:
    """The server that runs in the background here: its process and port. One that is too
    busy to answer is waited for, and then a ``RuntimeError``: another one would hide it,
    with the work it does."""
    try:
        found = json.loads(_record().read_text(encoding="utf-8"))
        pid, port = int(found["pid"]), int(found["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    deadline = time.monotonic() + _START_S
    while (answers := _answers(port)) is None and psutil.pid_exists(pid):
        if time.monotonic() > deadline:
            raise RuntimeError(f"Makker runs here (process {pid}), but is too busy to answer.")
    return found if answers else None


def _free_port(preferred: int) -> int:
    for port in (preferred, 0):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return probe.getsockname()[1]
    raise OSError("there is no free port")


def find_or_start(port: int) -> dict[str, Any]:
    """The port and token of the server in the background, started on ``port`` where
    none runs and that is free. ``RuntimeError`` when it does not come up."""
    with file_lock(state_home() / "server.lock"):
        found = _running()
        if found is None:
            found = _start(_free_port(port))
            write_json(_record(), found)
    return {"port": found["port"], "token": server_token()}


def _start(port: int) -> dict[str, Any]:
    log = state_home() / "server.log"
    command = [sys.executable, "-m", "makker", "web", "--port", str(port), "--until-idle"]
    log.unlink(missing_ok=True)
    with os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as out:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            cwd=Path.home(),  # no project of its own: the window lists them
            start_new_session=True,
        )
    deadline = time.monotonic() + _START_S
    while time.monotonic() < deadline and process.poll() is None:
        if _answers(port):
            return {"pid": process.pid, "port": port}
        time.sleep(0.2)
    process.kill()
    said = log.read_text(encoding="utf-8", errors="replace")[-2000:]
    raise RuntimeError(f"Makker did not start in the background:\n{said}")


def stop() -> bool:
    """End the server in the background; whether one ran."""
    with file_lock(state_home() / "server.lock"):
        found = _running()
        if found is None:
            return False
        os.kill(found["pid"], signal.SIGTERM)
        deadline = time.monotonic() + _START_S
        while _answers(found["port"]) is not False and time.monotonic() < deadline:
            time.sleep(0.2)
        _record().unlink(missing_ok=True)
    return True


class UntilIdle:
    """The app, with ``end`` called once nobody has used it for ``IDLE_S`` and nothing
    runs in it."""

    def __init__(self, app: Any, busy: Callable[[], bool], end: Callable[[], None]) -> None:
        self._app, self._busy, self._end = app, busy, end
        self._open = 0
        self._used = time.monotonic()
        threading.Thread(target=self._watch, name="until-idle", daemon=True).start()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            return await self._app(scope, receive, send)
        self._open += 1
        try:
            await self._app(scope, receive, send)
        finally:
            self._open -= 1
            self._used = time.monotonic()

    def _watch(self) -> None:
        while time.monotonic() - self._used < IDLE_S:
            time.sleep(min(60, IDLE_S / 10))
            # What it does is there to be looked at after. A session may begin or end
            # while they are counted, which is use too.
            with contextlib.suppress(RuntimeError):
                if not (self._open or self._busy()):
                    continue
            self._used = time.monotonic()
        self._end()
