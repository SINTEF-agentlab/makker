"""What a plugin needs, and whether this machine and project have it."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path

from makker.julia import prepared
from makker.plugins import environments
from makker.plugins.finding import load
from makker.plugins.folder import OWN_ENVIRONMENT, Executable, PluginFolder, Requirement
from makker.settings_files import SettingsFileError
from makker.workspace import project_deps, resolve_julia_project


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


def _coming(folder: PluginFolder, workspace: Path, project: Path) -> set[str]:
    """The packages the project's Julia environment (in ``project``) gets when
    Makker makes it, at the first Julia call: those of the environments the
    folder borrows. Empty once there is an environment."""
    if (project / "Project.toml").is_file():
        return set()
    return {
        name
        for plugin in environments.borrowed_by(folder, workspace)
        for name in project_deps(plugin.julia.env)
    }


def load_checked(
    entries: Sequence[str],
    workspace: Path,
    executables: Mapping[str, str] | None = None,
    *,
    julia: bool = True,
) -> tuple[list[tuple[PluginFolder, list[Requirement]]], tuple[str, ...]]:
    """The folders ``entries`` name (:func:`load`), each with what it needs
    (:func:`check`), and the entries that name nothing."""
    found = load(entries, workspace)
    checked = [(item, check(item, workspace, executables, julia=julia)) for item in found.folders]
    return checked, found.problems


def check(
    folder: PluginFolder,
    workspace: Path,
    executables: Mapping[str, str] | None = None,
    *,
    julia: bool = True,
) -> list[Requirement]:
    """Each thing the folder needs, and whether this machine and project have it.
    ``julia=False`` is a session with no Julia REPL: no Julia on the machine."""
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
