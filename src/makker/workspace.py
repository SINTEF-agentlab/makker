"""Workspace detection, configuration, and the Julia environment's files.

A *workspace* is the user's CWD when they invoke Makker (or an
explicit ``--workspace`` override). It owns:

- ``.makker/config.toml`` — workspace-local config (its plugins, and
  per-plugin settings like the checkout of a plugin's package).
- ``.makker/julia-env/`` — the project's Julia environment, a copy of one
  prepared on the machine (``makker.julia.prepared``). Skipped if the
  workspace already has its own ``Project.toml`` at the root.

Per-workspace *session* storage lives outside the workspace, under
``state_home()/workspaces/<hash>/`` — see ``paths.workspace_state_dir``.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import shutil
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w

from makker.paths import workspace_root

WORKSPACE_DIRNAME = ".makker"
WORKSPACE_CONFIG_FILENAME = "config.toml"
WORKSPACE_JULIA_ENV_DIRNAME = "julia-env"

# The shared Makker package: one source copy in the repo, held once per machine
# (``julia.prepared``) beside each plugin's Makker<Sim> warm-up package, where
# every environment's `[sources]` entry names it. A plugin's environment folder
# declares it but ships no copy.
SHARED_JULIA_PACKAGE_DIRNAME = "Makker"


def shared_julia_package_path() -> Path:
    """Source dir of the shared Makker package bundled with the install."""
    return Path(__file__).resolve().parent / "julia_runtime" / SHARED_JULIA_PACKAGE_DIRNAME


def read_toml(path: Path) -> dict[str, Any]:
    """The TOML file at ``path``; empty where it is missing, unreadable or no TOML."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):  # ValueError: no TOML, or not UTF-8
        return {}


def project_deps(julia_project: Path) -> dict[str, str]:
    """The direct dependencies a project's ``Project.toml`` lists: name to UUID."""
    deps = read_toml(julia_project / "Project.toml").get("deps")
    return deps if isinstance(deps, dict) else {}


def manifest_entries(julia_project: Path) -> dict[str, dict]:
    """The entry of each package a project's ``Manifest.toml`` resolved, by name.
    Every Julia Makker runs writes them under ``deps`` (format 2.0)."""
    deps = read_toml(julia_project / "Manifest.toml").get("deps")
    return {
        name: entries[0]
        for name, entries in (deps.items() if isinstance(deps, dict) else ())
        if isinstance(entries, list) and entries and isinstance(entries[0], dict)
    }


def env_declares_warm_packages(env_dir: Path) -> bool:
    """Whether ``env_dir``'s Project.toml declares Makker warm-up packages.

    The warm packages (the shared ``Makker`` and a plugin's ``Makker<Sim>``)
    all share the ``Makker`` name prefix.
    """
    return any(name.startswith(SHARED_JULIA_PACKAGE_DIRNAME) for name in project_deps(env_dir))


def _update_with_package_source(digest: hashlib._Hash, root: Path) -> None:
    """Fold a package's sources (``.jl``, ``.toml`` and ``.js``) into ``digest``.

    Paths go in alongside contents, so a rename registers as a change. A root that
    is not a directory contributes nothing, which is what lets a caller pass a
    speculative path without checking it first.
    """

    if not root.is_dir():
        return
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in (".jl", ".toml", ".js"):
            digest.update(str(path.relative_to(root)).encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())


def package_source_digest(root: Path) -> str:
    """Content hash of one Julia package's sources.

    The single measure of "has this package's source changed", shared by the
    prepared environments and the system-image stamp, which both have to notice
    an edit to a path-tracked package that carries no version bump.
    """

    digest = hashlib.sha256()
    _update_with_package_source(digest, root)
    return digest.hexdigest()


def _declared_sources(project_dir: Path) -> dict[str, object]:
    """The ``[sources]`` table of ``project_dir/Project.toml`` (empty when unreadable)."""
    return read_toml(project_dir / "Project.toml").get("sources", {})


def _is_held(source: object) -> bool:
    """Whether a ``[sources]`` entry names a package by an absolute path."""
    return isinstance(source, dict) and Path(str(source.get("path", ""))).is_absolute()


# Written when a plugin's warm package does not precompile here: a fingerprint
# of what the attempt was made against. The package is an optimisation, and an
# attempt costs about a minute and fails the same way each time, so while the
# fingerprint still matches, sessions load without the package (see
# ``julia.warmup``) and nothing tries to build it again.
WARM_FAILURE_MARKER = ".makker-warm-failed"


def _warm_failure_fingerprint(env_dir: Path) -> str:
    """Julia's version, the resolved dependencies and the env's Makker package
    sources: a change to any of them can be what makes the warm package build."""

    from makker.julia.requirements import check_julia

    digest = hashlib.sha256((check_julia().version_str or "").encode("utf-8"))
    with contextlib.suppress(OSError):
        digest.update((env_dir / "Manifest.toml").read_bytes())
    for root in sorted(env_dir.glob(SHARED_JULIA_PACKAGE_DIRNAME + "*")):
        _update_with_package_source(digest, root)
    return digest.hexdigest()


def record_warm_failure(env_dir: Path) -> None:
    with contextlib.suppress(OSError):
        (env_dir / WARM_FAILURE_MARKER).write_text(
            _warm_failure_fingerprint(env_dir), encoding="utf-8"
        )


def warm_failure_is_current(env_dir: Path) -> bool:
    """Whether the warm package is on record as not building against the env as it
    is now. Free without a record; with one, it asks which Julia is installed."""

    try:
        recorded = (env_dir / WARM_FAILURE_MARKER).read_text(encoding="utf-8")
    except OSError:
        return False
    return recorded == _warm_failure_fingerprint(env_dir)


# ---------------------------------------------------------------------------
# What an environment's manifest resolved.

Version = tuple[int, int, int]


def resolved_package_version(env_dir: Path, package: str) -> str | None:
    """The version of ``package`` the env's manifest resolved, if any."""

    version = manifest_entries(env_dir).get(package, {}).get("version")
    return str(version) if version is not None else None


# ---------------------------------------------------------------------------
# Path helpers.


def workspace_dir(workspace: Path | None = None) -> Path:
    return (workspace or workspace_root()) / WORKSPACE_DIRNAME


def ensure_workspace_dir(workspace: Path | None = None) -> Path:
    """Create ``.makker/`` if it is missing, and keep it out of the user's repo.

    The folder holds a Julia environment and maybe a system image of several
    hundred megabytes, none of which belongs in version control. It ignores
    itself, like ``makker-output/`` does, so a workspace that is a git repo
    needs no entry of its own. An existing ``.gitignore`` is left as it is,
    which is how someone who wants to commit ``config.toml`` says so.
    """

    path = workspace_dir(workspace)
    path.mkdir(parents=True, exist_ok=True)
    gitignore = path / ".gitignore"
    if not gitignore.exists():
        with contextlib.suppress(OSError):
            gitignore.write_text("*\n", encoding="utf-8")
    return path


def workspace_config_path(workspace: Path | None = None) -> Path:
    return workspace_dir(workspace) / WORKSPACE_CONFIG_FILENAME


def workspace_julia_env(workspace: Path | None = None) -> Path:
    """Where the workspace-local Julia env lives by default."""
    return workspace_dir(workspace) / WORKSPACE_JULIA_ENV_DIRNAME


def user_owns_root_project(workspace: Path) -> bool:
    """Whether the workspace carries its own root ``Project.toml``.

    The one hands-off rule of the env model: a user-owned root env is used
    as-is; Makker never rewrites, re-resolves, or precompiles it. Every
    site that honors the rule asks this predicate.
    """
    return (workspace / "Project.toml").exists()


def anew(julia_project: Path) -> str:
    """For a message: how the user gets a project's Julia environment made anew."""
    if julia_project.name != WORKSPACE_JULIA_ENV_DIRNAME:
        return f"run `Pkg.resolve()` and `Pkg.instantiate()` in {julia_project}"
    return f"delete {julia_project}, and the next session makes it anew"


def resolve_julia_project(workspace: Path | None = None) -> Path:
    """Which Julia project should this workspace use?

    Preference: the workspace's own root ``Project.toml`` if present;
    otherwise the workspace-local ``.makker/julia-env/``.
    """
    ws = workspace or workspace_root()
    if user_owns_root_project(ws):
        return ws
    return workspace_julia_env(ws)


# ---------------------------------------------------------------------------
# Workspace config TOML schema.


class WorkspaceConfigError(ValueError):
    """A config, the project's or the user's, that cannot be read: the file and the reason."""


@dataclass(frozen=True)
class PluginConfig:
    """A plugin's settings in the workspace config (``[plugin.<name>]``)."""

    # A checkout of the plugin's Julia package, developed in the project's
    # environment in place of the released version.
    source_path: Path | None = None


@dataclass(frozen=True)
class WorkspaceConfig:
    """Loaded contents of ``.makker/config.toml``.

    Empty config is fine — every field defaults sensibly. ``model`` shares its
    key with the user-global config; the workspace value wins.
    """

    # ``[plugin.<name>]``: each plugin's settings, by its name.
    plugin_settings: dict[str, PluginConfig] = field(default_factory=dict)
    # ``plugins``: what the project works with, in order. A plugin by name, or
    # a plugin folder by its path.
    plugins: tuple[str, ...] = ()
    # Whether the project chose its list, an empty one too. A project that has not
    # starts with the plugin its folder's own Julia project uses.
    plugins_chosen: bool = False
    # ``[executables]``: where a program a plugin needs is on this machine.
    executables: dict[str, str] = field(default_factory=dict)
    model: str | None = None
    # ``[julia] sysimage``: whether this workspace runs from a custom Julia system
    # image. ``None`` means unset, which is what lets a command-line flag and the
    # environment fill in without a config value having to claim a default.
    sysimage: bool | None = None
    # ``[python] enabled``: whether sessions in this workspace have a Python REPL
    # beside the Julia one.
    python: bool | None = None


def checkout_item(name: str) -> str:
    """The item a checkout the config names is agreed to as, in ``makker.trust``."""
    return f"checkout:{name}"


def checkouts(workspace: Path) -> dict[str, tuple[Path, bool]]:
    """The checkouts the project's config names (``[plugin.<name>] source_path``),
    by plugin, each with whether the user agreed to develop it.

    Developing a checkout compiles it, which runs its code, and a config can come
    with a cloned project: until the user agrees to the checkout where it is
    (``makker plugins trust <name>``), a session leaves it out. A relative path
    is the project folder's.
    """
    from makker.trust import is_trusted

    found: dict[str, tuple[Path, bool]] = {}
    for name, settings in load_workspace_config(workspace).plugin_settings.items():
        if settings.source_path is not None:
            source = (workspace / settings.source_path).resolve()
            found[name] = (source, is_trusted(workspace, checkout_item(name), str(source)))
    return found


def agreed_checkouts(workspace: Path) -> dict[str, Path]:
    """The checkouts the config names that the user agreed to, by plugin."""
    return {name: source for name, (source, agreed) in checkouts(workspace).items() if agreed}


def agree_to_checkout(workspace: Path, name: str) -> None:
    """The user's yes to developing the checkout the config names for ``name``."""
    from makker.trust import set_trusted

    found = checkouts(workspace).get(name)
    if found is not None and not found[1]:
        set_trusted(workspace, checkout_item(name), str(found[0]))


def load_workspace_config(workspace: Path | None = None) -> WorkspaceConfig:
    """Read ``.makker/config.toml`` if present; else return an empty config."""

    path = workspace_config_path(workspace)
    if not path.exists():
        return WorkspaceConfig()

    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError) as exc:
        raise WorkspaceConfigError(f"{path} cannot be read: {exc}") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        hint = "; a Windows path goes between single quotes" if "\\" in text else ""
        raise WorkspaceConfigError(f"{path} is not valid TOML: {exc}{hint}") from exc

    def table(key: str) -> dict[str, Any]:
        value = data.get(key, {})
        if not isinstance(value, dict):
            raise WorkspaceConfigError(f"{path}: `{key}` is not a table (`[{key}]`)")
        return value

    listed = data.get("plugins")
    plugins = tuple(e for e in listed if isinstance(e, str)) if isinstance(listed, list) else ()
    # A config from before the list names its one plugin here.
    sim_name = table("workspace").get("simulator")
    if sim_name and sim_name not in plugins:
        plugins = (sim_name, *plugins)
    programs = data.get("executables")
    executables = (
        {str(k): str(v) for k, v in programs.items() if isinstance(v, str)}
        if isinstance(programs, dict)
        else {}
    )
    model = data.get("model")
    sysimage = table("julia").get("sysimage")
    python = table("python").get("enabled")
    settings: dict[str, PluginConfig] = {}
    # A config from before plugins names a checkout under ``[simulator.<name>]``.
    for key in ("simulator", "plugin"):
        for name, body in table(key).items():
            if not isinstance(body, dict):
                continue
            source = body.get("source_path")
            settings[name] = PluginConfig(
                source_path=Path(source).expanduser() if source else None,
            )

    return WorkspaceConfig(
        plugin_settings=settings,
        plugins=plugins,
        plugins_chosen=isinstance(listed, list) or bool(sim_name),
        executables=executables,
        model=model if isinstance(model, str) else None,
        sysimage=sysimage if isinstance(sysimage, bool) else None,
        python=python if isinstance(python, bool) else None,
    )


def toml_basic_string(value: str) -> str:
    """Quote ``value`` as a TOML basic string with escapes applied.

    Required so Windows paths like ``C:\\Users\\...`` round-trip through
    ``config.toml`` — an unescaped backslash followed by ``U`` is parsed
    as a unicode escape and raises ``TOMLDecodeError`` on load.
    """

    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def write_workspace_config(
    config: WorkspaceConfig,
    *,
    workspace: Path | None = None,
) -> Path:
    """Persist ``config`` to ``.makker/config.toml``. Returns the path."""

    path = workspace_config_path(workspace)
    ensure_workspace_dir(workspace)

    lines: list[str] = []

    def table(header: str, *rows: str) -> None:
        if lines:
            lines.append("")
        lines.extend((f"[{header}]", *rows))

    # A top-level key must precede any table.
    if config.model:
        lines.append(f"model = {toml_basic_string(config.model)}")
    entries = list(config.plugins)
    if entries or config.plugins_chosen:
        lines.append(f"plugins = [{', '.join(toml_basic_string(e) for e in entries)}]")

    # Unset stays unwritten: only a folder that has made a choice about the system
    # image carries the key, so rewriting this file for another reason (recording
    # the plugin list, say) can neither invent a setting nor drop an existing one.
    if config.sysimage is not None:
        table("julia", f"sysimage = {str(config.sysimage).lower()}")
    if config.python is not None:
        table("python", f"enabled = {str(config.python).lower()}")
    if config.executables:
        programs = sorted(config.executables.items())
        table(
            "executables",
            *(f"{toml_basic_string(k)} = {toml_basic_string(v)}" for k, v in programs),
        )
    for name, settings in sorted(config.plugin_settings.items()):
        if settings.source_path is not None:
            # A name with a dot or a space in it is one key only between quotes.
            key = name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else toml_basic_string(name)
            table(f"plugin.{key}", f"source_path = {toml_basic_string(str(settings.source_path))}")

    body = "\n".join(lines)
    path.write_text(body + "\n" if body else "", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Adding to an environment's Project.toml.


def add_listed_packages(template_path: Path, env_dir: Path, held: Mapping[str, Path]) -> list[str]:
    """List in the environment in ``env_dir`` the packages the ``Project.toml``
    in ``template_path`` lists and it does not, with the bounds it has none
    for (a plugin's own floor); a bound the environment has is kept.

    ``held`` says where the machine holds the packages Makker ships
    (``julia.prepared``): one of those is named at that place.

    Returns the names newly listed. The ``Manifest.toml`` is left alone; the
    caller follows up with ``Pkg`` so the new packages install.
    """

    try:
        target = tomllib.loads((env_dir / "Project.toml").read_text(encoding="utf-8"))
        template = tomllib.loads((template_path / "Project.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []
    deps = target.setdefault("deps", {})
    missing = {k: v for k, v in template.get("deps", {}).items() if k not in deps}
    if not missing:
        return []
    deps |= missing
    # A package listed by path (Makker's own) is not registered, so `Pkg.resolve`
    # fails with "expected package ... to be registered" unless its source entry
    # comes over too, naming where the machine holds it.
    for name, spec in template.get("sources", {}).items():
        if name in missing:
            sources = target.setdefault("sources", {})
            sources.setdefault(name, {"path": held[name].as_posix()} if name in held else spec)
    for name, bound in template.get("compat", {}).items():
        target.setdefault("compat", {}).setdefault(name, bound)
    (env_dir / "Project.toml").write_text(tomli_w.dumps(target), encoding="utf-8")
    return sorted(missing)


def sync_shared_julia_package(env_dir: Path) -> None:
    """Copy the shared Makker package (``julia_runtime/``) into ``env_dir``.

    Overwrites any existing copy. Called before instantiating a plugin's
    environment folder in place (CI). See ``SHARED_JULIA_PACKAGE_DIRNAME``.
    """

    src = shared_julia_package_path()
    if not src.is_dir():
        raise FileNotFoundError(f"shared Makker package missing at {src}")
    dst = env_dir / SHARED_JULIA_PACKAGE_DIRNAME
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
