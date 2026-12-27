"""Tests for the ``makker`` run command's process handling."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from types import SimpleNamespace

import pytest

from makker.interfaces.cli import run as run_cmd


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_a_signal_closes_the_session(name, monkeypatch) -> None:
    """A closed terminal (SIGHUP) or a kill (SIGTERM) used to end the process on
    the spot, leaving the session's Xvfb running; now the session is closed."""
    from makker.interfaces import tui
    from makker.julia import requirements
    from makker.session_host import SessionHost

    sig = getattr(signal, name)
    host = SimpleNamespace(
        session=SimpleNamespace(session_id="2026-11-25-1200-abcd"),
        agent=object(),
        backend=None,
        model="openai:gpt-5.4-mini",
        warmup_task=None,
        closed=False,
    )

    async def _start(**_kwargs):
        return host

    async def _aclose():
        host.closed = True

    host.aclose = _aclose

    class _TUI:
        def __init__(self, **_kwargs) -> None:
            pass

        async def run_async(self) -> None:
            assert signal.getsignal(sig) is not signal.SIG_DFL, f"nothing handles {name}"
            os.kill(os.getpid(), sig)
            await asyncio.sleep(30)

    monkeypatch.setattr(SessionHost, "start", staticmethod(_start))
    monkeypatch.setattr(tui, "TUIApp", _TUI)
    monkeypatch.setattr(requirements, "require_julia", lambda: None)
    monkeypatch.setattr(run_cmd, "_warn_if_plotting_unavailable", lambda: None)
    monkeypatch.setattr("makker.update_check.notify_at_launch", lambda: None)

    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
    try:
        code = run_cmd.dispatch(run_cmd.build_parser().parse_args(["--sim", "jutuldarcy"]))
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)

    assert host.closed
    assert code == 1


def test_a_turn_with_no_reply_says_so_on_stderr(capsys) -> None:
    """Headless output stays the answer alone; a turn without one says so aside."""
    from langchain_core.messages import AIMessage, HumanMessage

    from makker.trace.schema import NO_REPLY_NOTE

    go = HumanMessage(content="go")
    run_cmd._print_final_message([go, AIMessage(content="the answer")])
    run_cmd._print_final_message([go, AIMessage(content="")])
    out, err = capsys.readouterr()
    assert out == "the answer\n"
    assert err == NO_REPLY_NOTE + "\n"


async def test_a_headless_turn_is_driven_by_the_host(monkeypatch, tmp_path, capsys) -> None:
    """What the host does around a turn holds for ``makker run`` too: the agent
    hears of a job that ended, and the host knows a turn runs, so a Julia that
    starts in it does not have the agent rebuilt under the turn."""
    from makker.agent import builder as builder_mod
    from makker.agent.turns import TurnRunner
    from makker.lab.fakes import make_scripted_model, scripted_final
    from makker.session_host import SessionHost
    from makker.session_julia import CALL_WAITS, COMPILING
    from makker.trace.schema import MESSAGE_USER

    real, model = (
        builder_mod.build_agent,
        make_scripted_model([scripted_final("the answer"), scripted_final("another")]),
    )
    monkeypatch.setattr(
        builder_mod, "build_agent", lambda session, **kw: real(session, **{**kw, "model": model})
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    host = await SessionHost.start(
        workspace=workspace,
        state_root=tmp_path / "state",
        surface="cli",
        approval_mode="auto",
        mcp=False,
    )
    try:
        jobs = host.session.jobs
        job = jobs.start(f'"{sys.executable}" -c "print(1)"')
        await jobs.wait([job.id], 20.0)
        run, busy = TurnRunner._run, []

        async def watched(self, *args, **kwargs):
            busy.append(host.busy)
            return await run(self, *args, **kwargs)

        monkeypatch.setattr(TurnRunner, "_run", watched)
        # Packages compile first: the terminal is told, in its own words.
        compiling = COMPILING.format("Fimbul") + CALL_WAITS
        monkeypatch.setattr(host.session, "julia", SimpleNamespace(waits_for=lambda: compiling))
        monkeypatch.setattr(host, "warmup_task", asyncio.get_running_loop().create_future())
        assert await run_cmd._headless_turn(host, "go") == 0
        # Nothing is compiled behind a session whose plugins bring no Julia
        # packages: Julia is made at a first call, if the turn makes one.
        monkeypatch.setattr(host, "warmup_task", None)
        assert await run_cmd._headless_turn(host, "again") == 0
        monkeypatch.undo()
        said = [event.payload for event in host.session.trace.events_of(MESSAGE_USER)]
    finally:
        await host.aclose()

    out, err = capsys.readouterr()
    assert err.count(f"note: {COMPILING.format('Fimbul')}\n") == 1
    assert out == "the answer\nanother\n"
    assert busy == [True, True]
    assert [message.get("note", False) for message in said] == [True, False, False]
    assert (
        said[0]["content"].startswith("[harness] Jobs that ended") and job.id in said[0]["content"]
    )


async def test_a_headless_turn_that_fails_says_why_in_a_line(capsys) -> None:
    async def refused(_factory):
        raise RuntimeError("Error code: 401 - Incorrect API key provided")

    session = SimpleNamespace(session_id="s1", adopt_title=lambda _: None)
    host = SimpleNamespace(session=session, warmup_task=None, drive_turn=refused, runner=None)
    assert await run_cmd._headless_turn(host, "go") == 1
    _out, err = capsys.readouterr()
    assert err == "error: Error code: 401 - Incorrect API key provided\n\n[session s1]\n"
