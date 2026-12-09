"""Plugins as folders: an agent plugin loads as it is, plugin.toml adds the rest."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

import mcp_fixture_server
from makker.agent.prompts import plugin_section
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
    assert folder.name == "viewer"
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
    assert folder.name == "viewer"
    assert folder.description == "Pictures of simulation results."
    assert folder.skill_dirs == (root / "skills",)
    assert folder.unused == ("com.example.client",) and folder.problems == ()

    # Its data folder is there before the server starts, and is not the plugin's own.
    [entry] = plugin_folder.server_entries(folder, tmp_path)
    data = Path(expand(entry, tmp_path)["args"][1])
    assert data.is_dir() and root not in data.parents
    assert entry.variables["PLUGIN_ROOT"] == str(root)


def test_a_plugin_brings_another_by_a_path_from_its_own_folder(tmp_path: Path) -> None:
    _skill(tmp_path / "kits" / "tides", "tide-tables")
    (tmp_path / "kits" / "kit").mkdir()
    (tmp_path / "kits" / "kit" / "plugin.toml").write_text(
        'name = "kit"\nplugins = ["../tides"]\n', encoding="utf-8"
    )
    (tmp_path / "project").mkdir()
    loaded = plugin_folder.load([str(tmp_path / "kits" / "kit")], tmp_path / "project")
    assert [f.name for f in loaded.folders] == ["kit", "tides"] and loaded.problems == ()

    # Another folder of the same name is left out, and said to be.
    _skill(tmp_path / "other" / "tides", "tide-tables")
    entries = [str(tmp_path / "kits" / "kit"), str(tmp_path / "other" / "tides")]
    loaded = plugin_folder.load(entries, tmp_path / "project")
    assert [f.path for f in loaded.folders][1] == (tmp_path / "kits" / "tides").resolve()
    [problem] = loaded.problems
    assert problem.startswith(f"{tmp_path / 'other' / 'tides'} is left out: the plugin named")
    # The same folder by another path is the same plugin.
    entries[1] = str(tmp_path / "kits" / "tides")
    assert plugin_folder.load(entries, tmp_path / "project").problems == ()


def test_a_folder_with_both_layouts_is_one_plugin(tmp_path: Path) -> None:
    root = _plugin(tmp_path / "viewer")
    (root / "plugin.json").write_text(json.dumps({"name": "viewer", "version": "0.3.0"}))
    (root / "mcp.json").write_text(json.dumps({"mcpServers": {"viewer": {"command": "./run"}}}))
    folder = plugin_folder.read_folder(root)
    # The standard's manifest and server file win over the other layout's.
    assert folder.servers == {"viewer": {"command": "./run"}}

    layer = plugin_folder.plugin(folder, [])
    assert layer.name == "viewer"
    assert layer.skill_dirs == ((str(tmp_path / "viewer" / "skills"), "viewer"),)
    assert plugin_section(layer) == "## viewer\n\nPictures of simulation results."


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


@pytest.mark.parametrize(
    "name", ["base", "Base", "..", "../../x", "a/b", "a\\b", "x:y", "mine.", ".mine"]
)
def test_a_name_that_cannot_be_a_folder_of_its_own_is_refused(tmp_path: Path, name: str) -> None:
    """A plugin's name is a folder's name where its environment and its data
    are kept, beside the base environment's."""
    root = tmp_path / "mine"
    root.mkdir()
    (root / "plugin.toml").write_text(f"name = {json.dumps(name)}\n", encoding="utf-8")
    with pytest.raises(plugin_folder.PluginError, match="cannot be named"):
        plugin_folder.read_folder(root)


def test_a_folder_named_as_no_plugin_can_be_is_refused_or_names_itself(tmp_path: Path) -> None:
    _skill(tmp_path / "base", "guides")
    with pytest.raises(plugin_folder.PluginError, match="cannot be named `base`"):
        plugin_folder.read_folder(tmp_path / "base")
    (tmp_path / "base" / "plugin.toml").write_text('name = "basics"\n', encoding="utf-8")
    assert plugin_folder.read_folder(tmp_path / "base").name == "basics"
    # A name of several words, or with a dot in it, is a folder's name as well.
    for name in ("My Viewer", "com.example.viewer_2"):
        _skill(tmp_path / name, "guides")
        assert plugin_folder.read_folder(tmp_path / name).name == name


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
    # Named with a version, extras or a marker, it is the same package.
    for named in ("resdata>=7", "resdata[all] >= 7", "ResData; python_version >= '3.10'"):
        assert plugin_folder._python_package_installed(named, tmp_path)

    section = plugin_section(plugin_folder.plugin(folder, list(needs.values())))
    assert section.startswith("## Flow\n\nRuns the Flow simulator.\n\nStart a run as a job.")
    assert "- `flowsim-binary`: missing (install it from flow.example)" in section
    assert "- `mpirun-not-here`: not there (optional)" in section
    assert "- Python package resdata: ready" in section
    # The user may have the program elsewhere; a missing package says nothing more.
    assert "ask before installing one):\n" in section
    assert "ask before" not in plugin_section(
        plugin_folder.plugin(folder, [needs["Python package matplotlib"]])
    )


def test_a_plugins_julia_packages_missing_from_a_folders_own_project_are_said_missing(
    tmp_path: Path,
) -> None:
    # The folder's own Julia project, which Makker adds nothing to, lacks them.
    (tmp_path / "Project.toml").write_text("[deps]\n", encoding="utf-8")
    folder = plugin_folder.find("jutuldarcy", tmp_path)
    needs = plugin_folder.requirements(folder, tmp_path, {}, julia=True)
    section = plugin_section(plugin_folder.plugin(folder, needs))
    assert "are in this session's Julia environment" not in section
    assert '- Julia packages: missing (`Pkg.add("JutulDarcy")`' in section


def test_a_plugin_in_an_environment_of_its_own_is_said_to_be_there(tmp_path: Path) -> None:
    # Its packages did not fit beside the project's, so they are in
    # .makker/julia-envs/<name>, and the project's environment does not have them.
    uuid = "82210473-ab04-4dce-b31b-11573c4f8e0a"
    (tmp_path / ".makker" / "julia-env").mkdir(parents=True)
    (tmp_path / ".makker" / "julia-env" / "Project.toml").write_text("[deps]\n", encoding="utf-8")
    own = tmp_path / ".makker" / "julia-envs" / "jutuldarcy"
    own.mkdir(parents=True)
    (own / "Project.toml").write_text(f'[deps]\nJutulDarcy = "{uuid}"\n', encoding="utf-8")
    folder = plugin_folder.find("jutuldarcy", tmp_path)
    (need,) = [
        n for n in plugin_folder.requirements(folder, tmp_path, {}) if n.what == "Julia packages"
    ]
    assert need.ready
    assert f"in its own Julia environment, {own}" in need.detail
    assert "project's Julia environment" not in need.detail


def test_plugins_are_found_by_name_or_path_and_bring_others_along(tmp_path: Path) -> None:
    ws = tmp_path / "project"
    _flow_plugin(plugin_folder.user_plugins_dir() / "flowsim")
    _plugin(tmp_path / "elsewhere" / "viewer")

    # `viewer` is not installed anywhere by name, so what flowsim brings is missing.
    loaded = plugin_folder.load(["jutuldarcy", "flowsim", "nothing"], ws)
    assert [f.name for f in loaded.folders] == ["jutuldarcy", "flowsim"]
    assert loaded.problems == (
        "there is no plugin named `viewer`",
        "there is no plugin named `nothing`",
    )

    # Named by its path it loads, once, and the name it then has is not asked for again.
    loaded = plugin_folder.load([str(tmp_path / "elsewhere" / "viewer"), "flowsim"], ws)
    assert [(f.name, f.origin) for f in loaded.folders] == [("viewer", "path"), ("flowsim", "user")]
    assert loaded.problems == ()

    # A folder in the project wins over the user's of the same name.
    _flow_plugin(plugin_folder.project_plugins_dir(ws) / "flowsim")
    assert plugin_folder.find("flowsim", ws).origin == "project"
    assert {"flowsim", "opm"} <= set(plugin_folder.available(ws))  # with the ones Makker ships


def test_a_named_plugin_whose_manifest_cannot_be_read_says_why(tmp_path: Path) -> None:
    broken = plugin_folder.user_plugins_dir() / "broken"
    broken.mkdir(parents=True)
    (broken / "plugin.toml").write_text('name = "broken\n', encoding="utf-8")
    with pytest.raises(plugin_folder.PluginError, match=r"plugin\.toml cannot be read"):
        plugin_folder.find("broken", tmp_path)
    assert "broken" not in plugin_folder.available(tmp_path)


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ('python = ["numpy"]', "`python` is not a table (`[python]`)"),
        ('julia = "JutulDarcy"', "`julia` is not a table (`[julia]`)"),
        ("executable = 1", "`executable` is not a list of tables (`[[executable]]`)"),
    ],
)
def test_a_manifest_part_of_the_wrong_kind_says_so_and_stops_no_other_plugin(
    tmp_path: Path, line: str, said: str
) -> None:
    ws = tmp_path / "project"
    mine = plugin_folder.project_plugins_dir(ws) / "mine"
    mine.mkdir(parents=True)
    (mine / "plugin.toml").write_text(line + "\n", encoding="utf-8")
    found = plugin_folder.available(ws)
    assert "jutuldarcy" in found and "mine" not in found
    loaded = plugin_folder.load(["mine", "jutuldarcy"], ws)
    assert [folder.name for folder in loaded.folders] == ["jutuldarcy"]
    assert loaded.problems == (f"{mine / 'plugin.toml'} cannot be used: {said}",)


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ('package = "Mine; run(`touch x`)"', "`[julia] package` names `Mine; run(`touch x`)`"),
        ('warm_package = "MakkerMine, Other"', "`[julia] warm_package` names `MakkerMine, Other`"),
        ('imports = ["Jutul", "using Mine"]', "`[julia] imports` names `using Mine`"),
    ],
)
def test_a_julia_package_that_is_no_name_never_reaches_julia(
    tmp_path: Path, line: str, said: str
) -> None:
    """They are written into ``using`` and ``import`` statements as they are."""
    root = tmp_path / "mine"
    (root / "julia_env").mkdir(parents=True)
    (root / "julia_env" / "Project.toml").write_text("[deps]\n", encoding="utf-8")
    (root / "plugin.toml").write_text(f"[julia]\n{line}\n", encoding="utf-8")
    with pytest.raises(plugin_folder.PluginError) as refused:
        plugin_folder.read_folder(root)
    assert str(refused.value) == (
        f"{root / 'plugin.toml'} cannot be used: {said}, which is not the name of a "
        "Julia package or of a module in one (`Mine`, `Mine.Sub`)"
    )

    (root / "plugin.toml").write_text(
        '[julia]\nimports = ["Jutul", "Mine.Sub"]\npackage = "Mine"\nwarm_package = "MakkerMine"\n',
        encoding="utf-8",
    )
    folder = plugin_folder.read_folder(root)
    assert folder.julia_imports == ("Jutul", "Mine.Sub")
    assert (folder.julia_package, folder.warm_package) == ("Mine", "MakkerMine")


def test_files_written_with_a_byte_order_mark_read_as_without(tmp_path: Path) -> None:
    # What Windows PowerShell 5.1 writes for `-Encoding utf8`.
    from makker.workspace import load_workspace_config

    root = tmp_path / "mine"
    root.mkdir()
    (root / "plugin.toml").write_text('name = "mine"\nhints = "Hi."\n', encoding="utf-8-sig")
    folder = plugin_folder.read_folder(root)
    assert (folder.name, folder.hints, folder.problems) == ("mine", "Hi.", ())
    (tmp_path / ".makker").mkdir()
    (tmp_path / ".makker" / "config.toml").write_text(
        'plugins = ["battmo"]\n', encoding="utf-8-sig"
    )
    assert load_workspace_config(tmp_path).plugins == ("battmo",)


def test_a_hints_file_that_is_no_text_is_a_problem_of_the_plugin(tmp_path: Path) -> None:
    root = tmp_path / "mine"
    root.mkdir()
    (root / "plugin.toml").write_text('hints_file = "hints.md"\n', encoding="utf-8")
    (root / "hints.md").write_bytes(b"\xff\xfe\x00")
    folder = plugin_folder.read_folder(root)
    assert folder.hints == ""
    assert [problem.split(":")[0] for problem in folder.problems] == ["hints_file cannot be read"]


@pytest.mark.parametrize("named", ["absolute", "../secret.md", "linked.md"])
def test_a_plugin_reads_no_file_outside_its_folder_into_the_prompt(
    tmp_path: Path, named: str
) -> None:
    secret = tmp_path / "secret.md"
    secret.write_text("API_KEY=sk-not-for-the-model", encoding="utf-8")
    root = tmp_path / "mine"
    (root / "skills" / "one").mkdir(parents=True)
    (root / "skills" / "one" / "SKILL.md").write_text("---\nname: one\n---\n", encoding="utf-8")
    try:
        (root / "linked.md").symlink_to(secret)
    except OSError:
        pytest.skip("this system does not let the test make a link")
    given = secret.as_posix() if named == "absolute" else named
    (root / "plugin.toml").write_text(f'hints_file = "{given}"\n', encoding="utf-8")
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"skills": ["../", "skills"], "mcpServers": "../servers.json"}), encoding="utf-8"
    )
    folder = plugin_folder.read_folder(root)
    assert folder.hints == ""
    assert folder.skill_dirs == (root / "skills",)
    assert sorted(problem.split(":")[0] for problem in folder.problems) == [
        "hints_file is not used",
        "mcpServers is not used",
        "skills is not used",
    ]


def test_a_checkout_the_projects_config_names_waits_for_the_users_yes(
    tmp_path: Path, capsys
) -> None:
    from makker.interfaces.cli.main import main
    from makker.plugins import listing
    from makker.workspace import (
        PluginConfig,
        agreed_checkouts,
        checkouts,
        workspace_julia_env,
    )

    ws = tmp_path / "project"
    ws.mkdir()
    settings = {"jutuldarcy": PluginConfig(source_path=Path("vendor/JutulDarcy.jl"))}
    write_workspace_config(
        WorkspaceConfig(plugins=("jutuldarcy",), plugin_settings=settings), workspace=ws
    )
    # A relative path is the project's, wherever the command runs.
    source = (ws / "vendor" / "JutulDarcy.jl").resolve()
    assert checkouts(ws) == {"jutuldarcy": (source, False)}
    problems = plugin_folder.load(("jutuldarcy",), ws).problems
    assert [p for p in problems if "checkout" in p] == [
        f"jutuldarcy: the checkout {source} the project's config names is not developed: "
        "`makker plugins trust jutuldarcy` agrees to it"
    ]
    # One an earlier Makker developed before it asked is in use, so it is not said.
    env = workspace_julia_env(ws)
    env.mkdir(parents=True)
    entry = f'[[deps.JutulDarcy]]\nuuid = "0000"\npath = "{source.as_posix()}"\n'
    (env / "Manifest.toml").write_text(entry, encoding="utf-8")
    assert not [p for p in plugin_folder.load(("jutuldarcy",), ws).problems if "checkout" in p]
    (env / "Manifest.toml").unlink()
    # Adding the plugin (the web switch, `add_plugin`, `makker plugins add`) is
    # not the yes to the checkout: only the trust action is.
    listing.trust(ws, "jutuldarcy")
    assert agreed_checkouts(ws) == {}
    assert main(["plugins", "trust", "jutuldarcy", "--workspace", str(ws)]) == 0
    assert capsys.readouterr().out == "Agreed to what jutuldarcy brings.\n"
    assert agreed_checkouts(ws) == {"jutuldarcy": source}
    assert not [p for p in plugin_folder.load(("jutuldarcy",), ws).problems if "checkout" in p]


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

    # The same text in another folder starts another program: the yes is not its.
    _plugin(tmp_path / "other" / "theirs", "theirs")
    write_workspace_config(
        WorkspaceConfig(plugins=(str(tmp_path / "other" / "theirs"),)), workspace=ws
    )
    assert {e.name: e.trusted for e in load_servers(ws)} == {"theirs": False}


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


def test_makker_plugins_says_a_server_that_came_with_the_project_waits(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from makker.interfaces.cli import plugins as plugins_cli
    from makker.interfaces.cli.main import main

    monkeypatch.setattr(plugins_cli, "julia_on_machine", lambda: True)
    _plugin(tmp_path / ".makker" / "plugins" / "viewer")
    # On the list as a clone of the project has it: nobody here agreed to it.
    write_workspace_config(WorkspaceConfig(plugins=(".makker/plugins/viewer",)), workspace=tmp_path)

    def makker(*args: str) -> str:
        assert main(["plugins", *args, "--workspace", str(tmp_path)]) == 0
        return capsys.readouterr().out

    waits = "MCP server viewer (started once the user agrees: `makker plugins trust viewer`)"
    assert waits in makker()
    makker("trust", "viewer")
    assert "    MCP server viewer\n" in makker()


def test_makker_plugins_adds_lists_and_removes(tmp_path: Path, monkeypatch, capsys) -> None:
    from makker.interfaces.cli import plugins as plugins_cli
    from makker.interfaces.cli.main import main
    from makker.workspace import load_workspace_config

    monkeypatch.setattr(plugins_cli, "julia_on_machine", lambda: True)

    def makker(*args: str) -> tuple[int, str]:
        code = main(["plugins", *args, "--workspace", str(tmp_path)])
        return code, capsys.readouterr().out

    plugin = _plugin(tmp_path / "plugins" / "viewer")
    assert makker()[1].startswith("This project has no plugins yet.")
    code, out = makker("add", "jutuldarcy")
    assert code == 0 and out.startswith("Added jutuldarcy: Simulate flow in porous media")
    assert "Julia packages: ready (comes with the project's Julia environment" in out
    # This machine has not compiled them yet: the first session takes minutes.
    assert "first, in minutes; `makker setup --with jutuldarcy` does that ahead" in out
    with monkeypatch.context() as prepared_here:
        prepared_here.setattr("makker.julia.prepared.ready", lambda plugin=None: True)
        assert "in minutes" not in makker()[1]
    code, out = makker("add", "opm")
    assert code == 0 and out.startswith("Added opm: Run the OPM Flow reservoir simulator")
    assert makker("add", str(plugin))[0] == 0
    assert makker("add", "nothing") == (2, "error: there is no plugin named `nothing`.\n")

    config = load_workspace_config(tmp_path)
    assert config.plugins[0] == "jutuldarcy" and len(config.plugins) == 3
    # Adding the folder was the user's yes to the server it starts.
    assert {e.name: e.trusted for e in load_servers(tmp_path)} == {"viewer": True}
    # For one that came with the project, the yes is said on its own.
    assert makker("trust", str(plugin)) == (0, f"Agreed to what {plugin} brings.\n")
    assert makker("trust", "nothing")[0] == 2

    flow = tmp_path / "flow"
    flow.write_text("#!/bin/sh\n", encoding="utf-8")
    flow.chmod(0o755)
    assert makker("set", "flow", str(flow)) == (0, f"flow: {flow.resolve()}\n")
    # A name no plugin runs is kept, and said.
    unknown = f"flwo: {flow.resolve()}\nNo plugin here runs a program named `flwo`.\n"
    assert makker("set", "flwo", str(flow)) == (0, unknown)
    listing = makker()[1]
    assert "jutuldarcy  Simulate flow in porous media with JutulDarcy" in listing
    assert "[bundled]\n    Julia packages: ready (comes with the project's Julia" in listing
    assert f"`flow`: ready ({flow.resolve()})" in listing
    assert "MCP server viewer" in listing and "not used by Makker: hooks" in listing
    # Where a program is belongs to the machine: another project finds it too.
    other = tmp_path / "other"
    other.mkdir()
    assert main(["plugins", "add", "opm", "--workspace", str(other)]) == 0
    assert main(["plugins", "--workspace", str(other)]) == 0
    assert f"`flow`: ready ({flow.resolve()})" in capsys.readouterr().out
    assert load_workspace_config(tmp_path).executables == {}
    # And `unset` takes it back: PATH finds it again.
    assert makker("unset", "flwo") == (0, "Forgot the path of flwo.\n")
    assert makker("unset", "flwo") == (0, "No path is set for flwo.\n")
    assert f"`flow`: ready ({flow.resolve()})" in makker()[1]
    # A project's own setting is not the machine's: `unset` leaves it, and says so.
    config = load_workspace_config(tmp_path)
    write_workspace_config(replace(config, executables={"flow": str(flow)}), workspace=tmp_path)
    left = f"Forgot the path of flow.\nThis project's own setting still applies: {flow}\n"
    assert makker("unset", "flow") == (0, left)

    assert makker("remove", "opm") == (0, "Removed opm.\n")
    assert makker("remove", str(plugin)) == (0, "Removed " + str(plugin) + ".\n")
    assert load_workspace_config(tmp_path).plugins == ("jutuldarcy",)


def test_a_plugin_listed_by_a_relative_path_is_named_by_its_name_or_folder(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    from makker.interfaces.cli.main import main
    from makker.workspace import load_workspace_config

    def makker(*args: str) -> tuple[int, str]:
        code = main(["plugins", *args, "--workspace", str(tmp_path)])
        return code, capsys.readouterr().out

    # What a project that came from elsewhere looks like: a plugin listed by a
    # path inside it, which brings another of the project's along.
    _plugin(tmp_path / ".makker" / "plugins" / "viewer")
    suite = tmp_path / "tools" / "suite"
    suite.mkdir(parents=True)
    (suite / "plugin.toml").write_text(
        'name = "suite"\nhints = "x"\nplugins = ["viewer"]\n', encoding="utf-8"
    )
    write_workspace_config(WorkspaceConfig(plugins=("./tools/suite",)), workspace=tmp_path)
    monkeypatch.chdir(tmp_path)

    assert {e.name: e.trusted for e in load_servers(tmp_path)} == {"viewer": False}
    assert makker("trust", "viewer") == (0, "Agreed to what viewer brings.\n")
    assert {e.name: e.trusted for e in load_servers(tmp_path)} == {"viewer": True}
    assert makker("trust", "suite")[0] == 0 and makker("trust", "tools/suite")[0] == 0
    # Why one cannot be removed is said as it is.
    brought = "error: `viewer` comes with suite, and goes when it does.\n"
    assert makker("remove", "viewer") == (2, brought)
    assert makker("remove", "nothing") == (2, "error: `nothing` is not among the plugins.\n")
    assert makker("remove", "suite") == (0, "Removed suite.\n")
    assert load_workspace_config(tmp_path).plugins == ()


def _with_environment(root: Path, package: str) -> Path:
    (root / "julia_env").mkdir()
    (root / "julia_env" / "Project.toml").write_text("[deps]\n", encoding="utf-8")
    (root / "plugin.toml").write_text(f'[julia]\npackage = "{package}"\n', encoding="utf-8")
    return root


def test_makker_plugins_trust_agrees_to_a_plugin_another_brings_by_a_path(
    tmp_path: Path, capsys
) -> None:
    from makker.interfaces.cli.main import main

    def makker(*args: str) -> tuple[int, str]:
        code = main(["plugins", *args, "--workspace", str(tmp_path)])
        return code, capsys.readouterr().out

    def darcy() -> plugin_folder.PluginFolder:
        return {f.name: f for f in plugin_folder.load(["suite"], tmp_path).folders}["darcy"]

    suite = plugin_folder.project_plugins_dir(tmp_path) / "suite"
    _with_environment(_plugin(suite / "parts" / "darcy", "darcy"), "Darcy")
    (suite / "plugin.toml").write_text(
        'name = "suite"\nhints = "x"\nplugins = ["./parts/darcy"]\n', encoding="utf-8"
    )
    write_workspace_config(WorkspaceConfig(plugins=("suite", "gone")), workspace=tmp_path)
    assert darcy().held_back
    assert {e.name: e.trusted for e in load_servers(tmp_path)} == {"darcy": False}

    # The name the session's note gives is enough to say yes.
    assert makker("trust", "darcy") == (0, "Agreed to what darcy brings.\n")
    assert not darcy().held_back and darcy().julia_env is not None
    assert {e.name: e.trusted for e in load_servers(tmp_path)} == {"darcy": True}
    # No yes is said to an entry that names nothing.
    assert makker("trust", "gone") == (2, "error: there is no plugin named `gone`.\n")


def test_makker_plugins_remove_says_what_brought_a_plugin_by_a_path(tmp_path: Path, capsys) -> None:
    from makker.interfaces.cli.main import main

    suite = plugin_folder.project_plugins_dir(tmp_path) / "suite"
    part = _plugin(suite / "parts" / "darcy", "darcy")
    (suite / "plugin.toml").write_text(
        'name = "suite"\nhints = "x"\nplugins = ["./parts/darcy"]\n', encoding="utf-8"
    )
    write_workspace_config(WorkspaceConfig(plugins=("suite",)), workspace=tmp_path)

    # By the name the list shows it under, and by its folder.
    for named in ("darcy", str(part)):
        code = main(["plugins", "remove", named, "--workspace", str(tmp_path)])
        said = f"error: `{named}` comes with suite, and goes when it does.\n"
        assert (code, capsys.readouterr().out) == (2, said)


def test_what_a_plugin_of_your_own_brings_from_its_own_folder_is_yours_too(tmp_path: Path) -> None:
    mine = plugin_folder.user_plugins_dir() / "mine"
    _with_environment(_plugin(mine / "parts" / "sub", "sub"), "Sub")
    _with_environment(_plugin(tmp_path / "state" / "other", "other"), "Other")
    (mine / "plugin.toml").write_text(
        'name = "mine"\nhints = "x"\nplugins = ["./parts/sub", "../../other"]\n',
        encoding="utf-8",
    )
    loaded = {folder.name: folder for folder in plugin_folder.load(["mine"], tmp_path).folders}
    assert {name: folder.origin for name, folder in loaded.items()} == {
        "mine": "user",
        "sub": "user",
        "other": "path",
    }
    assert loaded["sub"].julia_env is not None and loaded["other"].held_back
    for name, trusted in (("sub", True), ("other", False)):
        [server] = plugin_folder.server_entries(loaded[name], tmp_path)
        assert server.trusted is trusted


def test_a_name_stays_a_name_beside_a_folder_called_the_same(tmp_path: Path) -> None:
    from makker.plugins import listing

    workspace = tmp_path / "project"
    for name in ("jutuldarcy", "opm", "notes"):
        (workspace / name).mkdir(parents=True)

    assert listing.with_plugin((), "jutuldarcy", workspace) == ("jutuldarcy",)
    assert listing.with_plugin((), "opm", workspace) == ("opm",)
    # A folder that shares no plugin's name is still read as the folder.
    with pytest.raises(plugin_folder.PluginError, match="notes is not a plugin"):
        listing.with_plugin((), "notes", workspace)


def test_a_folder_in_the_project_is_listed_by_its_path_from_there(tmp_path: Path) -> None:
    from makker.paths import tilde
    from makker.plugins import listing

    workspace = tmp_path / "project"
    outside = tmp_path / "elsewhere" / "units"
    for folder in (workspace / "notes", workspace / ".makker" / "plugins" / "odes", outside):
        folder.mkdir(parents=True)
        (folder / "plugin.toml").write_text(f'name = "{folder.name}"\n', encoding="utf-8")

    # So the project can be moved, or shared with someone whose home is elsewhere.
    assert listing.entry_for(str(workspace / "notes"), workspace) == "./notes"
    assert listing.entry_for("notes/", workspace) == "./notes"
    assert listing.entry_for(".makker/plugins/odes", workspace) == ".makker/plugins/odes"
    assert listing.entry_for(str(outside), workspace) == tilde(outside.resolve())
    entries = listing.with_plugin((), str(workspace / "notes"), workspace)
    assert listing.without_plugin(entries, "notes", workspace) == ()


def test_a_session_starts_with_the_plugin_a_folders_own_julia_project_uses(
    tmp_path: Path,
) -> None:
    from makker.plugins import listing

    (tmp_path / "Project.toml").write_text(
        '[deps]\nJutulDarcy = "82210473-ab04-4dce-b31b-11573c4f8e0a"\n', encoding="utf-8"
    )
    # With no list of its own; a list the project has is its own.
    assert listing.project_list(tmp_path) == ("jutuldarcy",)
    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=tmp_path)
    assert listing.project_list(tmp_path) == ("opm",)


def test_a_session_in_a_plugins_own_package_starts_with_that_plugin(tmp_path: Path) -> None:
    from makker.plugins import listing

    (tmp_path / "Project.toml").write_text('name = "JutulDarcy"\n[deps]\n', encoding="utf-8")
    assert listing.project_list(tmp_path) == ("jutuldarcy",)


def test_makker_plugins_starts_from_the_plugin_a_folders_own_julia_project_uses(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from makker.interfaces.cli import plugins as plugins_cli
    from makker.interfaces.cli.main import main
    from makker.plugins import listing

    monkeypatch.setattr(plugins_cli, "julia_on_machine", lambda: True)

    def makker(*args: str) -> tuple[int, str]:
        code = main(["plugins", *args, "--workspace", str(tmp_path)])
        return code, capsys.readouterr().out

    (tmp_path / "Project.toml").write_text(
        '[deps]\nJutulDarcy = "82210473-ab04-4dce-b31b-11573c4f8e0a"\n', encoding="utf-8"
    )
    assert makker()[1].startswith("jutuldarcy  ")  # as its sessions have it
    assert makker("add", "opm")[0] == 0
    assert listing.project_list(tmp_path) == ("jutuldarcy", "opm")
    assert makker("remove", "opm")[0] == 0 and makker("remove", "jutuldarcy")[0] == 0
    # Removed, it stays removed.
    assert listing.project_list(tmp_path) == ()
    assert makker()[1].startswith("This project has no plugins yet.")


def test_a_plugin_asked_for_at_a_launch_is_put_on_the_projects_list(tmp_path: Path) -> None:
    from makker.plugins import listing
    from makker.workspace import load_workspace_config

    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=tmp_path)
    assert listing.put_on(tmp_path, ["jutuldarcy"]) == ("opm", "jutuldarcy")
    assert listing.put_on(tmp_path, ["opm"]) == ("opm", "jutuldarcy")  # already there
    assert load_workspace_config(tmp_path).plugins == ("opm", "jutuldarcy")
    with pytest.raises(plugin_folder.PluginError):
        listing.put_on(tmp_path, ["nothing-by-this-name"])
    assert load_workspace_config(tmp_path).plugins == ("opm", "jutuldarcy")


# ---- several simulators in one Julia environment ------------------------------


def _env_with(ws: Path, project: str) -> Path:
    from makker.workspace import workspace_julia_env

    env = workspace_julia_env(ws)
    env.mkdir(parents=True)
    (env / "Project.toml").write_text(project, encoding="utf-8")
    return env


def _second_simulator(tmp_path: Path):
    """A plugin folder with a Julia environment of its own, as a session reads it."""
    module = tmp_path / "second"
    (module / "skills").mkdir(parents=True)
    (module / "plugin.toml").write_text(
        'name = "second"\ntitle = "Second"\nhints = "Second solves the other half."\n\n'
        '[julia]\nimports = ["Second"]\nwarm_package = "MakkerSecond"\n',
        encoding="utf-8",
    )
    (module / "julia_env" / "MakkerSecond").mkdir(parents=True)
    (module / "julia_env" / "Project.toml").write_text(
        '[deps]\nSecond = "11111111-1111-1111-1111-111111111111"\n'
        'Jutul = "2b460a1a-8a2b-45b2-b125-b5c536396eb9"\n'
        'MakkerSecond = "22222222-2222-2222-2222-222222222222"\n\n'
        '[compat]\nSecond = "0.5"\nJutul = "0.4"\n\n'
        '[sources]\nMakkerSecond = {path = "MakkerSecond"}\n',
        encoding="utf-8",
    )
    return plugin_folder.plugin(plugin_folder.read_folder(module))


def test_a_second_simulator_joins_the_environment_when_it_fits(tmp_path: Path, monkeypatch) -> None:
    import tomllib

    from makker.julia import env_setup, prepared

    ws = tmp_path / "ws"
    first = '[deps]\nJutul = "2b460a1a-8a2b-45b2-b125-b5c536396eb9"\n\n[compat]\nJutul = "0.5.9"\n'
    env = _env_with(ws, first)
    other = _second_simulator(tmp_path)
    held = tmp_path / "held" / "MakkerSecond"
    ran: list[list[str]] = []
    monkeypatch.setattr(env_setup, "_run_pkg", lambda project, cmds, **kw: ran.append(cmds))

    env_setup.add_plugin_packages(other, env, {"MakkerSecond": held})
    project = tomllib.loads((env / "Project.toml").read_text(encoding="utf-8"))
    assert set(project["deps"]) == {"Jutul", "Second", "MakkerSecond"}
    # Its own floor comes along; a bound the project already had is kept.
    assert project["compat"] == {"Jutul": "0.5.9", "Second": "0.5"}
    # The package Makker ships is named where the machine holds it.
    assert project["sources"] == {"MakkerSecond": {"path": held.as_posix()}}
    assert not (env / "MakkerSecond").exists()
    # The registered one is added with what is installed held where it is, never updated.
    [cmds] = ran
    assert any('Pkg.add(["Second"])' in cmd for cmd in cmds)
    assert not any("update" in cmd for cmd in cmds)
    # The one listed by path is in the Manifest first: Pkg.add fails on it otherwise.
    develop = next(i for i, cmd in enumerate(cmds) if "Pkg.develop" in cmd)
    assert held.as_posix() in cmds[develop]
    assert develop < next(i for i, cmd in enumerate(cmds) if "Pkg.add" in cmd)
    assert prepared._has(env, other)

    layer = plugin_folder.plugin(plugin_folder.read_folder(other.julia.env.parent), [])
    assert layer.julia.warm_package == "MakkerSecond"
    assert layer.skill_dirs == other.skill_dirs
    assert "Its Julia packages (Second) are in this session's Julia environment." in (
        plugin_section(layer)
    )
    assert plugin_section(layer).endswith("Second solves the other half.")


def test_why_a_second_simulator_does_not_fit_is_said_in_a_line() -> None:
    from makker.julia.env_setup import why_unsatisfiable

    pkg_error = (
        "Julia failed (exit code 1):\n"
        "Unsatisfiable requirements detected for package Second [11111111]:\n"
        " Second [11111111] log:\n"
        " ├─possible versions are: 0.1.0 - 0.2.9 or uninstalled\n"
        " └─restricted by compatibility requirements with Jutul [2b460a1a] to versions: "
        "uninstalled — no versions left\n"
    )
    assert why_unsatisfiable(pkg_error) == (
        "Jutul and the rest of this project need different versions of Second"
    )


def test_a_plugin_that_asks_for_other_versions_than_the_project_has_does_not_fit() -> None:
    from makker.julia.env_setup import unsatisfiable, why_unsatisfiable

    # What Pkg says when the project has a package already, outside the compat
    # entry the plugin brings.
    pkg_error = (
        "Julia failed (exit code 1):\n"
        "  No Changes to `~/p/.makker/julia-env-2_bp/Project.toml`\n"
        "empty intersection between OrdinaryDiffEq@7.8.1 and project compatibility 6\n"
    )
    assert unsatisfiable(pkg_error)
    assert why_unsatisfiable(pkg_error) == (
        "this project has OrdinaryDiffEq 7.8.1, and it asks for OrdinaryDiffEq 6"
    )


def test_a_plugin_of_one_file_says_what_it_needs_and_how_to_get_it(tmp_path: Path) -> None:
    # A Python library that compiles with a program on the machine.
    library = tmp_path / "library"
    library.mkdir()
    (library / "plugin.toml").write_text(
        'name = "library"\n\n'
        '[[executable]]\nname = "gcc"\nenv = "CC"\nhint = "install a C compiler"\n\n'
        '[python]\npackages = ["numpy", "scipy"]\n',
        encoding="utf-8",
    )
    folder = plugin_folder.read_folder(library)
    assert (folder.name, folder.python_packages, folder.problems) == (
        "library",
        ("numpy", "scipy"),
        (),
    )
    # The compiler it needs is a program on the machine, which `CC` can name.
    compiler, *packages = plugin_folder.requirements(folder, tmp_path)
    assert compiler.what == "`gcc`" and len(packages) == 2

    # A Julia package the agent adds, at a version.
    package = tmp_path / "package"
    package.mkdir()
    (package / "plugin.toml").write_text(
        'name = "package"\n\n[julia]\npackages = ["Example@0.5"]\n', encoding="utf-8"
    )
    folder = plugin_folder.read_folder(package)
    assert (folder.julia_packages, folder.problems) == (("Example@0.5",), ())
    (need,) = plugin_folder.requirements(folder, tmp_path)
    # The version it names is the one the agent is told to ask for.
    assert need.what == "Julia package Example" and not need.ready
    assert 'Pkg.add(name="Example", version="0.5")' in need.line()
    # Without Julia on the machine, a session has no REPL to add it in.
    (need,) = plugin_folder.requirements(folder, tmp_path, julia=False)
    assert not need.ready and "`makker setup` fetches Julia" in need.line()


def test_a_plugin_names_a_simulator_whose_julia_packages_the_project_gets(tmp_path: Path) -> None:
    from makker.plugins.environments import asked

    root = _flow_plugin(tmp_path / "flowsim")
    with (root / "plugin.toml").open("a", encoding="utf-8") as manifest:
        manifest.write('environment = ["jutuldarcy", "nosuch"]\n')  # under [julia]
    folder = plugin_folder.read_folder(root)
    assert folder.julia_environments == ("jutuldarcy", "nosuch")
    assert [a.name for a in plugin_folder.borrowed(folder)] == ["jutuldarcy"]

    ws = tmp_path / "ws"
    ws.mkdir()
    needs = {need.what: need for need in plugin_folder.requirements(folder, ws)}
    # The project has no Julia environment yet: Makker makes it with them.
    assert needs["Julia package JutulDarcy"].ready
    assert needs["Julia package JutulDarcy"].detail.startswith("comes with the project's Julia")
    assert (
        needs["Julia environment `nosuch`"]
        .line()
        .endswith("missing (no plugin of that name has a Julia environment)")
    )
    without = {n.what: n for n in plugin_folder.requirements(folder, ws, julia=False)}
    assert not without["Julia package JutulDarcy"].ready

    # An environment that is there and lacks them: the agent is told how to add them.
    (ws / ".makker" / "julia-env").mkdir(parents=True)
    (ws / ".makker" / "julia-env" / "Project.toml").write_text("[deps]\n", encoding="utf-8")
    need = {n.what: n for n in plugin_folder.requirements(folder, ws)}["Julia package JutulDarcy"]
    assert not need.ready and 'Pkg.add("JutulDarcy")' in need.detail

    # The session's environment is made with that plugin's packages, which it
    # has anyway when the plugin is on the list itself.
    assert [a.name for a in asked([str(root)], ws)[1]] == ["jutuldarcy"]
    assert asked([str(root), "jutuldarcy"], ws)[1] == []


def test_opm_flow_comes_with_the_packages_of_its_3d_view() -> None:
    opm = plugin_folder.read_folder(plugin_folder.BUNDLED_DIR / "opm")
    assert opm.julia_environments == ("jutuldarcy",) and opm.problems == ()
    [jutuldarcy] = plugin_folder.borrowed(opm)
    listed = set(plugin_folder.project_deps(jutuldarcy.julia.env))
    assert set(opm.julia_packages) <= listed  # what the skill loads is what comes
    helper = opm.skill_dirs[0] / "opm-flow-results" / "flow_view.jl"
    assert "function flow_view(" in helper.read_text(encoding="utf-8")


def test_every_guide_of_a_shipped_plugin_loads() -> None:
    from makker.agent.skills import scan_skills

    for path in sorted(plugin_folder.BUNDLED_DIR.iterdir()):
        if not path.is_dir() or path.name.startswith(("_", ".")):
            continue
        folder = plugin_folder.read_folder(path)
        skills = scan_skills((str(each), folder.label) for each in folder.skill_dirs)
        assert skills, folder.name
        for skill in skills:
            faults = (skill.error, *skill.problems)
            assert not any(faults), f"{folder.name}/{skill.name}: {faults}"


def test_the_reservoir_plugin_brings_both_simulators_and_the_fields_own_guides(
    tmp_path: Path,
) -> None:
    from makker.agent.skills import scan_skills
    from makker.plugins import environments

    reservoir = plugin_folder.read_folder(plugin_folder.BUNDLED_DIR / "reservoir")
    assert reservoir.brings == ("jutuldarcy", "opm") and reservoir.problems == ()
    loaded = plugin_folder.load(["reservoir"], tmp_path)
    assert [f.name for f in loaded.folders] == ["reservoir", "jutuldarcy", "opm"]
    assert loaded.problems == ()
    # JutulDarcy's Julia packages are the ones the project's environment gets.
    assert [p.name for p in environments.wanted(("reservoir",), tmp_path)] == ["jutuldarcy"]
    skills = scan_skills((str(path), reservoir.label) for path in reservoir.skill_dirs)
    assert {skill.name for skill in skills} == {
        "reservoir-decks",
        "reservoir-two-simulators",
    }
