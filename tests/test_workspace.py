"""Tests for workspace config and bootstrap."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from makker.workspace import (
    PluginConfig,
    WorkspaceConfig,
    add_listed_packages,
    env_declares_warm_packages,
    load_workspace_config,
    package_source_digest,
    project_deps,
    resolve_julia_project,
    workspace_julia_env,
    write_workspace_config,
)


def test_load_and_write_workspace_config_round_trip(tmp_path: Path) -> None:
    config = WorkspaceConfig(
        plugins=("jutuldarcy",),
        plugin_settings={"jutuldarcy": PluginConfig(source_path=tmp_path / "src")},
    )
    write_workspace_config(config, workspace=tmp_path)
    path = tmp_path / ".makker" / "config.toml"
    assert "[plugin.jutuldarcy]" in path.read_text(encoding="utf-8")
    loaded = load_workspace_config(tmp_path)
    assert loaded.plugins == ("jutuldarcy",)
    assert loaded.plugin_settings["jutuldarcy"].source_path == (tmp_path / "src").resolve()

    # A config written before plugins names the checkout under [simulator.<name>].
    path.write_text(
        'plugins = ["jutuldarcy"]\n\n[simulator.jutuldarcy]\n'
        f'source_path = "{tmp_path.as_posix()}"\n',
        encoding="utf-8",
    )
    assert load_workspace_config(tmp_path).plugin_settings["jutuldarcy"].source_path == tmp_path


def test_a_plugin_named_with_a_dot_or_a_space_keeps_its_settings(tmp_path: Path) -> None:
    path = tmp_path / ".makker" / "config.toml"
    path.parent.mkdir()
    path.write_text(
        f'[plugin."my.plugin"]\nsource_path = "{tmp_path.as_posix()}"\n\n'
        f'[plugin."my plugin"]\nsource_path = "{tmp_path.as_posix()}"\n',
        encoding="utf-8",
    )
    # What any command that saves the list does.
    write_workspace_config(load_workspace_config(tmp_path), workspace=tmp_path)
    loaded = load_workspace_config(tmp_path)
    assert loaded.plugin_settings["my.plugin"].source_path == tmp_path
    assert loaded.plugin_settings["my plugin"].source_path == tmp_path


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ('[plugin.jutuldarcy]\nsource_path = "C:\\Users\\me\\JutulDarcy.jl"\n', "single quotes"),
        ("python = true\n", r"`python` is not a table \(`\[python\]`\)"),
        ('plugins = ["jutuldarcy"\n', "is not valid TOML"),
    ],
)
def test_a_config_that_cannot_be_read_names_the_file_in_a_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], written: str, said: str
) -> None:
    from makker.interfaces.cli.main import main
    from makker.workspace import WorkspaceConfigError

    path = tmp_path / ".makker" / "config.toml"
    path.parent.mkdir()
    path.write_text(written, encoding="utf-8")
    with pytest.raises(WorkspaceConfigError, match=said) as raised:
        load_workspace_config(tmp_path)
    assert str(path) in str(raised.value)

    # A command says it in a line, and stops.
    assert main(["plugins", "list", "--workspace", str(tmp_path)]) == 2
    assert capsys.readouterr().err == f"error: {raised.value}.\n"


def test_workspace_config_persists_model(tmp_path: Path) -> None:
    write_workspace_config(
        WorkspaceConfig(plugins=("battmo",), model="anthropic:claude-sonnet-4-6"),
        workspace=tmp_path,
    )
    text = (tmp_path / ".makker" / "config.toml").read_text(encoding="utf-8")
    assert text == 'model = "anthropic:claude-sonnet-4-6"\nplugins = ["battmo"]\n'

    loaded = load_workspace_config(tmp_path)
    assert loaded.model == "anthropic:claude-sonnet-4-6"
    assert loaded.plugins == ("battmo",)


def test_workspace_config_persists_the_sysimage_choice(tmp_path: Path) -> None:
    """A rewrite for any other reason must not silently drop the choice.

    Turning the system image on is a folder-level decision that outlives the
    command that made it, and several commands rewrite this file in passing.
    """
    write_workspace_config(WorkspaceConfig(plugins=("battmo",), sysimage=True), workspace=tmp_path)
    assert load_workspace_config(tmp_path).sysimage is True

    write_workspace_config(WorkspaceConfig(plugins=("battmo",), sysimage=False), workspace=tmp_path)
    assert load_workspace_config(tmp_path).sysimage is False


def test_workspace_config_without_a_sysimage_choice_omits_the_key(tmp_path: Path) -> None:
    """Unset has to stay unset: it is what lets the flag and the env fill in."""
    write_workspace_config(WorkspaceConfig(plugins=("battmo",)), workspace=tmp_path)
    assert "sysimage" not in (tmp_path / ".makker" / "config.toml").read_text(encoding="utf-8")
    assert load_workspace_config(tmp_path).sysimage is None


def test_workspace_config_without_model_omits_key(tmp_path: Path) -> None:
    write_workspace_config(WorkspaceConfig(plugins=("battmo",)), workspace=tmp_path)
    text = (tmp_path / ".makker" / "config.toml").read_text(encoding="utf-8")
    assert "model" not in text
    assert load_workspace_config(tmp_path).model is None


def test_resolve_julia_project_prefers_julia_env_without_root_project(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = ws / ".makker" / "julia-env"
    env.mkdir(parents=True)
    (env / "Project.toml").write_text('[deps]\nJutul = "uuid"\n', encoding="utf-8")

    assert resolve_julia_project(ws) == env


@pytest.fixture
def _template_with_extra_deps(tmp_path: Path) -> Path:
    """Sim env template with three deps; workspace will be seeded with one."""
    template = tmp_path / "template"
    template.mkdir()
    (template / "Project.toml").write_text(
        "[deps]\n"
        'Jutul = "c6b0b931-bd15-49f6-a31f-cf7d80eb5e81"\n'
        'CSV = "336ed68f-0bac-5ca0-87d4-7b16caf5d00b"\n'
        'Interpolations = "a98d9a8b-a2ab-59e6-89dd-64a1c18fca59"\n',
        encoding="utf-8",
    )
    return template


def test_sync_adds_missing_deps_from_template(
    tmp_path: Path, _template_with_extra_deps: Path
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = workspace_julia_env(ws)
    env.mkdir(parents=True)
    (env / "Project.toml").write_text(
        '[deps]\nJutul = "c6b0b931-bd15-49f6-a31f-cf7d80eb5e81"\n',
        encoding="utf-8",
    )

    added = add_listed_packages(_template_with_extra_deps, env, {})
    assert sorted(added) == ["CSV", "Interpolations"]

    text = (env / "Project.toml").read_text(encoding="utf-8")
    assert 'CSV = "336ed68f-0bac-5ca0-87d4-7b16caf5d00b"' in text
    assert 'Interpolations = "a98d9a8b-a2ab-59e6-89dd-64a1c18fca59"' in text


def test_sync_is_noop_when_already_in_sync(tmp_path: Path, _template_with_extra_deps: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    env = workspace_julia_env(ws)
    env.mkdir(parents=True)
    (env / "Project.toml").write_text(
        "[deps]\n"
        'Jutul = "c6b0b931-bd15-49f6-a31f-cf7d80eb5e81"\n'
        'CSV = "336ed68f-0bac-5ca0-87d4-7b16caf5d00b"\n'
        'Interpolations = "a98d9a8b-a2ab-59e6-89dd-64a1c18fca59"\n',
        encoding="utf-8",
    )

    assert add_listed_packages(_template_with_extra_deps, env, {}) == []


@pytest.fixture
def _template_with_path_source(tmp_path: Path) -> Path:
    """Template whose extra dep is a relative `[sources]` path (a warm-up package)."""
    template = tmp_path / "template"
    (template / "FooWarm" / "src").mkdir(parents=True)
    (template / "FooWarm" / "Project.toml").write_text('name = "FooWarm"\n', encoding="utf-8")
    (template / "Project.toml").write_text(
        "[deps]\n"
        'Jutul = "c6b0b931-bd15-49f6-a31f-cf7d80eb5e81"\n'
        'FooWarm = "11111111-1111-1111-1111-111111111111"\n'
        "\n[sources]\n"
        'FooWarm = {path = "FooWarm"}\n',
        encoding="utf-8",
    )
    return template


def test_a_package_makker_ships_is_named_where_the_machine_holds_it(
    tmp_path: Path, _template_with_path_source: Path
) -> None:
    # Regression: a path-sourced dep added without its `[sources]` entry makes
    # `Pkg.resolve` fail with "expected package ... registered".
    ws = tmp_path / "ws"
    ws.mkdir()
    env = workspace_julia_env(ws)
    env.mkdir(parents=True)
    (env / "Project.toml").write_text(
        '[deps]\nJutul = "c6b0b931-bd15-49f6-a31f-cf7d80eb5e81"\n',
        encoding="utf-8",
    )

    held = tmp_path / "held" / "FooWarm"
    added = add_listed_packages(_template_with_path_source, env, {"FooWarm": held})
    assert added == ["FooWarm"]

    project = tomllib.loads((env / "Project.toml").read_text(encoding="utf-8"))
    assert project["deps"]["FooWarm"] == "11111111-1111-1111-1111-111111111111"
    assert project["sources"]["FooWarm"] == {"path": held.as_posix()}  # where it lies
    assert not (env / "FooWarm").exists()  # not copied in


def test_env_declares_warm_packages_detects_the_makker_prefix(tmp_path: Path) -> None:
    env = tmp_path / "env"
    env.mkdir()
    proj = env / "Project.toml"

    proj.write_text('[deps]\nJutul = "c6b0b931-bd15-49f6-a31f-cf7d80eb5e81"\n', encoding="utf-8")
    assert not env_declares_warm_packages(env)

    proj.write_text(
        '[deps]\nMakkerJutulDarcy = "4b91d94b-bab6-4ec5-a649-083be1735a47"\n',
        encoding="utf-8",
    )
    assert env_declares_warm_packages(env)


# --- plugin package sources gate the launch precompile -------------------


def test_workspace_folder_keeps_itself_out_of_git(tmp_path: Path) -> None:
    from makker.workspace import ensure_workspace_dir, write_workspace_config

    write_workspace_config(WorkspaceConfig(plugins=("jutuldarcy",)), workspace=tmp_path)
    gitignore = tmp_path / ".makker" / ".gitignore"
    assert gitignore.read_text(encoding="utf-8") == "*\n"

    # Someone who wants to commit part of the folder edits the file; it is theirs then.
    gitignore.write_text("julia-env/\nsysimage/\n", encoding="utf-8")
    ensure_workspace_dir(tmp_path)
    assert gitignore.read_text(encoding="utf-8") == "julia-env/\nsysimage/\n"


def test_workspace_config_lists_plugins_and_reads_the_older_key(tmp_path: Path) -> None:

    write_workspace_config(
        WorkspaceConfig(
            plugins=("jutuldarcy", "opm", "~/plugins/viewer"),
            executables={"flow": "/opt/opm/bin/flow"},
        ),
        workspace=tmp_path,
    )
    path = tmp_path / ".makker" / "config.toml"
    assert path.read_text(encoding="utf-8") == (
        'plugins = ["jutuldarcy", "opm", "~/plugins/viewer"]\n\n'
        '[executables]\n"flow" = "/opt/opm/bin/flow"\n'
    )
    loaded = load_workspace_config(tmp_path)
    assert loaded.plugins == ("jutuldarcy", "opm", "~/plugins/viewer")
    assert loaded.executables == {"flow": "/opt/opm/bin/flow"}

    # A config written before the list names its one simulator under [workspace].
    path.write_text('[workspace]\nsimulator = "battmo"\n', encoding="utf-8")
    assert load_workspace_config(tmp_path).plugins == ("battmo",)


def test_a_project_toml_that_is_not_utf8_lists_no_packages(tmp_path: Path) -> None:
    (tmp_path / "Project.toml").write_bytes('authors = ["J\u00f8rgen"]\n'.encode("latin-1"))
    assert project_deps(tmp_path) == {}


@pytest.mark.parametrize("name", ["src/Pkg.jl", "Project.toml", "src/touch.js"])
def test_a_change_to_any_source_of_a_julia_package_counts(tmp_path: Path, name: str) -> None:
    # What a prepared environment is held up to date by: a script the package
    # reads into the page is a source like its code.
    source = tmp_path / name
    source.parent.mkdir(exist_ok=True)
    source.write_text("one", encoding="utf-8")
    before = package_source_digest(tmp_path)
    source.write_text("two", encoding="utf-8")
    assert package_source_digest(tmp_path) != before
