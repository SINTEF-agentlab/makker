"""Tests for the user-global config (state-home root config.toml). How the file is
changed is in ``test_settings_files.py``."""

from __future__ import annotations

from pathlib import Path

import pytest

from makker.paths import user_config_path
from makker.user_config import UserConfig, load_user_config, set_program, update_user_config


@pytest.mark.parametrize("threads", [6, "auto"])
def test_every_setting_round_trips_and_a_change_keeps_the_rest(threads: int | str) -> None:
    settings = {
        "model": "openai:gpt-6",
        "compact_at": 70,
        "approval_mode": "workspace",
        "julia_threads": threads,
        "job_cores": 6,
        "max_live_sessions": 2,
        "update_check": False,
        "computer_use": True,
        "ollama_host": "http://gpu:11434",
    }
    update_user_config(**settings)
    assert load_user_config() == UserConfig(**settings)
    update_user_config(compact_at=None)
    assert load_user_config() == UserConfig(**settings | {"compact_at": None})


def test_a_setting_that_makes_no_sense_is_as_unset() -> None:
    user_config_path().parent.mkdir(parents=True, exist_ok=True)
    user_config_path().write_text(
        'approval_mode = "never"\njulia_threads = 0\nmax_live_sessions = true\nupdate_check = 1\n'
        'computer_use = "yes"\n'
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
    assert user_config_path().read_text(encoding="utf-8") == ""
