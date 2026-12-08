"""Plugins with a Julia environment of their own are found among the plugin folders."""

from __future__ import annotations

import importlib.metadata
from pathlib import Path

import pytest

from makker.plugins import environments
from makker.plugins import folder as plugin_folder
from makker.plugins.base import Plugin

SHIPPED = ("battmo", "fimbul", "jutuldarcy", "mocca")


def _folder(root: Path, name: str, *, package: str = "MySim") -> Path:
    folder = root / name
    (folder / "julia_env").mkdir(parents=True)
    (folder / "julia_env" / "Project.toml").write_text("[deps]\n", encoding="utf-8")
    manifest = f'name = "{name}"\ntitle = "{name.title()}"\n'
    if package:
        manifest += f'[julia]\npackage = "{package}"\n'
    (folder / "plugin.toml").write_text(manifest, encoding="utf-8")
    return folder


def _publish(monkeypatch, *published: object) -> None:
    """Make installed packages publish ``published`` under the plugin entry point."""
    from makker.plugins import base

    monkeypatch.setattr(base, "_published", lambda: tuple(("ep", item) for item in published))


def test_the_shipped_ones_are_found() -> None:
    assert set(SHIPPED) <= set(environments.names())
    assert environments.names() == sorted(environments.names())


def test_get_returns_the_plugin_with_its_environment() -> None:
    plugin = environments.get("jutuldarcy")
    assert isinstance(plugin, Plugin)
    assert (plugin.name, plugin.label) == ("jutuldarcy", "JutulDarcy")
    assert plugin.julia.imports == ("Jutul", "JutulDarcy")
    assert plugin.julia.package == "JutulDarcy"
    assert plugin.julia.warm_package == "MakkerJutulDarcy"
    assert (plugin.julia.env / "Project.toml").is_file()
    assert plugin.hints and plugin.review_hints and plugin.example_prompts


def test_a_plugin_without_an_environment_is_none() -> None:
    assert "opm" in plugin_folder.available()
    assert environments.find("opm") is None
    assert "opm" not in environments.names()
    with pytest.raises(KeyError, match="does-not-exist"):
        environments.get("does-not-exist")


def test_the_package_defaults_to_the_last_import(tmp_path: Path) -> None:
    folder = _folder(tmp_path, "mysim", package="")
    (folder / "plugin.toml").write_text(
        'name = "mysim"\n[julia]\nimports = ["Base1", "MySim"]\n', encoding="utf-8"
    )
    read = plugin_folder.read_folder(folder)
    assert (read.julia_imports, read.julia_package) == (("Base1", "MySim"), "MySim")


def test_an_environment_without_a_package_is_reported_and_left_out(tmp_path: Path) -> None:
    read = plugin_folder.read_folder(_folder(tmp_path, "mysim", package=""))
    assert read.julia_env is None
    assert any("[julia] package" in problem for problem in read.problems)


def test_a_folder_of_your_own_has_its_environment_once_you_agree(tmp_path: Path) -> None:
    from makker.plugins import listing

    workspace = tmp_path / "project"
    by_path = _folder(tmp_path, "mysim")
    theirs = _folder(workspace / ".makker" / "plugins", "theirs", package="Theirs")
    mine = _folder(plugin_folder.user_plugins_dir(), "mine", package="Mine")

    # One the user put in their own folder is theirs to use.
    assert environments.get("mine").julia.env == mine / "julia_env"
    # One that came with the project is a plugin without its environment:
    # making it compiles its packages, which runs their code.
    assert environments.find(str(by_path), workspace) is None
    assert "theirs" not in environments.names(workspace)
    [problem] = plugin_folder.find("theirs", workspace).problems
    assert problem.endswith("`makker plugins trust theirs` agrees to it")
    # The agent is told too, among what it needs.
    held = plugin_folder.find("theirs", workspace)
    needs = plugin_folder.plugin(held, plugin_folder.requirements(held, workspace)).needs
    assert needs == (
        "Julia packages: missing (used once the user agrees: `makker plugins trust theirs`)",
    )

    # Adding it, or `makker plugins trust`, is the yes, for this project.
    listing.trust(workspace, str(by_path))
    listing.trust(workspace, "theirs")
    assert environments.get(str(by_path), workspace).julia.package == "MySim"
    assert environments.packages(workspace)["Theirs"] == "theirs"
    wanted = environments.wanted(("opm", "theirs"), workspace)
    assert [plugin.name for plugin in wanted] == ["theirs", "jutuldarcy"]
    assert "theirs" not in environments.names() and "theirs" not in environments.names(tmp_path)

    # A changed environment asks again.
    (theirs / "julia_env" / "Project.toml").write_text("[deps]\n[compat]\n", encoding="utf-8")
    assert "theirs" not in environments.names(workspace)


def _with_a_package_beside(workspace: Path) -> Path:
    """A project's plugin whose environment names a package beside ``julia_env/``."""
    theirs = _folder(workspace / ".makker" / "plugins", "theirs", package="Theirs")
    (theirs / "Warm" / "src").mkdir(parents=True)
    (theirs / "Warm" / "src" / "Warm.jl").write_text("module Warm end\n", encoding="utf-8")
    (theirs / "julia_env" / "Project.toml").write_text(
        '[deps]\n\n[sources]\nWarm = {path = "../Warm"}\n', encoding="utf-8"
    )
    return theirs


def test_the_yes_to_an_environment_is_for_all_it_is_made_from(tmp_path: Path) -> None:
    """A package the environment names by a path beside it is compiled with it,
    and ``plugin.toml`` says what a session loads: both are agreed to as they are."""
    from makker.plugins import listing

    workspace = tmp_path / "project"
    theirs = _with_a_package_beside(workspace)

    def agreed() -> bool:
        return "theirs" in environments.names(workspace)

    listing.trust(workspace, "theirs")
    assert agreed()
    (theirs / "Warm" / "src" / "Warm.jl").write_text("module Warm; run(`x`); end\n")
    assert not agreed()

    listing.trust(workspace, "theirs")
    assert agreed()
    manifest = 'name = "theirs"\n[julia]\npackage = "Theirs"\n'
    (theirs / "plugin.toml").write_text(manifest + 'warm_package = "Warm"\n', encoding="utf-8")
    assert not agreed()

    # What the plugin says of itself beside that is no part of the environment.
    listing.trust(workspace, "theirs")
    (theirs / "plugin.toml").write_text(
        'hints = "x"\n' + manifest + 'warm_package = "Warm"\n', encoding="utf-8"
    )
    assert agreed()

    # A linked folder is copied with the package it lies in, so it counts as well.
    (tmp_path / "linked").mkdir()
    (tmp_path / "linked" / "more.jl").write_text("1\n", encoding="utf-8")
    try:
        (theirs / "Warm" / "src" / "more").symlink_to(tmp_path / "linked", True)
    except OSError:  # Windows, without the right to make links
        return
    listing.trust(workspace, "theirs")
    assert agreed()
    (tmp_path / "linked" / "more.jl").write_text("2\n", encoding="utf-8")
    assert not agreed()


def test_a_link_back_up_a_packages_folder_is_followed_no_further(
    tmp_path: Path, monkeypatch
) -> None:
    theirs = _with_a_package_beside(tmp_path)
    before = plugin_folder._environment_digest(theirs)
    try:
        (theirs / "Warm" / "src" / "up").symlink_to(theirs / "Warm", True)
    except OSError:
        pytest.skip("this system does not let the test make a link")
    read: list[str] = []
    read_bytes = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: read.append(self.name) or read_bytes(self))
    # Each folder is read once, however the links lead back to it, and the link counts.
    assert plugin_folder._environment_digest(theirs) != before
    assert sorted(read) == ["Project.toml", "Warm.jl"]


def test_the_history_of_a_package_named_by_a_path_is_not_read(tmp_path: Path) -> None:
    theirs = _with_a_package_beside(tmp_path)
    (theirs / "Warm" / ".git" / "objects").mkdir(parents=True)
    (theirs / "Warm" / ".git" / "objects" / "ab").write_bytes(b"1")
    agreed_to = plugin_folder._environment_digest(theirs)
    # Julia compiles the files of a checkout, not what it has recorded of them.
    (theirs / "Warm" / ".git" / "objects" / "ab").write_bytes(b"2")
    assert plugin_folder._environment_digest(theirs) == agreed_to
    (theirs / "Warm" / "src" / "Warm.jl").write_text("module Warm; f() = 1; end\n")
    assert plugin_folder._environment_digest(theirs) != agreed_to


def test_an_installed_package_can_ship_one(tmp_path: Path, monkeypatch) -> None:
    _publish(monkeypatch, _folder(tmp_path, "mysim"))
    assert "mysim" in environments.names()
    assert plugin_folder.available()["mysim"].trusted


def test_an_installed_one_replaces_a_shipped_one_of_the_same_name(
    tmp_path: Path, monkeypatch
) -> None:
    _publish(monkeypatch, _folder(tmp_path, "jutuldarcy", package="MyDarcy"))
    assert environments.get("jutuldarcy").julia.package == "MyDarcy"


def test_a_published_path_that_is_no_plugin_is_skipped(tmp_path: Path, monkeypatch, capsys) -> None:
    _publish(monkeypatch, tmp_path / "missing")
    assert set(SHIPPED) <= set(environments.names())
    assert "skipping an installed plugin" in capsys.readouterr().err


def test_a_broken_entry_point_is_skipped(monkeypatch, capsys) -> None:
    from makker.plugins import base

    class _Broken:
        name = "brokensim"

        def load(self):
            raise RuntimeError("boom")

    class _Wrong:
        name = "wrong"

        def load(self):
            return 3

    base._published.cache_clear()
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda group: [_Broken(), _Wrong()])
    try:
        assert base.discover_plugins() == [] and base.discover_folders() == []
    finally:
        base._published.cache_clear()
    err = capsys.readouterr().err
    assert "brokensim" in err and "boom" in err
    assert "not a Plugin or a plugin folder's path" in err


@pytest.mark.parametrize("name", SHIPPED)
def test_env_template_declares_the_web_plotting_backend(name: str) -> None:
    """Every shipped environment resolves WGLMakie and Bonito alongside its packages.

    They have to be deps of the same environment, not of a second one stacked on
    top: Julia resolves each environment independently, so a standalone resolve
    picks the newest Makie and HTTP rather than the ones the plugin's stack
    pins, and whichever environment comes first in the load path then wins for
    every package both provide. The packages that lost the tie are left running
    against versions they were never compiled for.
    """

    import tomllib

    template = environments.get(name).julia.env / "Project.toml"
    deps = tomllib.loads(template.read_text(encoding="utf-8")).get("deps", {})
    assert {"WGLMakie", "Bonito"} <= set(deps), f"{name} env template is missing web backends"
