"""Plugins that have a Julia environment of their own.

A plugin folder with a ``julia_env/`` brings one: a ``Project.toml`` with its
packages and their bounds, which Julia resolves as a whole, and a warm-up
package that compiles the first solve ahead. Makker prepares it once per
machine, and a project's Julia environment holds the packages of every such
plugin on its list where they fit together.

Here such a plugin is found by name, as the ``Plugin`` the environment code
works with.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from makker.plugins import finding
from makker.plugins import folder as plugin_folder
from makker.plugins.base import Plugin
from makker.plugins.folder import PluginError, PluginFolder


def _folders(workspace: Path | None) -> dict[str, PluginFolder]:
    """Every plugin that can be named: Makker's own, the installed and the
    user's. With a ``workspace`` the project's too, and what its list names by
    path, each under its own name."""
    found = dict(finding.available(workspace))
    if workspace is not None:
        found.update((item.name, item) for item in finding.project_plugins(workspace).folders)
    return found


def by_name(workspace: Path | None = None) -> dict[str, Plugin]:
    """The plugins that have an environment, by name, in the order of their names."""
    found = sorted(_folders(workspace).items())
    return {name: plugin_folder.plugin(item) for name, item in found if item.julia_env is not None}


def names(workspace: Path | None = None) -> list[str]:
    """The names of the plugins that have an environment."""
    return list(by_name(workspace))


def find(entry: str, workspace: Path | None = None) -> Plugin | None:
    """The plugin ``entry`` names, by name or by its folder's path, when it has
    an environment. ``None`` for one without, and for a name that is nothing."""
    try:
        if finding.is_path(entry):
            item = finding.find(entry, workspace)
        else:
            item = _folders(workspace)[entry]
    except (PluginError, KeyError):
        return None
    return plugin_folder.plugin(item) if item.julia_env is not None else None


def get(name: str, workspace: Path | None = None) -> Plugin:
    found = find(name, workspace)
    if found is None:
        known = ", ".join(names(workspace))
        raise KeyError(f"no plugin named {name!r} has a Julia environment; known: {known}")
    return found


def packages(workspace: Path | None = None) -> dict[str, str]:
    """Each such plugin's own Julia package, to its name: a Julia project that
    has the package is that plugin's."""
    return {plugin.julia.package: name for name, plugin in by_name(workspace).items()}


def asked(entries: Sequence[str], workspace: Path) -> tuple[list[Plugin], list[Plugin]]:
    """The plugins whose Julia packages a project's list asks for: those of the
    list with an environment of their own (the ones another plugin brings
    included), and those whose environment a listed plugin asks for in the
    project's (``[julia] environment``) without being listed itself."""
    if not entries:
        return [], []
    folders = finding.load(entries, workspace).folders
    own = [plugin_folder.plugin(item) for item in folders if item.julia_env is not None]
    named = {item.name for item in folders}
    borrowed = {
        plugin.name: plugin
        for item in folders
        for plugin in borrowed_by(item, workspace)
        if plugin.name not in named
    }
    return own, list(borrowed.values())


def wanted(entries: Sequence[str], workspace: Path) -> list[Plugin]:
    """The plugins whose Julia packages a project's list asks for, in order."""
    own, borrowed = asked(entries, workspace)
    return [*own, *borrowed]


def of_project(
    entries: Sequence[str], workspace: Path, also: Sequence[Plugin] = ()
) -> list[Plugin]:
    """The plugins a project's Julia environment is made with: those of ``also``
    that bring Julia packages (the installed ones, say), then those its list
    asks for."""
    return [plugin for plugin in (*also, *wanted(entries, workspace)) if plugin.julia is not None]


def borrowed_by(folder: PluginFolder, workspace: Path | None = None) -> list[Plugin]:
    """The plugins whose Julia environment the folder asks for in the project's
    (``[julia] environment``), without those plugins joining the session. A
    name that has no environment is left out."""
    found = (find(name, workspace) for name in folder.julia_environments)
    return [plugin for plugin in found if plugin is not None]
