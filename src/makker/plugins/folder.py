"""A plugin as a folder on disk, and what a session gets from it.

A plugin made for another agent works as it is, in either layout, and one
folder can have both:

- The Agent Plugins standard (agent-plugins.org): ``plugin.json``, ``skills/``
  and ``mcp.json``.
- Claude Code's: ``.claude-plugin/plugin.json``, ``skills/`` and ``.mcp.json``.

``plugin.toml`` adds what Makker has beyond that: requirements (executables,
Python and Julia packages), hints for the prompt, starter prompts, and other
plugins the folder brings along.

Folders are looked for by name in the install, then the user's data folder, then
the project (last wins); a project can also name one by its path.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from makker.paths import state_home

MANIFEST = "plugin.toml"
STANDARD_MANIFEST = Path("plugin.json")
CLAUDE_MANIFEST = Path(".claude-plugin") / "plugin.json"
STANDARD_SERVERS = "mcp.json"
PLUGINS_DIRNAME = "plugins"
BUNDLED_DIR = Path(__file__).resolve().parent / "bundled"

ORIGIN_BUNDLED = "bundled"
ORIGIN_USER = "user"
ORIGIN_PROJECT = "project"
ORIGIN_PATH = "path"
# Where the user put a folder themself, so what it brings needs no further yes.
TRUSTED_ORIGINS = frozenset({ORIGIN_BUNDLED, ORIGIN_USER})

# Parts of another agent's plugin Makker has no counterpart for. The standard
# keeps each client's own parts in a folder named after its domain.
_NOT_USED = ("commands", "agents", "hooks", "outputStyles", "lspServers", "monitors")
_CLIENT_FOLDER = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


class PluginError(ValueError):
    """A folder or name Makker cannot use as a plugin, with the reason."""


@dataclass(frozen=True)
class Executable:
    """A program a plugin needs on this machine."""

    name: str
    env: str = ""  # an environment variable that may hold its path
    hint: str = ""  # how to get it
    optional: bool = False


@dataclass(frozen=True)
class Requirement:
    """One thing a plugin needs, and whether it is there."""

    what: str
    ready: bool
    detail: str = ""  # where it was found, or how to get it
    optional: bool = False

    def line(self) -> str:
        state = "ready" if self.ready else ("not there (optional)" if self.optional else "missing")
        return f"{self.what}: {state}" + (f" ({self.detail})" if self.detail else "")


@dataclass(frozen=True)
class PluginFolder:
    """What one folder declares."""

    name: str
    path: Path
    origin: str = ORIGIN_PATH
    title: str = ""
    description: str = ""
    version: str = ""
    hints: str = ""
    example_prompts: tuple[str, ...] = ()
    skill_dirs: tuple[Path, ...] = ()
    servers: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    executables: tuple[Executable, ...] = ()
    python_packages: tuple[str, ...] = ()
    julia_packages: tuple[str, ...] = ()
    brings: tuple[str, ...] = ()  # other plugins that come with this one
    unused: tuple[str, ...] = ()  # plugin parts Makker does not use
    problems: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return self.title or self.name

    @property
    def trusted(self) -> bool:
        return self.origin in TRUSTED_ORIGINS


# ---------------------------------------------------------------------------
# Reading a folder.


def _strings(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(str(item) for item in value if isinstance(item, str) and item.strip())
    return ()


def _flat(value: Any) -> list[Any]:
    if isinstance(value, list):
        return [item for part in value for item in _flat(part)]
    return [value]


def _declared_servers(folder: Path, declared: Any, problems: list[str]) -> dict[str, Any]:
    """The MCP servers a manifest names: inline, or in files it points at."""
    from makker.mcp_servers import McpConfigError, read_servers

    servers: dict[str, Any] = {}
    for item in _flat(declared):
        if isinstance(item, dict):
            servers.update({str(k): v for k, v in item.items() if isinstance(v, dict)})
        elif isinstance(item, str):
            try:
                servers.update(read_servers(folder / item))
            except McpConfigError as exc:
                problems.append(str(exc))
    return servers


def read_folder(path: Path, origin: str = ORIGIN_PATH) -> PluginFolder:
    """The plugin in ``path``. Raises ``PluginError`` for a folder that is none."""
    from makker.mcp_servers import PROJECT_FILE

    folder = path.expanduser()
    if not folder.is_dir():
        raise PluginError(f"no such folder: {folder}")
    problems: list[str] = []
    manifest: dict[str, Any] = {}
    theirs: dict[str, Any] = {}  # another agent's manifest; the standard's wins
    if (folder / MANIFEST).is_file():
        try:
            manifest = tomllib.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PluginError(f"{folder / MANIFEST} cannot be read: {exc}") from exc
    for name in (CLAUDE_MANIFEST, STANDARD_MANIFEST):
        if not (folder / name).is_file():
            continue
        try:
            data = json.loads((folder / name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{name.as_posix()} cannot be read: {exc}")
            continue
        if isinstance(data, dict):
            theirs.update(data)

    skill_dirs = [folder / "skills", *(folder / p for p in _strings(theirs.get("skills")))]
    skill_dirs = [d for d in dict.fromkeys(skill_dirs) if d.is_dir()]
    # Claude Code's two places first, so the standard's file wins a shared name.
    servers = _declared_servers(folder, [PROJECT_FILE, theirs.get("mcpServers")], problems)
    servers.update(_declared_servers(folder, STANDARD_SERVERS, problems))
    if not (manifest or theirs or skill_dirs or servers):
        raise PluginError(
            f"{folder} is not a plugin: it has no {MANIFEST}, no plugin.json, no skills/ "
            "and no MCP servers"
        )

    executables = []
    for item in manifest.get("executable") or ():
        if isinstance(item, dict) and str(item.get("name") or "").strip():
            executables.append(
                Executable(
                    name=str(item["name"]).strip(),
                    env=str(item.get("env") or ""),
                    hint=str(item.get("hint") or ""),
                    optional=bool(item.get("optional")),
                )
            )
    hints = str(manifest.get("hints") or "")
    if hints_file := manifest.get("hints_file"):
        try:
            hints = (folder / str(hints_file)).read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"hints_file cannot be read: {exc}")
    unused = [part for part in _NOT_USED if part in theirs or (folder / part).is_dir()]
    unused += sorted(
        d.name for d in folder.iterdir() if d.is_dir() and _CLIENT_FOLDER.fullmatch(d.name)
    )
    return PluginFolder(
        name=str(manifest.get("name") or theirs.get("name") or folder.name).strip(),
        path=folder,
        origin=origin,
        title=str(manifest.get("title") or ""),
        description=str(manifest.get("description") or theirs.get("description") or ""),
        version=str(manifest.get("version") or theirs.get("version") or ""),
        hints=hints.strip(),
        example_prompts=_strings(manifest.get("example_prompts")),
        skill_dirs=tuple(skill_dirs),
        servers=servers,
        executables=tuple(executables),
        python_packages=_strings((manifest.get("python") or {}).get("packages")),
        julia_packages=_strings((manifest.get("julia") or {}).get("packages")),
        brings=_strings(manifest.get("plugins")),
        unused=tuple(unused),
        problems=tuple(problems),
    )


# ---------------------------------------------------------------------------
# Finding folders by name.


def user_plugins_dir() -> Path:
    return state_home() / PLUGINS_DIRNAME


def project_plugins_dir(workspace: Path) -> Path:
    return workspace / ".makker" / PLUGINS_DIRNAME


def search_dirs(workspace: Path) -> list[tuple[Path, str]]:
    """Where named plugins are looked for, lowest precedence first."""
    return [
        (BUNDLED_DIR, ORIGIN_BUNDLED),
        (user_plugins_dir(), ORIGIN_USER),
        (project_plugins_dir(workspace), ORIGIN_PROJECT),
    ]


def is_path(entry: str) -> bool:
    """Whether a config entry names a folder by its path, not a plugin by name."""
    return entry.startswith(("~", ".")) or "/" in entry or "\\" in entry


def available(workspace: Path) -> dict[str, PluginFolder]:
    """Every plugin that can be named here, by name."""
    found: dict[str, PluginFolder] = {}
    for root, origin in search_dirs(workspace):
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.is_dir() and not child.name.startswith((".", "_")):
                try:
                    folder = read_folder(child, origin)
                except PluginError:
                    continue
                found[folder.name] = folder
    return found


def find(entry: str, workspace: Path) -> PluginFolder:
    """The plugin a config entry names. Raises ``PluginError`` when there is none."""
    if is_path(entry):
        path = Path(entry).expanduser()
        return read_folder(path if path.is_absolute() else workspace / path, ORIGIN_PATH)
    folder = available(workspace).get(entry)
    if folder is None:
        raise PluginError(f"there is no plugin named `{entry}`")
    return folder


@dataclass(frozen=True)
class Loaded:
    """The plugins of a project: the folders, and the entries that are none."""

    folders: tuple[PluginFolder, ...] = ()
    problems: tuple[str, ...] = ()


def load(entries: Sequence[str], workspace: Path, *, skip: Sequence[str] = ()) -> Loaded:
    """The folders ``entries`` name, each once, with the ones they bring along.

    ``skip`` are names something else answers for (the simulators). An entry
    that names nothing is a problem to report, never a session that fails.
    """
    folders: dict[str, PluginFolder] = {}
    problems: list[str] = []
    pending = list(entries)
    seen: set[str] = set(skip)
    while pending:
        entry = pending.pop(0)
        if entry in seen or entry in folders:
            continue
        seen.add(entry)
        try:
            folder = find(entry, workspace)
        except PluginError as exc:
            problems.append(str(exc))
            continue
        if folder.name in folders:
            continue
        folders[folder.name] = folder
        problems += [f"{folder.name}: {problem}" for problem in folder.problems]
        pending += folder.brings
    return Loaded(tuple(folders.values()), tuple(problems))


# ---------------------------------------------------------------------------
# What a session gets from a folder.


def find_executable(executable: Executable, configured: Mapping[str, str]) -> str | None:
    """Where the program is: the project's setting, its variable, then ``PATH``."""
    for candidate in (configured.get(executable.name), os.environ.get(executable.env or " ")):
        if candidate:
            path = Path(candidate).expanduser()
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return shutil.which(executable.name)


def _python_package_installed(name: str, workspace: Path) -> bool:
    from makker.python.env import python_env_dir

    wanted = name.split("[")[0].strip().lower().replace("-", "_").replace(".", "_")
    env = python_env_dir(workspace)
    site_dirs = [*env.glob("lib/python*/site-packages"), env / "Lib" / "site-packages"]
    for site in site_dirs:
        if not site.is_dir():
            continue
        for info in site.glob("*.dist-info"):
            if (
                info.name.removesuffix(".dist-info")
                .rsplit("-", 1)[0]
                .lower()
                .replace("-", "_")
                .replace(".", "_")
                == wanted
            ):
                return True
    return False


def _julia_deps(workspace: Path) -> set[str]:
    from makker.workspace import resolve_julia_project

    try:
        project = resolve_julia_project(workspace) / "Project.toml"
        return set(tomllib.loads(project.read_text(encoding="utf-8")).get("deps") or {})
    except (OSError, ValueError):
        return set()


def requirements(
    folder: PluginFolder,
    workspace: Path,
    executables: Mapping[str, str] | None = None,
    *,
    julia: bool = True,
) -> list[Requirement]:
    """Each thing the folder needs, and whether this machine and project have it.
    ``julia=False`` is a project without a simulator, which has no Julia REPL."""
    found: list[Requirement] = []
    for executable in folder.executables:
        path = find_executable(executable, executables or {})
        how = (
            executable.hint
            or f"not on PATH; set its path with `makker plugins set {executable.name} <path>`"
        )
        found.append(
            Requirement(f"`{executable.name}`", path is not None, path or how, executable.optional)
        )
    for package in folder.python_packages:
        there = _python_package_installed(package, workspace)
        detail = "" if there else f"`%pip install {package}` in the Python REPL installs it"
        found.append(Requirement(f"Python package {package}", there, detail))
    deps = _julia_deps(workspace) if folder.julia_packages and julia else set()
    for package in folder.julia_packages:
        there = package in deps
        detail = "" if there else f'`Pkg.add("{package}")` in the Julia REPL installs it'
        if not julia:
            detail = "the project has no Julia REPL; a simulator in the project gives it one"
        found.append(Requirement(f"Julia package {package}", there, detail))
    return found


def prompt_fragment(folder: PluginFolder, needs: Sequence[Requirement]) -> str:
    """The folder's section of the system prompt: what it is, its hints, what it needs."""
    parts = [f"## {folder.label}"]
    if folder.description:
        parts.append(folder.description)
    if folder.hints:
        parts.append(folder.hints)
    if needs:
        lines = "\n".join(f"- {need.line()}" for need in needs)
        parts.append(f"What it needs on this machine:\n{lines}")
    return "\n\n".join(parts) if len(parts) > 1 else ""


def server_entries(folder: PluginFolder, workspace: Path) -> list[Any]:
    """The folder's MCP servers as entries, each able to name the folder it lives in.

    A folder the user put in place themself is trusted. One that came with the
    project asks, as the project's own ``.mcp.json`` does.
    """
    from makker.mcp_servers import (
        ORIGIN_PLUGIN,
        ServerEntry,
        is_trusted,
        trust_item,
    )
    from makker.mcp_servers import ORIGIN_PROJECT as SERVER_FROM_PROJECT

    # The plugin's own folder, and one that is its to write in and outlives an
    # update: under the standard's names and under Claude Code's.
    data = state_home() / "plugin-data" / folder.name
    if folder.servers:
        data.mkdir(parents=True, exist_ok=True)
    variables = {
        "PLUGIN_ROOT": str(folder.path),
        "PLUGIN_DATA": str(data),
        "CLAUDE_PLUGIN_ROOT": str(folder.path),
        "CLAUDE_PLUGIN_DATA": str(data),
    }
    return [
        ServerEntry(
            name=name,
            config=config,
            origin=ORIGIN_PLUGIN if folder.trusted else SERVER_FROM_PROJECT,
            path=folder.path,
            variables=variables,
            trusted=folder.trusted or is_trusted(workspace, trust_item(name), config),
        )
        for name, config in folder.servers.items()
    ]


def plugin(folder: PluginFolder, needs: Sequence[Requirement]) -> Any:
    """The folder as a layer of the agent: its skills and its section of the prompt."""
    from makker.plugins.base import Plugin

    return Plugin(
        name=f"plugin:{folder.name}",
        skill_dirs=tuple((str(path), folder.label) for path in folder.skill_dirs),
        prompt_fragment=prompt_fragment(folder, needs),
    )


def project_plugins(workspace: Path) -> Loaded:
    """The folder plugins the project's config names (simulators left out)."""
    from makker.simulators import registry
    from makker.workspace import load_workspace_config

    try:
        entries = load_workspace_config(workspace).plugins
    except Exception as exc:  # an unreadable config is reported where it is read
        print(f"warning: could not read this project's plugins: {exc}", file=sys.stderr)
        return Loaded()
    return load(entries, workspace, skip=registry.names())
