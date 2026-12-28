"""A list of plugins and changes to it: a project's, and a session's own.

A project's list is the ``plugins`` key of its config, and is where a new
session starts. A session keeps its own beside its trace, so a resumed
session has what it had and two sessions in one folder can differ. An entry
is a plugin by name, or a plugin folder by its path.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from makker.display import has_display
from makker.mcp_servers import trust_server
from makker.paths import tilde
from makker.plugins import environments, finding, requirements
from makker.plugins import folder as plugin_folder
from makker.plugins.folder import PluginError
from makker.user_config import load_user_config
from makker.workspace import change_workspace_config, load_workspace_config, read_toml

SESSION_FILE = "plugins.json"


@dataclass
class PluginControl:
    """What the agent's plugin tools act through, in a session whose list can change."""

    workspace: Path
    initial: tuple[str, ...] = ()  # the list the session starts with
    host: Any = None  # the ``SessionHost``, once the session has one
    # Reads again what can be added, for ``add_plugin``'s description; set by the tool.
    refresh: Any = None

    def entries(self) -> tuple[str, ...]:
        return self.host.plugin_entries if self.host is not None else self.initial


@dataclass(frozen=True)
class Offer:
    """One plugin that can be in a list: what to call it and what it is."""

    name: str
    label: str
    description: str
    origin: str = ""  # bundled, installed, user, project or path
    folder: str = ""  # the plugin's own name, which a path entry does not say
    julia: bool = False  # it has a Julia environment of its own


def project_list(workspace: Path, config: Any = None) -> tuple[str, ...]:
    """The list a new session in ``workspace`` starts with: the project's, or,
    where it has none, the plugin whose package the folder's own Julia project
    uses."""
    config = config or load_workspace_config(workspace)
    if config.plugins or config.plugins_chosen:
        return tuple(config.plugins)
    found = _used_by(workspace, environments.packages(workspace))
    return (found,) if found else ()


def with_settings(entries: tuple[str, ...]) -> tuple[str, ...]:
    """The layers of a session with the list ``entries``: its plugins, and what the
    user's settings give every session."""
    on = load_user_config().computer_use and has_display()
    return (*entries, str(finding.COMPUTER_USE)) if on else entries


def _used_by(workspace: Path, known: dict[str, str]) -> str | None:
    """The plugin whose package (``known``: package to plugin) the folder's own
    ``Project.toml`` lists, or is the source of."""
    data = read_toml(workspace / "Project.toml")
    deps = data.get("deps") or {}
    for package, name in known.items():
        if package in deps:
            return name
    return known.get(data.get("name"))


def put_on(workspace: Path, names: Sequence[str]) -> tuple[str, ...]:
    """Put each of ``names`` on the project's list, as `makker plugins add`
    does; the list. Raises ``PluginError`` for a name that is nothing.

    Adding a plugin is the user's yes to what it brings, unless it was named and
    the name is a folder the project came with: that one can stand in for a
    plugin the user knows, and waits for `makker plugins trust`."""
    entries = had = project_list(workspace)
    for name in names:
        entries = with_plugin(entries, name, workspace)
    if entries != had:
        for entry in entries[len(had) :]:
            item = finding.find(entry, workspace)
            if finding.is_path(entry) or item.origin != plugin_folder.ORIGIN_PROJECT:
                agree(workspace, item)
        save_project(workspace, entries)
    return entries


def layers(workspace: Path, entries: Sequence[str] | None = None) -> list:
    """The layers a session in ``workspace`` starts with from ``entries`` (the
    project's list), for whoever describes it before it runs."""
    config = load_workspace_config(workspace)
    if entries is None:
        entries = project_list(workspace, config)
    checked, _ = requirements.load_checked(tuple(entries), workspace, config.executables)
    return [plugin_folder.plugin(item, needs) for item, needs in checked]


def offers(workspace: Path, entries: tuple[str, ...] = ()) -> list[Offer]:
    """Every plugin that can be named here, and the folders ``entries`` name by path."""
    folders = dict(finding.available(workspace))
    for entry in entries:
        if finding.is_path(entry):
            try:
                found = finding.find(entry, workspace)
            except PluginError:
                continue
            # A folder on the list by its path is that plugin here, also when it
            # can be named: a project's own plugin, which the agent adds by path.
            folders.pop(found.name, None)
            folders[entry] = found
    return [
        Offer(
            name, item.label, item.description, item.origin, item.name, item.julia_env is not None
        )
        for name, item in folders.items()
    ]


def entry_for(target: str, workspace: Path) -> str:
    """How ``target`` is written in a list: a folder in the project by its path
    from there, so that the project can be moved or shared; any other by its full
    path, home shortened.

    A name that can be used here stays a name, also beside a folder called the same.
    A relative path is the workspace's, whatever folder the process is in.
    """
    if not finding.is_path(target) and (
        target in finding.available(workspace) or not _path(target, workspace).is_dir()
    ):
        return target
    return _folder_entry(target, workspace)


def _path(target: str, workspace: Path) -> Path:
    return workspace / Path(target).expanduser()  # an absolute path stays itself


def _folder_entry(target: str, workspace: Path) -> str:
    folder = _path(target, workspace).resolve()
    try:
        inside = folder.relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return tilde(folder)
    # A path, never a name: one without a slash is read as a plugin's name.
    return inside if "/" in inside and inside.startswith(".") else f"./{inside}"


def with_plugin(entries: tuple[str, ...], target: str, workspace: Path) -> tuple[str, ...]:
    """``entries`` with ``target`` added. Raises ``PluginError`` when it names nothing."""
    entry = entry_for(target, workspace)
    if entry in entries:
        return entries
    finding.find(entry, workspace)
    return (*entries, entry)


def entry_of(entries: tuple[str, ...], target: str, workspace: Path) -> str | None:
    """The entry of ``entries`` that ``target`` means: as it is written, or by
    the plugin's name or its folder (a project can list one by a relative path)."""
    for written in (target, _folder_entry(target, workspace)):
        if written in entries:
            return written
    wanted = _path(target, workspace).resolve()
    for entry in entries:
        try:
            folder = finding.find(entry, workspace)
        except PluginError:
            continue
        if target == folder.name or wanted == folder.path.resolve():
            return entry
    return None


def without_plugin(entries: tuple[str, ...], target: str, workspace: Path) -> tuple[str, ...]:
    """``entries`` without ``target``. Raises ``PluginError`` when it is not among them."""
    entry = entry_of(entries, target, workspace)
    if entry is None:
        loaded = finding.load(entries, workspace).folders
        # The folder it names, by the plugin's name or by its path.
        wanted = _path(target, workspace).resolve()
        folder = next((f.path.resolve() for f in loaded if f.name == target), wanted)
        for item in loaded:
            # A path another one brings is from that one's own folder.
            if target in item.brings or folder in (
                (item.path / Path(b).expanduser()).resolve()
                for b in item.brings
                if finding.is_path(b)
            ):
                raise PluginError(f"`{target}` comes with {item.label}, and goes when it does")
        raise PluginError(f"`{target}` is not among the plugins")
    return tuple(e for e in entries if e != entry)


def save_project(workspace: Path, entries: tuple[str, ...]) -> None:
    """Make ``entries`` the project's list: what its next session starts with."""
    with change_workspace_config(workspace) as data:
        data["plugins"] = list(entries)
        # A config from before the list names its one plugin here.
        data.pop("workspace", None)


def trust(workspace: Path, entry: str) -> None:
    """Agree to what the folder ``entry`` names brings. Adding it is the yes."""
    try:
        item = finding.find(entry, workspace)
    except PluginError:
        return
    agree(workspace, item)


def agree(workspace: Path, item: plugin_folder.PluginFolder) -> None:
    """Agree to what the folder brings to this machine: the MCP servers it
    starts and the Julia environment it has made. Not a checkout of its package
    the project's config names: only `makker plugins trust` agrees to that."""
    finding.agree_to_environment(item, workspace)
    for server in plugin_folder.server_entries(item, workspace):
        if not server.trusted:
            trust_server(workspace, server)


def servers(entries: tuple[str, ...], workspace: Path) -> list:
    """The MCP servers the folders ``entries`` name bring."""
    loaded = finding.load(entries, workspace)
    return [s for item in loaded.folders for s in plugin_folder.server_entries(item, workspace)]


def recorded(state_dir: Path) -> tuple[str, ...] | None:
    """The list a session keeps, or ``None`` for one from before it kept any."""
    try:
        listed = json.loads((state_dir / SESSION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return tuple(e for e in listed if isinstance(e, str)) if isinstance(listed, list) else None


def record(state_dir: Path, entries: tuple[str, ...]) -> None:
    (state_dir / SESSION_FILE).write_text(json.dumps(list(entries)), encoding="utf-8")
