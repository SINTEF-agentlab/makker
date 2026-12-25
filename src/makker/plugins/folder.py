"""A plugin as a folder on disk, and what a session gets from it.

A plugin made for another agent works as it is, in either layout, and one
folder can have both:

- The Agent Plugins standard (agent-plugins.org): ``plugin.json``, ``skills/``
  and ``mcp.json``.
- Claude Code's: ``.claude-plugin/plugin.json``, ``skills/`` and ``.mcp.json``.

``plugin.toml`` adds what Makker has beyond that: requirements (executables,
Python and Julia packages), hints for the prompt, starter prompts, and other
plugins the folder brings along. A folder with a ``julia_env/`` has a Julia
environment of its own (see ``makker.plugins.environments``).

Folders are looked for by name in the install, then among those installed
Python packages publish, then the user's data folder, then the project (last
wins); a project can also name one by its path.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Any

from makker.paths import state_home
from makker.settings_files import SettingsFileError
from makker.workspace import project_deps

MANIFEST = "plugin.toml"
STANDARD_MANIFEST = Path("plugin.json")
CLAUDE_MANIFEST = Path(".claude-plugin") / "plugin.json"
STANDARD_SERVERS = "mcp.json"
JULIA_ENV = "julia_env"
# What a folder's own Julia environment is called among what it needs.
OWN_ENVIRONMENT = "Julia packages"
PLUGINS_DIRNAME = "plugins"
BUNDLED_DIR = Path(__file__).resolve().parent / "bundled"

ORIGIN_BUNDLED = "bundled"
ORIGIN_INSTALLED = "installed"  # shipped by an installed Python package
ORIGIN_USER = "user"
ORIGIN_PROJECT = "project"
ORIGIN_PATH = "path"
# Where the user put a folder themself, so what it brings needs no further yes.
TRUSTED_ORIGINS = frozenset({ORIGIN_BUNDLED, ORIGIN_INSTALLED, ORIGIN_USER})

# Parts of another agent's plugin Makker has no counterpart for. The standard
# keeps each client's own parts in a folder named after its domain.
_NOT_USED = ("commands", "agents", "hooks", "outputStyles", "lspServers", "monitors")
_CLIENT_FOLDER = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
# A plugin's name is also a folder's name, on every system: its Julia
# environment and its data are kept under it.
_NAME = re.compile(r"[^\W_](?:[\w .-]*[^\W_])?")
# A Julia package, or a module in one: what `[julia]` names goes into `using`
# and `import` statements as it is written.
_JULIA_NAME = re.compile(r"[^\W\d]\w*(?:\.[^\W\d]\w*)*")


class PluginError(ValueError):
    """A folder or name Makker cannot use as a plugin, with the reason."""


class AgentCanAdd(PluginError):
    """A plugin the user cannot add now and the agent can: adding it starts Julia
    again, and the agent saves what the REPL holds first."""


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
    kind: str = ""  # "program", "package", or "" for anything else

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
    hints: str = ""
    example_prompts: tuple[str, ...] = ()
    skill_dirs: tuple[Path, ...] = ()
    servers: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    executables: tuple[Executable, ...] = ()
    python_packages: tuple[str, ...] = ()
    julia_packages: tuple[str, ...] = ()
    # Plugins whose Julia environment the project's is made with, without the
    # plugin itself joining the session.
    julia_environments: tuple[str, ...] = ()
    # A Julia environment of its own: ``julia_env/`` in the folder (the packages
    # with their bounds, and its warm-up package), what a session loads from it,
    # and the package the plugin is for.
    julia_env: Path | None = None
    julia_imports: tuple[str, ...] = ()
    julia_package: str = ""
    warm_package: str = ""
    review_hints: str = ""  # plausible ranges, for the session reviewer
    brings: tuple[str, ...] = ()  # other plugins that come with this one
    unused: tuple[str, ...] = ()  # plugin parts Makker does not use
    problems: tuple[str, ...] = ()
    held_back: bool = False  # its Julia environment waits for the user's yes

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


def _own(folder: Path, given: str, what: str, problems: list[str]) -> Path | None:
    """``given``, a path a manifest names, as a file of the plugin's folder.

    None, with a problem, when it leads out of the folder: an absolute path, a
    `..`, or a link to elsewhere. A plugin can come with a cloned project, and
    what it names is read into the agent's prompt, so it reads only its own files.
    """
    path = folder / given
    try:
        if path.resolve().is_relative_to(folder.resolve()):
            return path
    except (OSError, RuntimeError):  # a link loop
        pass
    problems.append(f"{what} is not used: {given} is outside the plugin's folder")
    return None


def _declared_servers(folder: Path, declared: Any, problems: list[str]) -> dict[str, Any]:
    """The MCP servers a manifest names: inline, or in files it points at."""
    from makker.mcp_servers import read_servers
    from makker.settings_files import SettingsFileError

    servers: dict[str, Any] = {}
    for item in _flat(declared):
        if isinstance(item, dict):
            servers.update({str(k): v for k, v in item.items() if isinstance(v, dict)})
        elif isinstance(item, str) and (path := _own(folder, item, "mcpServers", problems)):
            try:
                servers.update(read_servers(path))
            except SettingsFileError as exc:
                problems.append(str(exc))
    return servers


def _part(folder: Path, manifest: Mapping[str, Any], key: str, kind: type) -> Any:
    """A table of ``plugin.toml``, or a list of them: empty where it has none."""
    value = manifest.get(key, kind())
    if not isinstance(value, kind):
        written = f"a table (`[{key}]`)" if kind is dict else f"a list of tables (`[[{key}]]`)"
        raise PluginError(f"{folder / MANIFEST} cannot be used: `{key}` is not {written}")
    return value


def _julia_names(folder: Path, key: str, names: Sequence[str]) -> None:
    """Refuse what ``[julia] key`` names when Julia would not read it as one name."""
    for name in names:
        if name and not _JULIA_NAME.fullmatch(name):
            raise PluginError(
                f"{folder / MANIFEST} cannot be used: `[julia] {key}` names `{name}`, which is "
                "not the name of a Julia package or of a module in one (`Mine`, `Mine.Sub`)"
            )


def _name(folder: Path, declared: Any) -> str:
    """The plugin's name: the one its manifest gives, or its folder's."""
    from makker.julia.prepared import BASE

    name = str(declared or folder.name).strip()
    # The base environment lies beside the plugins', where capitals may not count.
    if not _NAME.fullmatch(name) or name.casefold() == BASE:
        raise PluginError(
            f"{folder} cannot be named `{name}`: a plugin's name (`name` in its {MANIFEST}) "
            "has only letters, digits, spaces, `.`, `_` and `-`, begins and ends with a "
            f"letter or a digit, and is not `{BASE}`"
        )
    return name


def read_folder(path: Path, origin: str = ORIGIN_PATH) -> PluginFolder:
    """The plugin in ``path``. Raises ``PluginError`` for a folder that is none."""
    from makker.mcp_servers import PROJECT_FILE, serves_makker

    folder = path.expanduser()
    if not folder.is_dir():
        raise PluginError(f"no such folder: {folder}")
    problems: list[str] = []
    manifest: dict[str, Any] = {}
    theirs: dict[str, Any] = {}  # another agent's manifest; the standard's wins
    if (folder / MANIFEST).is_file():
        try:
            manifest = tomllib.loads((folder / MANIFEST).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise PluginError(f"{folder / MANIFEST} cannot be read: {exc}") from exc
    for name in (CLAUDE_MANIFEST, STANDARD_MANIFEST):
        if not (folder / name).is_file():
            continue
        try:
            data = json.loads((folder / name).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            problems.append(f"{name.as_posix()} cannot be read: {exc}")
            continue
        if isinstance(data, dict):
            theirs.update(data)

    skill_dirs = [_own(folder, p, "skills", problems) for p in _strings(theirs.get("skills"))]
    if (folder / "skills").is_dir():
        skill_dirs.insert(0, _own(folder, "skills", "skills", problems))
    skill_dirs = [d for d in dict.fromkeys(skill_dirs) if d is not None and d.is_dir()]
    # Claude Code's two places first, so the standard's file wins a shared name.
    servers = _declared_servers(folder, [PROJECT_FILE, theirs.get("mcpServers")], problems)
    servers.update(_declared_servers(folder, STANDARD_SERVERS, problems))
    # Makker itself, which a folder names for another agent to start.
    servers = {name: config for name, config in servers.items() if not serves_makker(config)}
    if not (manifest or theirs or skill_dirs or servers):
        raise PluginError(
            f"{folder} is not a plugin: it has no {MANIFEST}, no plugin.json, no skills/ "
            "and no MCP servers"
        )

    executables = []
    for item in _part(folder, manifest, "executable", list):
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
    hints_file = str(manifest.get("hints_file") or "")
    if hints_file and (path := _own(folder, hints_file, "hints_file", problems)):
        try:
            hints = path.read_text(encoding="utf-8-sig")
        except (OSError, ValueError) as exc:
            problems.append(f"hints_file cannot be read: {exc}")
    julia = _part(folder, manifest, "julia", dict)
    imports = _strings(julia.get("imports"))
    package = str(julia.get("package") or (imports[-1] if imports else "")).strip()
    warm_package = str(julia.get("warm_package") or "").strip()
    _julia_names(folder, "imports", imports)
    _julia_names(folder, "package", (package,))
    _julia_names(folder, "warm_package", (warm_package,))
    julia_env: Path | None = folder / JULIA_ENV
    if not (folder / JULIA_ENV / "Project.toml").is_file():
        julia_env = None
    elif not package:
        problems.append(f"{JULIA_ENV}/ is not used: {MANIFEST} names no `[julia] package`")
        julia_env = None
    unused = [part for part in _NOT_USED if part in theirs or (folder / part).is_dir()]
    unused += sorted(
        d.name for d in folder.iterdir() if d.is_dir() and _CLIENT_FOLDER.fullmatch(d.name)
    )
    return PluginFolder(
        name=_name(folder, manifest.get("name") or theirs.get("name")),
        path=folder,
        origin=origin,
        title=str(manifest.get("title") or ""),
        description=str(manifest.get("description") or theirs.get("description") or ""),
        hints=hints.strip(),
        example_prompts=_strings(manifest.get("example_prompts")),
        skill_dirs=tuple(skill_dirs),
        servers=servers,
        executables=tuple(executables),
        python_packages=_strings(_part(folder, manifest, "python", dict).get("packages")),
        julia_packages=_strings(julia.get("packages")),
        julia_environments=_strings(julia.get("environment")),
        julia_env=julia_env,
        julia_imports=imports or ((package,) if julia_env else ()),
        julia_package=package if julia_env else "",
        warm_package=warm_package if julia_env else "",
        review_hints=str(manifest.get("review_hints") or "").strip(),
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


# ---------------------------------------------------------------------------
# What a session gets from a folder.


def find_executable(executable: Executable, configured: Mapping[str, str]) -> str | None:
    """Where the program is: the project's setting, the machine's (``makker
    plugins set``), its variable, then ``PATH``."""
    from makker.user_config import load_user_config

    try:
        machine = load_user_config().executables.get(executable.name)
    except SettingsFileError:
        machine = None
    name = executable.name
    for candidate in (configured.get(name), machine, os.environ.get(executable.env or " ")):
        if candidate:
            path = Path(candidate).expanduser()
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return shutil.which(executable.name)


def _python_package_installed(name: str, workspace: Path) -> bool:
    from makker.python.env import python_env_dir

    def norm(text: str) -> str:
        return text.lower().replace("-", "_").replace(".", "_")

    # The name alone, without extras, a version or a marker: ``numpy[x]>=2``.
    wanted = norm(re.match(r"\s*([\w.-]*)", name).group(1))
    env = python_env_dir(workspace)
    site_dirs = [*env.glob("lib/python*/site-packages"), env / "Lib" / "site-packages"]
    for site in site_dirs:
        if not site.is_dir():
            continue
        for info in site.glob("*.dist-info"):
            if norm(info.name.removesuffix(".dist-info").rsplit("-", 1)[0]) == wanted:
                return True
    return False


def borrowed(folder: PluginFolder, workspace: Path | None = None) -> list[Any]:
    """The plugins whose Julia environment the folder asks for in the project's
    (``[julia] environment``), without those plugins joining the session. A
    name that has no environment is left out."""
    from makker.plugins import environments

    found = (environments.find(name, workspace) for name in folder.julia_environments)
    return [plugin for plugin in found if plugin is not None]


def _coming(folder: PluginFolder, workspace: Path, project: Path) -> set[str]:
    """The packages the project's Julia environment (in ``project``) gets when
    Makker makes it, at the first Julia call: those of the environments the
    folder borrows. Empty once there is an environment."""
    if (project / "Project.toml").is_file():
        return set()
    return {
        name for plugin in borrowed(folder, workspace) for name in project_deps(plugin.julia.env)
    }


def load_checked(
    entries: Sequence[str],
    workspace: Path,
    executables: Mapping[str, str] | None = None,
    *,
    julia: bool = True,
) -> tuple[list[tuple[PluginFolder, list[Requirement]]], tuple[str, ...]]:
    """The folders ``entries`` name (:func:`load`), each with what it needs
    (:func:`requirements`), and the entries that name nothing."""
    found = load(entries, workspace)
    checked = [
        (item, requirements(item, workspace, executables, julia=julia)) for item in found.folders
    ]
    return checked, found.problems


def requirements(
    folder: PluginFolder,
    workspace: Path,
    executables: Mapping[str, str] | None = None,
    *,
    julia: bool = True,
) -> list[Requirement]:
    """Each thing the folder needs, and whether this machine and project have it.
    ``julia=False`` is a session with no Julia REPL: no Julia on the machine."""
    from makker.workspace import resolve_julia_project

    found: list[Requirement] = []
    for executable in folder.executables:
        path = find_executable(executable, executables or {})
        how = (
            executable.hint
            or f"not on PATH; set its path with `makker plugins set {executable.name} <path>`"
        )
        there = path is not None
        found.append(
            Requirement(f"`{executable.name}`", there, path or how, executable.optional, "program")
        )
    for package in folder.python_packages:
        there = _python_package_installed(package, workspace)
        detail = "" if there else f"`%pip install {package}` in the Python REPL installs it"
        found.append(Requirement(f"Python package {package}", there, detail, kind="package"))
    from makker.julia import prepared

    # The packages of the environment the plugin's Julia runs in: one of its own
    # where its packages did not fit beside the project's, else the project's.
    apart = prepared.apart(workspace).get(folder.name) if julia else None
    project = apart or resolve_julia_project(workspace)
    deps = set(project_deps(project)) if julia else set()
    coming = _coming(folder, workspace, project) if folder.julia_packages and julia else set()
    for package in folder.julia_packages:
        # ``Name@4`` names the version to ask for: left to itself, Pkg takes
        # whichever version fits what the environment has, however old.
        name, _, version = (part.strip() for part in package.partition("@"))
        add = f'Pkg.add(name="{name}", version="{version}")' if version else f'Pkg.add("{name}")'
        there = name in deps or name in coming
        detail = "" if there else f"`{add}` in the Julia REPL installs it"
        if name in coming:
            detail = "comes with the project's Julia environment, made at the first Julia call"
        if not julia:
            detail = "the session has no Julia REPL; `makker setup` fetches Julia"
        found.append(Requirement(f"Julia package {name}", there, detail, kind="package"))
    from makker.plugins import environments

    if folder.julia_env is not None and julia:
        from makker.workspace import resolved_package_version, user_owns_root_project

        # A project's own root environment is the user's: Makker adds nothing to it.
        own = apart is None and user_owns_root_project(workspace)
        there = folder.julia_package in deps
        if there:
            package = folder.julia_package
            version = resolved_package_version(project, package)
            detail = f"{package} {version}, " if version else ""
            detail += (
                f"in its own Julia environment, {apart}"
                if apart
                else ("in this project's Julia environment")
            )
            if not own and prepared.outdated(project):
                detail += ", which the next session brings up to date for this Makker"
        elif own:
            detail = f'`Pkg.add("{folder.julia_package}")` in the Julia REPL adds it to the project'
        else:
            detail = "comes with the project's Julia environment when a session starts"
            plugin = environments.find(folder.name, workspace)
            if plugin is not None and not prepared.ready(plugin):
                detail += (
                    ", compiled for this machine first, in minutes; "
                    f"`makker setup --with {folder.name}` does that ahead"
                )
        found.append(Requirement(OWN_ENVIRONMENT, there or not own, detail))
    if folder.held_back:
        detail = f"used once the user agrees: `makker plugins trust {folder.name}`"
        found.append(Requirement(OWN_ENVIRONMENT, False, detail))
    for name in folder.julia_environments:
        if environments.find(name, workspace) is None:
            detail = "no plugin of that name has a Julia environment"
            found.append(Requirement(f"Julia environment `{name}`", False, detail))
    return found


def server_entries(folder: PluginFolder, workspace: Path) -> list[Any]:
    """The folder's MCP servers as entries, each able to name the folder it lives in.

    A folder the user put in place themself is trusted. One that came with the
    project asks, as the project's own ``.mcp.json`` does.
    """
    from makker.mcp_servers import ORIGIN_PLUGIN, ServerEntry, entry_digest, trust_item
    from makker.mcp_servers import ORIGIN_PROJECT as SERVER_FROM_PROJECT
    from makker.trust import is_trusted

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
            trusted=folder.trusted
            or is_trusted(workspace, trust_item(name), entry_digest(config, variables)),
        )
        for name, config in folder.servers.items()
    ]


def plugin(folder: PluginFolder, needs: Sequence[Requirement] = ()) -> Any:
    """The folder as the ``Plugin`` a session has: what it says of itself, its
    skills, the Julia packages it asks for, and ``needs`` as lines for the agent."""
    from makker.plugins.base import JuliaPackages, Plugin

    julia = None
    if folder.julia_env is not None:
        julia = JuliaPackages(
            env=folder.julia_env,
            imports=folder.julia_imports,
            package=folder.julia_package,
            warm_package=folder.warm_package,
        )
    return Plugin(
        name=folder.name,
        title=folder.label,
        description=folder.description,
        hints=folder.hints,
        review_hints=folder.review_hints,
        example_prompts=folder.example_prompts,
        # Its own environment is said with its packages, where they are there.
        needs=tuple(
            need.line() for need in needs if need.what != OWN_ENVIRONMENT or not need.ready
        ),
        skill_dirs=tuple((str(path), folder.label) for path in folder.skill_dirs),
        julia=julia,
    )


def project_plugins(workspace: Path) -> Loaded:
    """The plugins the project's config names, with the ones they bring."""
    from makker.workspace import load_workspace_config

    try:
        entries = load_workspace_config(workspace).plugins
    except Exception as exc:  # an unreadable config is reported where it is read
        print(f"warning: could not read this project's plugins: {exc}", file=sys.stderr)
        return Loaded()
    return load(entries, workspace)
