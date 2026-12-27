"""Tests for how much of the machine Makker's processes may use."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from makker.julia import machine

GIB = 2**30


@pytest.fixture
def node(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A 64-core machine with 256 GiB, whose control groups are in the folder given."""
    monkeypatch.setattr(machine.os, "sched_getaffinity", lambda _: range(64), raising=False)
    monkeypatch.setattr(machine, "_installed_memory", lambda: 256 * GIB)
    monkeypatch.setattr(machine, "_OWN_GROUPS", tmp_path / "own")
    monkeypatch.setattr(machine, "_GROUPS", tmp_path / "cgroup")
    for name in list(os.environ):
        if name.startswith("SLURM_"):
            monkeypatch.delenv(name)
    return tmp_path


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_the_whole_machine_where_nothing_limits_it(node: Path) -> None:
    assert (machine.cpus(), machine.memory()) == (64, 256 * GIB)
    _write(node / "own", "0::/user.slice\n")
    _write(node / "cgroup" / "user.slice" / "cpu.max", "max 100000\n")
    _write(node / "cgroup" / "user.slice" / "memory.max", "max\n")
    assert (machine.cpus(), machine.memory()) == (64, 256 * GIB)


def test_the_share_slurm_gives_a_job(node: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SLURM_CPUS_ON_NODE", "8")
    monkeypatch.setenv("SLURM_MEM_PER_CPU", "2048")
    assert (machine.cpus(), machine.memory()) == (8, 16 * GIB)
    monkeypatch.setenv("SLURM_MEM_PER_NODE", "4096")
    assert machine.memory() == 4 * GIB
    monkeypatch.setattr(machine.os, "sched_getaffinity", lambda _: range(2), raising=False)
    assert machine.cpus() == 2


def test_the_limits_of_a_container_and_of_the_groups_around_it(node: Path) -> None:
    _write(node / "own", "0::/box/inner\n")
    _write(node / "cgroup" / "box" / "cpu.max", "250000 100000\n")
    _write(node / "cgroup" / "box" / "memory.max", str(8 * GIB))
    _write(node / "cgroup" / "box" / "inner" / "memory.max", "max\n")
    assert (machine.cpus(), machine.memory()) == (3, 8 * GIB)
    # Version 1, where each controller has a tree of its own.
    _write(node / "own", "4:cpu,cpuacct:/\n3:memory:/slurm/job_7\n0::/\n")
    _write(node / "cgroup" / "memory" / "memory.limit_in_bytes", "9223372036854771712")
    _write(node / "cgroup" / "memory" / "slurm" / "job_7" / "memory.limit_in_bytes", str(6 * GIB))
    assert (machine.cpus(), machine.memory()) == (64, 6 * GIB)


def test_the_real_machine_reports_a_plausible_amount_of_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    total = machine._installed_memory()
    assert total is not None and total > GIB

    # A machine that cannot be read must cost the ceiling, never the build.
    monkeypatch.delattr(machine.psutil, "virtual_memory")
    assert machine._installed_memory() is None
