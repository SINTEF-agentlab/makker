"""The server that runs on by itself (``makker web --background``), as the desktop app
starts it on another machine."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from makker.interfaces.server import background
from makker.paths import write_json


@pytest.mark.skipif(os.name == "nt", reason="Linux and macOS only")
def test_one_server_runs_on_and_is_found_again(tmp_path: Path) -> None:
    env = {**os.environ, "XDG_DATA_HOME": str(tmp_path), "MAKKER_NO_UPDATE_CHECK": "1"}
    env["PATH"] = "/usr/bin:/bin"  # no Julia, whose packages it would compile

    def makker(*args: str) -> str:
        command = [sys.executable, "-m", "makker", "web", *args]
        return subprocess.run(
            command, env=env, check=True, capture_output=True, text=True, timeout=60
        ).stdout

    first = json.loads(makker("--background", "--port", "0"))
    try:
        assert json.loads(makker("--background", "--port", "0")) == first

        def ask(token: str) -> int:
            address = f"http://127.0.0.1:{first['port']}/sessions"
            request = urllib.request.Request(address, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status

        # Who may read the log may not have the token.
        log = tmp_path / "makker" / "server.log"
        assert ask(first["token"]) == 200 and first["token"] not in log.read_text()
        assert log.stat().st_mode & 0o077 == 0
        with pytest.raises(urllib.error.HTTPError, match="401"):
            ask("another")
    finally:
        assert makker("--stop") == "Stopped.\n"
    assert makker("--stop") == "No Makker runs in the background.\n"


def test_one_too_busy_to_answer_is_not_taken_for_gone(monkeypatch) -> None:
    monkeypatch.setattr(background, "_START_S", 0)
    write_json(background._record(), {"pid": os.getpid(), "port": 1})
    monkeypatch.setattr(background, "_answers", lambda _port: None)
    with pytest.raises(RuntimeError, match="too busy"):
        background.find_or_start(1)
    monkeypatch.setattr(background, "_answers", lambda _port: False)
    assert background._running() is None


async def test_it_ends_once_nobody_uses_it_and_nothing_runs(monkeypatch) -> None:
    monkeypatch.setattr(background, "IDLE_S", 0.2)
    ended, busy = threading.Event(), threading.Event()
    busy.set()

    async def app(_scope, _receive, _send) -> None:
        assert not ended.wait(0.5)  # a page that is open

    server = background.UntilIdle(app, busy.is_set, ended.set)
    assert not ended.wait(0.5)
    await server({"type": "websocket"}, None, None)
    busy.clear()
    assert ended.wait(5)
