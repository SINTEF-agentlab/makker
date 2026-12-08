"""procgroup: a process and what it starts, ended as one, on every platform."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from makker.procgroup import Tree, spawn_kwargs

# Beats a file ten times a second for a minute.
_CHILD = """
import sys, time
for _ in range(600):
    open(sys.argv[1], "w").write("x")
    time.sleep(0.1)
"""

# Starts the child, then leaves it running. On Windows the child is detached from
# its parent, so that only the job, not the parent links `taskkill /T` follows,
# still holds it.
_PARENT = """
import subprocess, sys
child, beat = sys.argv[1:3]
flags = getattr(subprocess, "DETACHED_PROCESS", 0)
subprocess.Popen([sys.executable, child, beat], creationflags=flags,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
"""


def _start_parent(tmp_path: Path, beat: Path) -> subprocess.Popen:
    child = tmp_path / "child.py"
    child.write_text(_CHILD, encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, "-c", _PARENT, str(child), str(beat)],
        stdin=subprocess.DEVNULL,
        **spawn_kwargs(window=False),
    )


def _beating(beat: Path) -> bool:
    if not beat.exists():
        return False
    last = beat.stat().st_mtime_ns
    time.sleep(0.5)
    return beat.stat().st_mtime_ns != last


def _wait_for(check, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return False


def test_what_a_process_left_running_counts_and_ends_with_it(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    head = _start_parent(tmp_path, beat)
    tree = Tree(head.pid)
    try:
        head.wait(15)
        assert _wait_for(beat.exists), "the background program never started"
        assert tree.left(), "the tree's head ended, but what it started still runs"
        tree.kill()
        assert _wait_for(lambda: not tree.left()), "something of the tree still runs"
        assert not _beating(beat), "the background program ran on after the kill"
    finally:
        tree.kill()
        tree.close()


def test_a_tree_that_ended_by_itself_has_nothing_left() -> None:
    head = subprocess.Popen(
        [sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL, **spawn_kwargs(window=False)
    )
    tree = Tree(head.pid)
    try:
        head.wait(15)
        assert _wait_for(lambda: not tree.left())
        tree.kill()  # nothing to end, and no error
    finally:
        tree.close()


def test_closing_the_tree_ends_what_is_left_of_it_on_windows(tmp_path: Path) -> None:
    """The job is made to end its processes when its owner lets go of it, so a
    crashed owner leaves nothing behind. POSIX has no such tie: nothing changes."""
    if sys.platform != "win32":
        return
    beat = tmp_path / "beat"
    head = _start_parent(tmp_path, beat)
    tree = Tree(head.pid)
    head.wait(15)
    assert _wait_for(beat.exists)
    tree.close()
    assert _wait_for(lambda: not _beating(beat)), "closing the job left the program running"
