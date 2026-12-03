"""Plugins as folders: an agent plugin loads as it is, plugin.toml adds the rest."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import mcp_fixture_server
from makker.mcp_servers import (
    CONNECTED,
    NOT_TRUSTED,
    ORIGIN_PLUGIN,
    ORIGIN_PROJECT,
    expand,
    held_back,
    load_servers,
    trust_server,
)
from makker.plugins import folder as plugin_folder
from makker.workspace import WorkspaceConfig, write_workspace_config

FIXTURE = Path(mcp_fixture_server.__file__)


def _skill(root: Path, name: str) -> None:
    (root / "skills" / name).mkdir(parents=True)
    (root / "skills" / name / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: What {name} is for.\n---\n\nBody.\n", encoding="utf-8"
    )


def _plugin(root: Path, name: str = "viewer") -> Path:
    """A folder laid out as a plugin for another agent, with nothing of Makker's in it."""
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps(
            {
                "name": name,
                "version": "0.2.0",
                "description": "Pictures of simulation results.",
                "mcpServers": {name: {"command": "${CLAUDE_PLUGIN_ROOT}/bin/run-server"}},
            }
        ),
        encoding="utf-8",
    )
    _skill(root, "pictures")
    (root / "hooks").mkdir()
    return root


def _flow_plugin(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "plugin.toml").write_text(
        """
name = "flowsim"
title = "Flow"
description = "Runs the Flow simulator."
hints = "Start a run as a job."
example_prompts = ["Run the first case"]
plugins = ["viewer"]

[[executable]]
name = "flowsim-binary"
env = "FLOWSIM"
hint = "install it from flow.example"

[[executable]]
name = "mpirun-not-here"
optional = true

[python]
packages = ["resdata", "matplotlib"]

[julia]
packages = ["JutulDarcy"]
""",
        encoding="utf-8",
    )
    _skill(root, "running-flow")
    return root


def test_a_plugin_made_for_another_agent_loads_as_it_is(tmp_path: Path) -> None:
    folder = plugin_folder.read_folder(_plugin(tmp_path / "viewer"))
    assert (folder.name, folder.version) == ("viewer", "0.2.0")
    assert folder.description == "Pictures of simulation results."
    assert folder.skill_dirs == (tmp_path / "viewer" / "skills",)
    assert folder.unused == ("hooks",) and folder.problems == ()

    # Its server finds its own folder through the variable the plugin wrote.
    [entry] = plugin_folder.server_entries(folder, tmp_path)
    assert expand(entry, tmp_path)["command"] == f"{tmp_path / 'viewer'}/bin/run-server"

    layer = plugin_folder.plugin(folder, [])
    assert layer.name == "plugin:viewer"
    assert layer.skill_dirs == ((str(tmp_path / "viewer" / "skills"), "viewer"),)
    assert layer.prompt_fragment == "## viewer\n\nPictures of simulation results."


def test_servers_come_from_the_mcp_file_and_from_files_the_plugin_names(tmp_path: Path) -> None:
    root = tmp_path / "p"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".mcp.json").write_text('{"mcpServers": {"a": {"command": "a"}}}', encoding="utf-8")
    (root / "more.json").write_text('{"b": {"url": "https://b.example/mcp"}}', encoding="utf-8")
    (root / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "p", "mcpServers": ["./more.json", {"c": {"command": "c"}}]}', encoding="utf-8"
    )
    assert sorted(plugin_folder.read_folder(root).servers) == ["a", "b", "c"]


def test_a_folder_with_nothing_in_it_is_no_plugin(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    with pytest.raises(plugin_folder.PluginError, match="is not a plugin"):
        plugin_folder.read_folder(tmp_path / "empty")
    with pytest.raises(plugin_folder.PluginError, match="no such folder"):
        plugin_folder.read_folder(tmp_path / "nowhere")


def test_the_manifest_adds_what_makker_has_beyond_a_plugin(tmp_path: Path, monkeypatch) -> None:
    folder = plugin_folder.read_folder(_flow_plugin(tmp_path / "flowsim"))
    assert (folder.name, folder.label) == ("flowsim", "Flow")
    assert folder.brings == ("viewer",) and folder.example_prompts == ("Run the first case",)
    assert folder.python_packages == ("resdata", "matplotlib")

    needs = {need.what: need for need in plugin_folder.requirements(folder, tmp_path)}
    assert not needs["`flowsim-binary`"].ready
    assert needs["`flowsim-binary`"].detail == "install it from flow.example"
    assert needs["`mpirun-not-here`"].optional
    assert needs["Python package resdata"].detail == (
        "`%pip install resdata` in the Python REPL installs it"
    )
    assert not needs["Julia package JutulDarcy"].ready

    # Found through its variable, through the project's setting, and once installed.
    binary = tmp_path / "bin" / "flow"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("FLOWSIM", str(binary))
    assert plugin_folder.requirements(folder, tmp_path)[0].detail == str(binary)
    monkeypatch.delenv("FLOWSIM")
    configured = plugin_folder.requirements(folder, tmp_path, {"flowsim-binary": str(binary)})
    assert configured[0].ready
    site = tmp_path / ".makker" / "python-env" / "lib" / "python3.12" / "site-packages"
    (site / "resdata-7.0.2.dist-info").mkdir(parents=True)
    (tmp_path / ".makker" / "julia-env").mkdir()
    (tmp_path / ".makker" / "julia-env" / "Project.toml").write_text(
        '[deps]\nJutulDarcy = "82210473-ab04-4dce-b31b-11573c4f8e0a"\n', encoding="utf-8"
    )
    needs = {need.what: need for need in plugin_folder.requirements(folder, tmp_path, {})}
    assert needs["Python package resdata"].ready and needs["Julia package JutulDarcy"].ready
    assert not needs["Python package matplotlib"].ready

    section = plugin_folder.prompt_fragment(folder, list(needs.values()))
    assert section.startswith("## Flow\n\nRuns the Flow simulator.\n\nStart a run as a job.")
    assert "- `flowsim-binary`: missing (install it from flow.example)" in section
    assert "- `mpirun-not-here`: not there (optional)" in section
    assert "- Python package resdata: ready" in section


def test_plugins_are_found_by_name_or_path_and_bring_others_along(tmp_path: Path) -> None:
    ws = tmp_path / "project"
    _flow_plugin(plugin_folder.user_plugins_dir() / "flowsim")
    _plugin(tmp_path / "elsewhere" / "viewer")

    # `viewer` is not installed anywhere by name, so what flowsim brings is missing.
    loaded = plugin_folder.load(["jutuldarcy", "flowsim", "nothing"], ws, skip=["jutuldarcy"])
    assert [f.name for f in loaded.folders] == ["flowsim"]
    assert loaded.problems == (
        "there is no plugin named `nothing`",
        "there is no plugin named `viewer`",
    )

    # Named by its path it loads, once, and the name it then has is not asked for again.
    loaded = plugin_folder.load([str(tmp_path / "elsewhere" / "viewer"), "flowsim"], ws)
    assert [(f.name, f.origin) for f in loaded.folders] == [("viewer", "path"), ("flowsim", "user")]
    assert loaded.problems == ()

    # A folder in the project wins over the user's of the same name.
    _flow_plugin(plugin_folder.project_plugins_dir(ws) / "flowsim")
    assert plugin_folder.find("flowsim", ws).origin == "project"
    assert {"flowsim", "opm"} <= set(plugin_folder.available(ws))  # with the ones Makker ships


def test_a_projects_plugin_servers_are_listed_and_ask_before_they_start(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "project"
    ws.mkdir()
    _plugin(plugin_folder.user_plugins_dir() / "mine", "mine")
    _plugin(tmp_path / "cloned" / "theirs", "theirs")
    write_workspace_config(
        WorkspaceConfig(plugins=("mine", str(tmp_path / "cloned" / "theirs"))), workspace=ws
    )
    entries = {entry.name: entry for entry in load_servers(ws)}
    # The user put `mine` in their own folder. `theirs` is only named by the project.
    assert (entries["mine"].origin, entries["mine"].trusted) == (ORIGIN_PLUGIN, True)
    assert (entries["theirs"].origin, entries["theirs"].trusted) == (ORIGIN_PROJECT, False)
    assert held_back(entries["theirs"]).state == NOT_TRUSTED
    trust_server(ws, entries["theirs"])
    assert {e.name: e.trusted for e in load_servers(ws)} == {"mine": True, "theirs": True}
    assert load_servers(ws, project=False) == []


async def test_a_session_gets_its_projects_plugins(tmp_path: Path) -> None:
    """The folder's server starts with the session, and its skills and prompt section
    are layers of the agent."""
    from contextlib import AsyncExitStack

    from makker.session_host import _begin_mcp

    root = _flow_plugin(plugin_folder.user_plugins_dir() / "flowsim")
    (root / ".mcp.json").write_text(
        json.dumps({"fixture": {"command": sys.executable, "args": [str(FIXTURE)]}}),
        encoding="utf-8",
    )
    (root / "plugin.toml").write_text('name = "flowsim"\nhints = "x"\n', encoding="utf-8")
    write_workspace_config(WorkspaceConfig(plugins=("flowsim",)), workspace=tmp_path)
    async with AsyncExitStack() as stack:
        hub, _ = await _begin_mcp(stack, tmp_path, tmp_path / "session", ())
        [status] = await hub.ready()
        assert (status.name, status.state, status.origin) == ("fixture", CONNECTED, "plugin")


def test_makker_plugins_adds_lists_and_removes(tmp_path: Path, capsys) -> None:
    from makker.interfaces.cli.main import main
    from makker.workspace import load_workspace_config

    def makker(*args: str) -> tuple[int, str]:
        code = main(["plugins", *args, "--workspace", str(tmp_path)])
        return code, capsys.readouterr().out

    plugin = _plugin(tmp_path / "plugins" / "viewer")
    assert makker()[1].startswith("This project has no plugins yet.")
    assert makker("add", "jutuldarcy") == (0, "Added jutuldarcy.\n")
    code, out = makker("add", "opm")
    assert code == 0 and out.startswith("Added opm: Run the OPM Flow reservoir simulator")
    assert makker("add", str(plugin))[0] == 0
    assert makker("add", "nothing") == (2, "error: there is no plugin named `nothing`.\n")

    config = load_workspace_config(tmp_path)
    assert config.simulator == "jutuldarcy" and len(config.plugins) == 3
    # Adding the folder was the user's yes to the server it starts.
    assert {e.name: e.trusted for e in load_servers(tmp_path)} == {"viewer": True}

    flow = tmp_path / "flow"
    flow.write_text("#!/bin/sh\n", encoding="utf-8")
    flow.chmod(0o755)
    assert makker("set", "flow", str(flow)) == (0, f"flow: {flow.resolve()}\n")
    listing = makker()[1]
    assert "jutuldarcy  JutulDarcy  [simulator]" in listing
    assert f"`flow`: ready ({flow.resolve()})" in listing
    assert "MCP server viewer" in listing and "not used by Makker: hooks" in listing

    assert makker("remove", "opm") == (0, "Removed opm.\n")
    assert makker("remove", str(plugin)) == (0, "Removed " + str(plugin) + ".\n")
    assert load_workspace_config(tmp_path).plugins == ("jutuldarcy",)
