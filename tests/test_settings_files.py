"""Changing a settings file: nothing another writer saved, or a person wrote, is lost."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

from makker import settings_files, trust
from makker.model_choices import remember_model, set_pinned
from makker.model_settings import ModelSettings, save_settings
from makker.paths import state_home, user_config_path
from makker.plugins import listing
from makker.settings_files import SettingsFileError
from makker.user_config import UserConfig, load_user_config
from makker.workspace import load_workspace_config

_BY_HAND = """\
# The group's gateway.
model = "openai:gpt-6"  # the cheap one

[executables]
flow = "~/opm/flow"

[a_later_version]
keeps = true
"""


def test_user_config_missing_or_empty_is_all_defaults() -> None:
    assert user_config_path() == state_home() / "config.toml"
    assert load_user_config() == UserConfig()
    set_pinned("openai:gpt-6", True)
    set_pinned("openai:gpt-6", False)
    assert user_config_path().read_text(encoding="utf-8") == ""
    assert load_user_config() == UserConfig()


def test_a_change_leaves_the_rest_of_the_file_as_it_was_written() -> None:
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_BY_HAND, encoding="utf-8-sig")
    set_pinned("anthropic:claude", True)
    save_settings("ollama:qwen3.8:27b", ModelSettings(context=32_768))

    text = path.read_text(encoding="utf-8")
    for line in _BY_HAND.splitlines():
        assert line in text
    config = load_user_config()
    assert config.model == "openai:gpt-6" and config.pinned_models == ("anthropic:claude",)
    assert config.executables == {"flow": "~/opm/flow"}
    assert config.model_settings == {"ollama:qwen3.8:27b": {"context": 32_768}}
    save_settings("ollama:qwen3.8:27b", ModelSettings())
    assert "model_settings" not in path.read_text(encoding="utf-8")


def test_a_project_config_from_before_the_list_gets_one(tmp_path: Path) -> None:
    path = tmp_path / ".makker" / "config.toml"
    path.parent.mkdir()
    path.write_text('[workspace]\nsimulator = "battmo"\n\n[julia]\nsysimage = true\n', "utf-8")
    remember_model("openai:gpt-6", workspace=tmp_path)
    listing.save_project(tmp_path, ())
    config = load_workspace_config(tmp_path)
    assert (config.plugins, config.plugins_chosen) == ((), True)
    assert config.sysimage is True and config.model == "openai:gpt-6"


def test_changes_made_at_the_same_moment_are_all_kept() -> None:
    def write(who: int) -> None:
        for n in range(10):
            set_pinned(f"p:{who}-{n}", True)
            trust.set_trusted(Path(f"/project-{who}"), f"mcp:{n}", "digest")

    writers = [threading.Thread(target=write, args=(who,)) for who in range(4)]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()
    assert len(load_user_config().pinned_models) == 40
    assert all(trust.is_trusted(Path(f"/project-{w}"), "mcp:9", "digest") for w in range(4))


@pytest.mark.skipif(sys.platform == "win32", reason="no links or modes without rights")
def test_a_linked_file_stays_a_link_and_keeps_its_permissions(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles" / "mcp.json"
    real.parent.mkdir()
    real.write_text('{"note": "mitt oppsett på jobb"}', encoding="utf-8")
    real.chmod(0o600)
    link = tmp_path / "mcp.json"
    link.symlink_to(real)
    with settings_files.change(link) as data:
        data["mcpServers"] = {}
    assert link.is_symlink() and real.stat().st_mode & 0o777 == 0o600
    assert "på jobb" in real.read_text(encoding="utf-8")
    assert json.loads(real.read_text(encoding="utf-8")).keys() == {"note", "mcpServers"}
    assert [p.name for p in real.parent.iterdir()] == ["mcp.json"]


def test_a_user_config_that_does_not_parse_is_named_and_left_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli.main import main

    home = tmp_path / "home"
    home.mkdir()
    path = home / "config.toml"
    path.write_text('model = "openai:gpt-6\n', encoding="utf-8")
    where = ["--state-home", str(home), "--workspace", str(tmp_path)]
    assert main(["mcp", *where, "list"]) != 0
    assert f"error: {path} is not valid TOML" in capsys.readouterr().err
    # The doctor says it as a failed check, and goes on to the others.
    assert main(["doctor", *where]) == 1
    said = capsys.readouterr().out
    assert f"{path} is not valid TOML" in said and "Python" in said

    with pytest.raises(SettingsFileError):
        set_pinned("openai:gpt-6", True)
    assert path.read_text(encoding="utf-8") == 'model = "openai:gpt-6\n'
