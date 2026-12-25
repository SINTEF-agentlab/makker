"""Tests for the user-global config (state-home root config.toml)."""

from __future__ import annotations

from pathlib import Path

import pytest

from makker.paths import user_config_path
from makker.user_config import (
    UserConfig,
    load_user_config,
    set_program,
    update_user_config,
    write_user_config,
)

# The autouse ``_reset_workspace_overrides`` fixture points state_home at a
# fresh tmp dir per test, so ``user_config_path()`` is isolated here.


def test_load_user_config_missing_returns_empty() -> None:
    assert load_user_config() == UserConfig()


def test_user_config_round_trip() -> None:
    path = write_user_config(UserConfig(model="anthropic:claude-sonnet-4-6"))
    assert path == user_config_path()
    assert path.read_text(encoding="utf-8") == 'model = "anthropic:claude-sonnet-4-6"\n'
    assert load_user_config().model == "anthropic:claude-sonnet-4-6"


def test_write_empty_user_config_writes_empty_file() -> None:
    path = write_user_config(UserConfig())
    assert path.read_text(encoding="utf-8") == ""
    assert load_user_config() == UserConfig()


def test_user_config_path_under_state_home() -> None:
    # config.toml sits at the root of the Makker home, beside workspaces/.
    from makker.paths import state_home

    assert user_config_path() == state_home() / "config.toml"
    assert isinstance(user_config_path(), Path)


@pytest.mark.parametrize("threads", [6, "auto"])
def test_every_setting_round_trips_and_a_change_keeps_the_rest(threads: int | str) -> None:
    config = UserConfig(
        model="openai:gpt-6",
        compact_at=70,
        approval_mode="workspace",
        julia_threads=threads,
        job_cores=6,
        max_live_sessions=2,
        update_check=False,
        ollama_host="http://gpu:11434",
    )
    write_user_config(config)
    assert load_user_config() == config
    assert update_user_config(compact_at=None).model == "openai:gpt-6"
    assert load_user_config().compact_at is None


def test_two_changes_at_once_both_hold() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from makker.agent.skills import set_skill_enabled
    from makker.model_choices import set_pinned

    names = [f"openai:gpt-{n}" for n in range(20)]
    with ThreadPoolExecutor(8) as pool:
        for name in names:
            pool.submit(set_pinned, name, True)
            pool.submit(set_skill_enabled, name, False)
            pool.submit(update_user_config, model="openai:gpt-6")
    config = load_user_config()
    assert sorted(config.pinned_models) == sorted(config.disabled_skills) == sorted(names)


def test_a_setting_that_makes_no_sense_is_as_unset() -> None:
    user_config_path().parent.mkdir(parents=True, exist_ok=True)
    user_config_path().write_text(
        'approval_mode = "never"\njulia_threads = 0\nmax_live_sessions = true\nupdate_check = 1\n'
    )
    assert load_user_config() == UserConfig()


def test_a_program_is_saved_by_its_path_and_forgotten(tmp_path: Path) -> None:
    program, notes = tmp_path / "flow.exe", tmp_path / "notes.txt"
    program.touch(mode=0o755)
    assert set_program("flow", str(program)) == str(program)
    assert load_user_config().executables == {"flow": str(program)}
    with pytest.raises(ValueError, match="no file"):
        set_program("flow", str(notes))
    set_program("flow", None)
    assert load_user_config().executables == {}
