"""Tests for the precompile ceiling.

What this guards is a failure with no error attached: a machine that runs out of
memory while precompiling dies with a native fault, and every one of these tests
exists because the count that caused it came from Julia's core-based default.
"""

from __future__ import annotations

import pytest

from makker.julia import precompile


def test_the_ceiling_is_judged_by_memory_not_by_cores(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(precompile.machine, "memory", lambda: 16 * 2**30)
    monkeypatch.setattr(precompile.machine, "cpus", lambda: 64)
    monkeypatch.setattr(precompile.os, "name", "posix")

    # 16 GiB at 4 GiB a worker, not the 16 a 64-core machine would otherwise get.
    assert precompile.precompile_task_limit() == 4


def test_the_ceiling_never_raises_julias_own_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ceiling, not a setting: memory to spare must not add parallelism."""
    monkeypatch.setattr(precompile.machine, "memory", lambda: 512 * 2**30)
    monkeypatch.setattr(precompile.machine, "cpus", lambda: 4)
    monkeypatch.setattr(precompile.os, "name", "posix")

    assert precompile.precompile_task_limit() == 5  # Julia's own CPU_THREADS + 1


def test_windows_counts_the_way_windows_julia_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(precompile.machine, "memory", lambda: 512 * 2**30)
    monkeypatch.setattr(precompile.machine, "cpus", lambda: 8)
    monkeypatch.setattr(precompile.os, "name", "nt")

    assert precompile.precompile_task_limit() == 5  # CPU_THREADS/2 + 1


def test_a_machine_too_small_for_one_worker_still_gets_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(precompile.machine, "memory", lambda: 2 * 2**30)

    assert precompile.precompile_task_limit() == 1


def test_without_a_memory_reading_julias_default_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guessing at the count blind would be worse than Julia's own guess."""
    monkeypatch.setattr(precompile.machine, "memory", lambda: None)
    monkeypatch.delenv(precompile.PRECOMPILE_TASKS_ENV_VAR, raising=False)

    assert precompile.precompile_task_limit() is None
    assert precompile.PRECOMPILE_TASKS_ENV_VAR not in precompile.julia_environment()


def test_the_ceiling_travels_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """It has to be inherited, not passed: the process it matters most for is the
    one PackageCompiler launches from inside ``create_sysimage``."""
    monkeypatch.setattr(precompile.machine, "memory", lambda: 8 * 2**30)
    # Pinned, or the ceiling on a one-core runner is Julia's default, not memory's.
    monkeypatch.setattr(precompile.machine, "cpus", lambda: 8)
    monkeypatch.setattr(precompile.os, "name", "posix")
    monkeypatch.delenv(precompile.PRECOMPILE_TASKS_ENV_VAR, raising=False)

    assert precompile.julia_environment()[precompile.PRECOMPILE_TASKS_ENV_VAR] == "2"


def test_an_operator_who_set_the_variable_keeps_their_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A default for machines nobody tuned, not a policy over one who did."""
    monkeypatch.setattr(precompile.machine, "memory", lambda: 8 * 2**30)
    monkeypatch.setenv(precompile.PRECOMPILE_TASKS_ENV_VAR, "1")
    monkeypatch.setenv(precompile.CACHE_FILES_ENV_VAR, "4")
    monkeypatch.setenv(precompile.CPU_THREADS_ENV_VAR, "2")
    monkeypatch.setenv(precompile.COMPUTE_THREADS_ENV_VAR, "3")
    monkeypatch.setenv(precompile.OPENMP_THREADS_ENV_VAR, "3")

    assert precompile.julia_defaults() == {}
    assert precompile.julia_environment()[precompile.PRECOMPILE_TASKS_ENV_VAR] == "1"


def test_room_for_the_caches_of_many_environments(monkeypatch: pytest.MonkeyPatch) -> None:
    """Julia keeps 10 of a package's caches; Makker's environments each have theirs."""
    monkeypatch.delenv(precompile.CACHE_FILES_ENV_VAR, raising=False)

    assert int(precompile.julia_defaults()[precompile.CACHE_FILES_ENV_VAR]) > 10


def test_the_warm_up_packages_know_the_threads_of_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Julia compiles packages on one thread, so they cannot ask it."""
    monkeypatch.delenv(precompile.COMPUTE_THREADS_ENV_VAR, raising=False)
    monkeypatch.setenv("MAKKER_JULIA_THREADS", "6")

    assert precompile.julia_environment()[precompile.COMPUTE_THREADS_ENV_VAR] == "6"


def test_julia_is_told_of_a_share_of_the_machine_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(precompile.CPU_THREADS_ENV_VAR, raising=False)
    monkeypatch.setattr(precompile.os, "cpu_count", lambda: 64)
    monkeypatch.setattr(precompile.machine, "cpus", lambda: 4)
    assert precompile.julia_defaults()[precompile.CPU_THREADS_ENV_VAR] == "4"
    monkeypatch.setattr(precompile.machine, "cpus", lambda: 64)
    assert precompile.CPU_THREADS_ENV_VAR not in precompile.julia_defaults()
