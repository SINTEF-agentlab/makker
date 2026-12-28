"""Finding plugin folders by name, and the plugins a list names.

Folders are looked for by name in the install, then among those installed
Python packages publish, then the user's data folder, then the project (last
wins); a project can also name one by its path. A folder that came with the
project is found without its Julia environment until the user agrees to it.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

from makker.paths import state_home
from makker.plugins.folder import (
    JULIA_ENV,
    MANIFEST,
    ORIGIN_BUNDLED,
    ORIGIN_INSTALLED,
    ORIGIN_PATH,
    ORIGIN_PROJECT,
    ORIGIN_USER,
    PluginError,
    PluginFolder,
    read_folder,
)
from makker.settings_files import SettingsFileError

PLUGINS_DIRNAME = "plugins"
BUNDLED_DIR = Path(__file__).resolve().parent / "bundled"
# The use of the programs on the computer: a folder like the others, but the user allows
# it in their settings, for every project, so it is on no list of plugins.
COMPUTER_USE = BUNDLED_DIR.parent / "computer_use"


def user_plugins_dir() -> Path:
    return state_home() / PLUGINS_DIRNAME


def project_plugins_dir(workspace: Path) -> Path:
    return workspace / ".makker" / PLUGINS_DIRNAME


def search_dirs(workspace: Path | None) -> list[tuple[Path, str]]:
    """Where named plugins are looked for, lowest precedence first. Without a
    ``workspace``, the places that are the same in every project."""
    found = [(BUNDLED_DIR, ORIGIN_BUNDLED), (user_plugins_dir(), ORIGIN_USER)]
    if workspace is not None:
        found.append((project_plugins_dir(workspace), ORIGIN_PROJECT))
    return found


def is_path(entry: str) -> bool:
    """Whether a config entry names a folder by its path, not a plugin by name."""
    return entry.startswith(("~", ".")) or "/" in entry or "\\" in entry


def _plugins_in(root: Path, origin: str) -> dict[str, PluginFolder]:
    found: dict[str, PluginFolder] = {}
    if not root.is_dir():
        return found
    for child in sorted(root.iterdir()):
        if child.is_dir() and not child.name.startswith((".", "_")):
            try:
                folder = read_folder(child, origin)
            except PluginError:
                continue
            found[folder.name] = folder
    return found


# What ships with Makker is the same for as long as the process runs.
_bundled = cache(_plugins_in)


def _installed() -> dict[str, PluginFolder]:
    """The folders installed packages publish, by name."""
    from makker.plugins.base import discover_folders

    found: dict[str, PluginFolder] = {}
    for path in discover_folders():
        try:
            folder = read_folder(path, ORIGIN_INSTALLED)
        except PluginError as exc:
            print(f"warning: skipping an installed plugin: {exc}", file=sys.stderr)
            continue
        found[folder.name] = folder
    return found


def _environment_item(name: str) -> str:
    """The item a folder's Julia environment is agreed to as, in ``makker.trust``."""
    return f"julia-env:{name}"


def _environment_digest(folder: Path) -> str:
    """What the Julia environment of the plugin in ``folder`` is made from, and
    what a session loads from it: every file of ``julia_env/`` and of the
    packages it names by a path, wherever they lie (a ``.git`` folder aside),
    and the ``[julia]`` table of ``plugin.toml``."""
    from makker.workspace import _declared_sources

    env = folder / JULIA_ENV
    sources = _declared_sources(env)
    by_path = [
        str(spec["path"])
        for spec in (sources.values() if isinstance(sources, dict) else ())
        if isinstance(spec, dict) and "path" in spec
    ]
    files: dict[str, dict[str, str]] = {}
    seen: dict[str, str] = {}  # each real folder, by where it was read
    for written in ("", *by_path):
        root, found = env / written, files.setdefault(written, {})
        # Links are followed, as they are when a package is copied to be compiled.
        for base, folders, names in os.walk(root, followlinks=True):
            here = Path(base).relative_to(root).as_posix()
            real = os.path.realpath(base)
            if real in seen:  # a link to a folder already read, which may be one above it
                found[here] = f"is {seen[real]}"
                folders.clear()
                continue
            seen[real] = f"{written}:{here}"
            # Julia compiles the files of a checkout, not its history. In name
            # order, so that the same folders are read the same way each time.
            folders[:] = sorted(name for name in folders if name != ".git")
            for path in (Path(base, name) for name in names):
                if path.is_file():
                    name = path.relative_to(root).as_posix()
                    found[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        loads = tomllib.loads((folder / MANIFEST).read_text(encoding="utf-8-sig")).get("julia")
    except (OSError, ValueError):
        loads = None
    made_from = json.dumps([files, loads], sort_keys=True, default=str)
    return hashlib.sha256(made_from.encode()).hexdigest()


def _held(folder: PluginFolder, workspace: Path | None) -> PluginFolder:
    """``folder`` as a session may use it. Making a Julia environment compiles
    its packages, which runs their code: a folder that came with the project
    is used without its environment until the user agrees to it."""
    if folder.julia_env is None or folder.trusted:
        return folder
    from makker.trust import is_trusted

    item, digest = _environment_item(folder.name), _environment_digest(folder.path)
    if workspace is not None and is_trusted(workspace, item, digest):
        return folder
    problem = (
        "its Julia environment is not used: the project brings it; "
        f"`makker plugins trust {folder.name}` agrees to it"
    )
    return replace(folder, julia_env=None, held_back=True, problems=(*folder.problems, problem))


def agree_to_environment(folder: PluginFolder, workspace: Path) -> None:
    """The user's yes to the Julia environment ``folder`` brings, as it is now."""
    from makker.trust import set_trusted

    if not folder.trusted and (folder.path / JULIA_ENV / "Project.toml").is_file():
        set_trusted(workspace, _environment_item(folder.name), _environment_digest(folder.path))


def available(workspace: Path | None = None) -> dict[str, PluginFolder]:
    """Every plugin that can be named here, by name."""
    found: dict[str, PluginFolder] = {}
    for root, origin in search_dirs(workspace):
        found.update((_bundled if origin == ORIGIN_BUNDLED else _plugins_in)(root, origin))
        if origin == ORIGIN_BUNDLED:
            found.update(_installed())
    return {name: _held(folder, workspace) for name, folder in found.items()}


def find(
    entry: str, workspace: Path | None = None, known: Mapping[str, PluginFolder] | None = None
) -> PluginFolder:
    """The plugin a config entry names. Raises ``PluginError`` when there is none.
    ``known`` is ``available(workspace)``, for a caller that asks more than once."""
    if entry == str(COMPUTER_USE):
        return read_folder(COMPUTER_USE, ORIGIN_BUNDLED)
    if is_path(entry):
        path = Path(entry).expanduser()
        base = workspace or Path.cwd()
        folder = read_folder(path if path.is_absolute() else base / path, ORIGIN_PATH)
        return _held(folder, workspace)
    folder = (available(workspace) if known is None else known).get(entry)
    if folder is None:
        for root, origin in search_dirs(workspace)[1:]:
            if (root / entry).is_dir():
                read_folder(root / entry, origin)  # says what is wrong with it
        raise PluginError(f"there is no plugin named `{entry}`")
    return folder


@dataclass(frozen=True)
class Loaded:
    """The plugins of a project: the folders, and the entries that are none."""

    folders: tuple[PluginFolder, ...] = ()
    problems: tuple[str, ...] = ()


def load(entries: Sequence[str], workspace: Path | None) -> Loaded:
    """The folders ``entries`` name, each once and in order, each followed by
    the ones it brings along.

    An entry that names nothing is a problem to report, never a session that fails.
    """
    known = available(workspace)
    folders: dict[str, PluginFolder] = {}
    problems: list[str] = []
    pending = list(entries)
    seen: set[str] = set()
    own: dict[str, str] = {}  # a folder inside one the user put in place: its origin
    while pending:
        entry = pending.pop(0)
        if entry in seen or entry in folders:
            continue
        seen.add(entry)
        try:
            if entry in own:
                folder = read_folder(Path(entry), own[entry])
            else:
                folder = find(entry, workspace, known)
        except PluginError as exc:
            problems.append(str(exc))
            continue
        if folder.name in folders:
            if (first := folders[folder.name].path).resolve() != folder.path.resolve():
                problems.append(f"{entry} is left out: the plugin named {folder.name} is {first}")
            continue
        folders[folder.name] = folder
        problems += [f"{folder.name}: {problem}" for problem in folder.problems]
        # A path it brings is from its own folder, not the project's.
        brought = [
            str((folder.path / Path(b).expanduser()).resolve()) if is_path(b) else b
            for b in folder.brings
        ]
        if folder.trusted:
            inside = folder.path.resolve()
            own.update({b: folder.origin for b in brought if Path(b).is_relative_to(inside)})
        pending[:0] = brought
    problems += _checkouts_held(folders, workspace)
    return Loaded(tuple(folders.values()), tuple(problems))


def _checkouts_held(folders: Mapping[str, PluginFolder], workspace: Path | None) -> list[str]:
    """What to say of each checkout the config names that waits for the user."""
    from makker.workspace import (
        checkouts,
        manifest_entries,
        resolve_julia_project,
    )

    try:
        found = checkouts(workspace) if workspace is not None else {}
    except SettingsFileError:
        return []  # said where the config is read for the session
    if not found:
        return []
    # One an earlier Makker developed before it asked is in use, not held.
    env = resolve_julia_project(workspace)
    developed = {
        (env / str(entry["path"])).resolve()
        for entry in manifest_entries(env).values()
        if "path" in entry
    }
    return [
        f"{name}: the checkout {source} the project's config names is not developed: "
        f"`makker plugins trust {name}` agrees to it"
        for name, (source, agreed) in found.items()
        if name in folders and not agreed and source not in developed
    ]


def project_plugins(workspace: Path) -> Loaded:
    """The plugins the project's config names, with the ones they bring."""
    from makker.workspace import load_workspace_config

    try:
        entries = load_workspace_config(workspace).plugins
    except Exception as exc:  # an unreadable config is reported where it is read
        print(f"warning: could not read this project's plugins: {exc}", file=sys.stderr)
        return Loaded()
    return load(entries, workspace)
