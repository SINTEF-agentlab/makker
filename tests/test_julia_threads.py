"""Tests for the kernel compute-thread policy."""

from __future__ import annotations

import os
from unittest import mock

import pytest

from makker.julia.threads import (
    HYPRE_THREADS_ENV_VAR,
    THREADS_ENV_VAR,
    blas_thread_env,
    fixed_threads,
    resolve_compute_threads,
    resolve_hypre_threads,
    subagents_at_once,
)


def _with_env(value: str | None):
    env = dict(os.environ)
    env.pop(THREADS_ENV_VAR, None)
    if value is not None:
        env[THREADS_ENV_VAR] = value
    return mock.patch.dict(os.environ, env, clear=True)


def _physical(n: int):
    return mock.patch("makker.julia.threads._physical_cores", return_value=n)


def test_default_is_physical_cores_minus_one():
    with _with_env(None), _physical(6):
        assert resolve_compute_threads() == 5


def test_default_counts_the_cores_makker_may_use():
    with _with_env(None), mock.patch("makker.julia.machine.cpus", return_value=1):
        assert resolve_compute_threads() == resolve_hypre_threads() == 1


def test_default_clamped_to_one_on_single_core():
    with _with_env(None), _physical(1):
        assert resolve_compute_threads() == 1


def test_auto_env_is_logical_cpu_count():
    with _with_env("auto"), mock.patch("makker.julia.machine.cpus", return_value=6):
        assert resolve_compute_threads() == 6


def test_explicit_env_integer_overrides_default():
    with _with_env("3"), _physical(32):
        assert resolve_compute_threads() == 3


def test_unparseable_env_falls_back_to_default():
    with _with_env("lots"), _physical(8):
        assert resolve_compute_threads() == 7


def test_non_positive_clamped_to_one():
    with _with_env("0"):
        assert resolve_compute_threads() == 1


def test_cli_value_takes_precedence_over_env():
    with _with_env("4"), _physical(32):
        assert resolve_compute_threads("2") == 2


def test_cli_auto_overrides_env():
    with _with_env("2"), mock.patch("makker.julia.machine.cpus", return_value=16):
        assert resolve_compute_threads("auto") == 16


def test_blank_cli_defers_to_env():
    with _with_env("5"), _physical(32):
        assert resolve_compute_threads("  ") == 5


def test_the_users_setting_counts_under_the_variable():
    from makker.user_config import update_user_config

    update_user_config(julia_threads=3)
    with _with_env(None), _physical(32):
        assert resolve_compute_threads() == 3
    with _with_env("5"):
        assert resolve_compute_threads() == 5


def test_a_variable_that_names_no_count_fixes_nothing():
    with _with_env("max"):
        assert fixed_threads() is None
        assert fixed_threads("4") == (4, "--threads")
    with _with_env(" AUTO "):
        assert fixed_threads() == ("auto", "MAKKER_JULIA_THREADS")


def test_blas_left_alone_when_single_threaded():
    with _with_env(None):
        assert blas_thread_env(1) == {}


def test_blas_pinned_when_threading():
    env = dict(os.environ)
    env.pop("OPENBLAS_NUM_THREADS", None)
    with mock.patch.dict(os.environ, env, clear=True):
        assert blas_thread_env(8) == {"OPENBLAS_NUM_THREADS": "1"}


def test_blas_respects_user_choice():
    with mock.patch.dict(os.environ, {"OPENBLAS_NUM_THREADS": "4"}):
        assert blas_thread_env(8) == {}


def _without_hypre_env():
    env = dict(os.environ)
    env.pop(HYPRE_THREADS_ENV_VAR, None)
    return mock.patch.dict(os.environ, env, clear=True)


def test_hypre_default_is_physical_minus_one():
    with _without_hypre_env(), _physical(6):
        assert resolve_hypre_threads() == 5


def test_hypre_capped_at_eight():
    with _without_hypre_env(), _physical(32):
        assert resolve_hypre_threads() == 8


def test_hypre_floor_of_one():
    with _without_hypre_env(), _physical(1):
        assert resolve_hypre_threads() == 1


def test_hypre_env_override():
    with mock.patch.dict(os.environ, {HYPRE_THREADS_ENV_VAR: "3"}), _physical(32):
        assert resolve_hypre_threads() == 3


@pytest.mark.parametrize(
    ("cores", "gigabytes", "julias"),
    [(18, 64, 4), (8, 32, 2), (8, 8, 1), (4, 16, 1), (2, 4, 1), (64, 32, 7), (16, None, 4)],
)
def test_as_many_subagents_run_julia_as_the_machine_has_room_for(cores, gigabytes, julias):
    memory = None if gigabytes is None else gigabytes * 1024**3
    known = mock.patch("makker.julia.machine.memory", return_value=memory)
    with _physical(cores), known:
        assert subagents_at_once() == julias
