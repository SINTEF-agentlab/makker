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


def test_a_plugin_in_the_standard_layout_loads_as_it_is(tmp_path: Path) -> None:
    # The Agent Plugins layout: plugin.json and mcp.json at the root, and each
    # client's own parts in a folder named after its domain.
    root = tmp_path / "viewer"
    _skill(root, "pictures")
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "viewer",
                "version": "1.0.0",
                "description": "Pictures of simulation results.",
                "extensions": {"com.example.client": {"hooks": True}},
            }
        ),
        encoding="utf-8",
    )
    server = {"type": "stdio", "command": "./bin/run-server", "args": ["--data", "${PLUGIN_DATA}"]}
    (root / "mcp.json").write_text(json.dumps({"mcpServers": {"viewer": server}}), encoding="utf-8")
    (root / "com.example.client" / "hooks").mkdir(parents=True)

    folder = plugin_folder.read_folder(root)
    assert (folder.name, folder.version) == ("viewer", "1.0.0")
    assert folder.description == "Pictures of simulation results."
    assert folder.skill_dirs == (root / "skills",)
    assert folder.unused == ("com.example.client",) and folder.problems == ()

    # Its data folder is there before the server starts, and is not the plugin's own.
    [entry] = plugin_folder.server_entries(folder, tmp_path)
    data = Path(expand(entry, tmp_path)["args"][1])
    assert data.is_dir() and root not in data.parents
    assert entry.variables["PLUGIN_ROOT"] == str(root)


def test_a_folder_with_both_layouts_is_one_plugin(tmp_path: Path) -> None:
    root = _plugin(tmp_path / "viewer")
    (root / "plugin.json").write_text(json.dumps({"name": "viewer", "version": "0.3.0"}))
    (root / "mcp.json").write_text(json.dumps({"mcpServers": {"viewer": {"command": "./run"}}}))
    folder = plugin_folder.read_folder(root)
    # The standard's manifest and server file win over the other layout's.
    assert folder.version == "0.3.0" and folder.servers == {"viewer": {"command": "./run"}}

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


# ---- several simulators in one Julia environment ------------------------------


def _env_with(ws: Path, project: str) -> Path:
    from makker.workspace import workspace_julia_env

    env = workspace_julia_env(ws)
    env.mkdir(parents=True)
    (env / "Project.toml").write_text(project, encoding="utf-8")
    return env


def _second_simulator(tmp_path: Path):
    from makker.plugins.base import Plugin

    module = tmp_path / "second"
    (module / "julia_env" / "MakkerSecond").mkdir(parents=True)
    (module / "julia_env" / "Project.toml").write_text(
        '[deps]\nSecond = "11111111-1111-1111-1111-111111111111"\n'
        'Jutul = "2b460a1a-8a2b-45b2-b125-b5c536396eb9"\n'
        'MakkerSecond = "22222222-2222-2222-2222-222222222222"\n\n'
        '[compat]\nSecond = "0.5"\nJutul = "0.4"\n\n'
        '[sources]\nMakkerSecond = {path = "MakkerSecond"}\n',
        encoding="utf-8",
    )
    return Plugin(
        name="second",
        display_name="Second",
        module_dir=module,
        package_imports=("Second",),
        primary_package="Second",
        domain_hints="Second solves the other half.",
        warm_package="MakkerSecond",
    )


def test_a_second_simulator_joins_the_environment_when_it_fits(tmp_path: Path, monkeypatch) -> None:
    import tomllib

    from makker.plugins.base import simulator_layer
    from makker.simulators import env_setup

    ws = tmp_path / "ws"
    first = '[deps]\nJutul = "2b460a1a-8a2b-45b2-b125-b5c536396eb9"\n\n[compat]\nJutul = "0.5.9"\n'
    env = _env_with(ws, first)
    other = _second_simulator(tmp_path)
    ran: list[list[str]] = []
    monkeypatch.setattr(env_setup, "_run_pkg", lambda project, cmds, **kw: ran.append(cmds))

    assert env_setup.add_simulator_to_env(other, ws, env) is None
    project = tomllib.loads((env / "Project.toml").read_text(encoding="utf-8"))
    assert set(project["deps"]) == {"Jutul", "Second", "MakkerSecond"}
    # Its own floor comes along; a bound the project already had is kept.
    assert project["compat"] == {"Jutul": "0.5.9", "Second": "0.5"}
    assert project["sources"] == {"MakkerSecond": {"path": "MakkerSecond"}}
    assert (env / "MakkerSecond").is_dir()
    # Resolved with what is installed held where it is, never updated.
    [cmds] = ran
    assert any("Pkg.resolve()" in cmd for cmd in cmds) and not any("update" in c for c in cmds)

    # Once in, the next launch has nothing to do.
    assert env_setup.add_simulator_to_env(other, ws, env) is None and len(ran) == 1

    layer = simulator_layer(other)
    assert layer.warm_packages == ("MakkerSecond",)
    assert layer.skill_dirs == ((str(other.skills_dir), "Second"),)
    assert layer.prompt_fragment.startswith("## Second\n\nSecond (Second) is installed in the same")
    assert layer.prompt_fragment.endswith("Second solves the other half.")


def test_a_second_simulator_that_does_not_fit_leaves_the_environment_as_it_was(
    tmp_path: Path, monkeypatch
) -> None:
    from makker.simulators import env_setup

    ws = tmp_path / "ws"
    first = '[deps]\nJutul = "2b460a1a-8a2b-45b2-b125-b5c536396eb9"\n'
    env = _env_with(ws, first)
    pkg_error = (
        "Julia failed (exit code 1):\n"
        "Unsatisfiable requirements detected for package Second [11111111]:\n"
        " Second [11111111] log:\n"
        " ├─possible versions are: 0.1.0 - 0.2.9 or uninstalled\n"
        " └─restricted by compatibility requirements with Jutul [2b460a1a] to versions: "
        "uninstalled — no versions left\n"
    )

    def refuse(project, cmds, **kw):
        raise env_setup.EnvSetupError(pkg_error)

    monkeypatch.setattr(env_setup, "_run_pkg", refuse)
    reason = env_setup.add_simulator_to_env(_second_simulator(tmp_path), ws, env)
    assert reason == "no version of Second works with the Jutul this project has installed"
    assert (env / "Project.toml").read_text(encoding="utf-8") == first


def test_the_example_plugins_in_the_repository_load(tmp_path: Path) -> None:
    examples = Path(__file__).resolve().parents[1] / "examples" / "plugins"
    pybamm = plugin_folder.read_folder(examples / "pybamm")
    assert (pybamm.name, pybamm.python_packages, pybamm.problems) == ("pybamm", ("pybamm",), ())
    assert pybamm.skill_dirs == (examples / "pybamm" / "skills",)

    judi = plugin_folder.read_folder(examples / "judi")
    assert (judi.name, judi.julia_packages, judi.problems) == ("judi", ("JUDI",), ())
    (need,) = plugin_folder.requirements(judi, tmp_path)
    assert not need.ready and 'Pkg.add("JUDI")' in need.line()
