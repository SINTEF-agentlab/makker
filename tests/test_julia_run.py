"""Tests for the one-shot Julia runner and the cached version probe."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from makker.julia import requirements, run
from makker.julia.run import JuliaRunError, failure, run_julia

# A stand-in for a long Julia step: writes its pid where it is told, then sleeps.
# Deaf to being asked to end, as a Julia that is asked while it compiles can be.
_SLEEP_CODE = (
    "import os, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    'open(sys.argv[1], "w").write(str(os.getpid())); time.sleep(30)'
)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], dict]]:
    """Julia at /opt/julia that records each call and prints a version."""

    seen: list[tuple[list[str], dict]] = []

    def fake_run(argv, **kwargs):
        seen.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "julia version 1.12.6-beta1\n", "")

    monkeypatch.setattr(run.shutil, "which", lambda name: f"/opt/{name}")
    monkeypatch.setattr("makker.julia.run._run", fake_run)
    monkeypatch.setattr(run, "should_wrap_xvfb", lambda: True)
    return seen


def test_runs_the_resolved_julia_non_interactively(calls, tmp_path: Path) -> None:
    run_julia("-e", "1", project=tmp_path)
    [(argv, kwargs)] = calls
    # Captured output is read as text, so without colour codes in it.
    expected = ["/opt/julia", f"--project={tmp_path}", "--startup-file=no", "--color=no"]
    assert argv == [*expected, "-e", "1"]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["capture_output"] is True
    # Julia's output is UTF-8 on every system, not the locale's code page.
    assert (kwargs["encoding"], kwargs["errors"]) == ("utf-8", "replace")
    # Streamed to the terminal, it keeps them.
    run_julia("-e", "1", capture=False)
    assert "--color=no" not in calls[1][0]


def test_only_a_display_run_is_wrapped_in_xvfb(calls) -> None:
    run_julia("-e", "1", display=True)
    assert calls[0][0][:2] == ["xvfb-run", "-a"]
    assert calls[0][0][4] == "/opt/julia"


def test_a_timeout_becomes_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def stalled(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(run.shutil, "which", lambda name: "/opt/julia")
    monkeypatch.setattr("makker.julia.run._run", stalled)
    with pytest.raises(JuliaRunError, match="Julia timed out after 30 seconds"):
        run_julia("--version", timeout=30)


def test_julia_missing_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run.shutil, "which", lambda name: None)
    with pytest.raises(JuliaRunError, match="not on PATH"):
        run_julia("--version")


def test_failure_names_how_julia_ended_and_ends_with_its_output() -> None:
    lines = "".join(f"line {i}\n" for i in range(20))
    captured = subprocess.CompletedProcess([], 1, lines, "ERROR: boom\n")
    assert failure(captured, "Updating the env") == (
        "Updating the env failed (exit code 1):\n"
        + "".join(f"line {i}\n" for i in range(9, 20))
        + "ERROR: boom"
    )
    streamed = subprocess.CompletedProcess([], 1)
    assert failure(streamed) == "Julia failed (exit code 1); see output above"


def test_julia_version_is_asked_once_per_process(calls) -> None:
    first = requirements.check_julia()
    assert requirements.check_julia() is first
    assert first.version == (1, 12, 6)
    # The suffix stays: a system image is tied to the exact build.
    assert first.version_str == "1.12.6-beta1"
    assert len(calls) == 1

    requirements.check_julia.cache_clear()
    requirements.check_julia()
    assert len(calls) == 2


_SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def test_a_run_gives_what_the_process_wrote_and_how_it_ended() -> None:
    done = run._run(
        [sys.executable, "-c", "import sys; print('out'); sys.exit(3)"],
        capture_output=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
    )
    assert (done.returncode, done.stdout.strip(), done.stderr) == (3, "out", "")
    assert not run._running


def test_a_run_past_its_time_is_ended() -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        run._run(_SLEEP, capture_output=True, timeout=0.3, stdin=subprocess.DEVNULL)
    assert not run._running


def test_a_process_told_to_leave_ends_its_runs() -> None:
    """The thread that waits for a run comes back at once, not when the run is through."""
    result: list[subprocess.CompletedProcess[str]] = []
    waiting = threading.Thread(
        target=lambda: result.append(
            run._run(_SLEEP, capture_output=True, timeout=None, stdin=subprocess.DEVNULL)
        )
    )
    waiting.start()
    deadline = time.monotonic() + 10
    while not run._running and time.monotonic() < deadline:
        time.sleep(0.02)
    run.stop_running()
    waiting.join(10)
    assert not waiting.is_alive() and result[0].returncode != 0
    assert not run._running


@pytest.mark.skipif(sys.platform == "win32", reason="a wrapper script and process groups")
def test_a_run_behind_a_wrapper_is_ended_with_what_the_wrapper_started(tmp_path: Path) -> None:
    """A step run under a display wrapper is a shell that starts Julia: ending
    the shell alone leaves Julia running, and the thread waiting on its output."""
    child = tmp_path / "child.pid"
    wrapper = tmp_path / "wrapper.sh"
    # As the wrapper does it: the command in the foreground, not exec'd.
    wrapper.write_text(f"#!/bin/sh\n{sys.executable} -c '{_SLEEP_CODE}' {child}\nexit $?\n")
    wrapper.chmod(0o755)
    done = threading.Event()

    def wait() -> None:
        run._run([str(wrapper)], capture_output=True, timeout=None, stdin=subprocess.DEVNULL)
        done.set()

    threading.Thread(target=wait, daemon=True).start()
    deadline = time.monotonic() + 10
    while not child.is_file() and time.monotonic() < deadline:
        time.sleep(0.02)
    pid = int(child.read_text())
    run.stop_running()
    assert done.wait(3)

    def gone() -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    deadline = time.monotonic() + 3
    while not gone() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert gone()
