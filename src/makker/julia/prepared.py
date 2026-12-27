"""Julia environments prepared on the machine, and a project's copy of one.

A prepared environment is a list of versions (``Project.toml`` and
``Manifest.toml``) that was resolved and compiled here, kept in the data
folder. No session runs in it. A project's own environment starts as a copy:
it names the same versions, so Julia uses the compiled code in its depot as it
is, and what the project adds later changes its copy alone.

The packages Makker ships (its runtime, a plugin's warm-up package) lie at
one place on the machine, where every such environment points. Julia compiles
a package again for each place it lies in, so a copy per project would cost
each project that compile.

There is one prepared environment for the base, the packages of
``base_env/Project.toml`` that every project has, and one for each plugin with
Julia packages that was asked for: the base and the plugin's packages,
resolved together.

:func:`project_env` is the one way a project's environment is made and kept
current, whatever its plugins are.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

import tomli_w

from makker.file_lock import file_lock
from makker.julia import env_setup, requirements
from makker.julia.fetch import is_own
from makker.julia.progress import PREPARING
from makker.paths import PACKAGE_ROOT, state_home
from makker.plugins import environments
from makker.workspace import (
    WARM_FAILURE_MARKER,
    WORKSPACE_JULIA_ENV_DIRNAME,
    _declared_sources,
    _is_held,
    agreed_checkouts,
    manifest_entries,
    package_source_digest,
    project_deps,
    read_toml,
    resolve_julia_project,
    shared_julia_package_path,
    user_owns_root_project,
    warm_failure_is_current,
    workspace_dir,
    workspace_julia_env,
)

if TYPE_CHECKING:
    from makker.plugins.base import Plugin

BASE_TEMPLATE = PACKAGE_ROOT / "julia" / "base_env" / "Project.toml"
RUNTIME = "Makker"
BASE = "base"
# What a prepared environment was built from, and what a project's copy was
# copied from: a renewed one is how a project notices it should follow.
STAMP = ".makker-prepared"


def machine_dir() -> Path:
    """Where Makker keeps what it prepares for Julia on this machine."""
    return state_home() / "julia"


def held_dir(package: str = RUNTIME) -> Path:
    """The one place on the machine Makker's own package lies at."""
    return machine_dir() / "runtime" / package


def _held_copy(name: str, source: Path) -> Path:
    """Where the machine holds a package a plugin ships: by its name and what it
    holds. Two plugins' packages of one name, or one plugin as two projects have
    it, never take each other's place, so an environment made for one never
    loads the other's code."""

    return machine_dir() / "runtime" / f"{name}-{package_source_digest(source)[:16]}"


def held(plugin: Plugin) -> dict[str, Path]:
    """Where the machine holds each package the environment of ``plugin`` gets
    from Makker: its own, and those the plugin ships."""
    shipped = {name: _held_copy(name, source) for name, source in _shipped(plugin).items()}
    return {RUNTIME: held_dir(), **shipped}


def env_dir(name: str = BASE) -> Path:
    """The prepared environment of the base, or of the plugin ``name``."""
    return machine_dir() / "envs" / name


def base_packages() -> list[str]:
    """The packages every project's environment has, Makker's own aside."""
    deps = tomllib.loads(BASE_TEMPLATE.read_text(encoding="utf-8"))["deps"]
    return sorted((name for name in deps if name != RUNTIME), key=str.lower)


def _project_text() -> str:
    """The base's ``Project.toml`` for this machine: the list, and where the
    runtime package lies. Forward slashes, which Julia reads on every system."""
    listed = BASE_TEMPLATE.read_text(encoding="utf-8").rstrip()
    return f'{listed}\n\n[sources]\n{RUNTIME} = {{path = "{held_dir().as_posix()}"}}\n'


def with_julia(plugins: Sequence[Plugin]) -> list[Plugin]:
    """Those of ``plugins`` that ask for Julia packages from a ``Project.toml``
    of their own, each once, in order."""
    found: dict[str, Plugin] = {}
    for plugin in plugins:
        if plugin.julia is not None and plugin.julia.env is not None:
            found.setdefault(plugin.name, plugin)
    return list(found.values())


def _shipped(plugin: Plugin) -> dict[str, Path]:
    """The packages a plugin's environment folder ships (its warm-up package),
    by where each lies there. Each is held in a folder of its name, so one
    named as no package can be is not among them, and is left to Pkg."""

    template = plugin.julia.env
    return {
        name: template / spec["path"]
        for name, spec in _declared_sources(template).items()
        if name != RUNTIME
        and re.fullmatch(r"[^\W\d]\w*", name)
        and isinstance(spec, dict)
        and "path" in spec
    }


def _stale(plugin: Plugin) -> dict[str, Path]:
    """The packages a plugin's environment folder ships that the machine does not
    hold as they are, with their source."""
    return {
        name: source
        for name, source in _shipped(plugin).items()
        if not _held_copy(name, source).is_dir()
    }


def _hold(plugin: Plugin) -> dict[str, Path]:
    """Put the packages a plugin's environment folder ships at their place. Where
    the machine holds each package its environment gets from Makker."""
    for name, source in _stale(plugin).items():
        _place(source, _held_copy(name, source))
    return held(plugin)


def _place(source: Path, target: Path) -> None:
    """Copy a package to its place on the machine, whole before it is there."""
    partial = target.with_name(f"{target.name}.partial")
    shutil.rmtree(partial, ignore_errors=True)
    shutil.copytree(source, partial)
    shutil.rmtree(target, ignore_errors=True)
    partial.rename(target)


def _stamp(plugin: Plugin | None = None) -> str:
    """What a prepared environment is built from: the lists, the source of the
    packages Makker ships, and Julia."""

    parts = [
        _project_text(),
        package_source_digest(shared_julia_package_path()),
        str(requirements.check_julia().version),
    ]
    if plugin is not None:
        parts.append(_read(plugin.julia.env / "Project.toml"))
        parts += [package_source_digest(source) for source in _shipped(plugin).values()]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ready(plugin: Plugin | None = None) -> bool:
    """Whether the base, or the environment of ``plugin``, is prepared for this
    Makker and this Julia."""
    env = env_dir(plugin.name if plugin else BASE)
    return (env / "Manifest.toml").is_file() and _read(env / STAMP) == _stamp(plugin)


@contextmanager
def _locked() -> Iterator[None]:
    """One preparation at a time on the machine, across sessions and processes."""

    machine_dir().mkdir(parents=True, exist_ok=True)
    with file_lock(machine_dir() / "prepare.lock", waiting=PREPARING):
        yield


def _probe(env: Path) -> None:

    ok, said = env_setup.julia_probe(env)
    if not ok:
        raise env_setup.EnvSetupError(f"Julia does not start in {env}.\n{said}".rstrip())


def prepare_base(*, force: bool = False, quiet: bool = False) -> Path:
    """Resolve and compile the base on this machine, unless that is done.

    Minutes with an empty depot, since it compiles the figure packages. Julia's
    progress goes to the terminal, unless ``quiet``: a running session has a
    screen of its own there. Raises ``EnvSetupError`` when it fails.
    """
    return prepare(force=force, quiet=quiet)


def prepare(plugin: Plugin | None = None, *, force: bool = False, quiet: bool = False) -> Path:
    """Resolve and compile the base and a plugin's Julia packages together on
    this machine, unless that is done. The base is prepared first where it is
    not; without a plugin, the base alone.

    The versions the base has stay where the plugin's fit beside them. Where
    Pkg finds no versions for the two lists together, the plugin's own is
    prepared alone (:func:`base_left_out` says what that leaves out). Raises
    ``EnvSetupError`` when that fails too, or when a step fails for any other
    reason: nothing is prepared then.
    """
    env = env_dir(plugin.name if plugin else BASE)
    if ready(plugin) and not force:
        return env  # without waiting for another preparation on the machine
    if plugin is not None:
        prepare_base(quiet=quiet)
    with _locked():
        if force or not ready(plugin):
            with _anew(env):
                if plugin is None:
                    _make_base(env, quiet)
                else:
                    _make_with_base(plugin, env, quiet)
                _probe(env)
                (env / STAMP).write_text(_stamp(plugin), encoding="utf-8")
    return env


@contextmanager
def _anew(env: Path) -> Iterator[None]:
    """An empty ``env`` to prepare in. Where that fails, what was there comes
    back, also when a preparation that was killed had left it aside. Made at its
    own path: Pkg keeps the packages of environments it finds where it made them."""

    before = env.with_name(f"{env.name}.before")
    if env.is_dir() and not before.is_dir():
        env.rename(before)
    shutil.rmtree(env, ignore_errors=True)
    env.mkdir(parents=True)
    try:
        yield
    except BaseException:
        shutil.rmtree(env, ignore_errors=True)
        if before.is_dir():
            before.rename(env)
        raise
    shutil.rmtree(before, ignore_errors=True)


def _make_base(base: Path, quiet: bool) -> None:

    # The runtime as this Makker ships it, at its one place. It stays when the
    # rest fails: this Makker calls it, in environments made before too.
    _place(shared_julia_package_path(), held_dir())
    # Resolved anew: a renewed base takes the versions of today.
    (base / "Project.toml").write_text(_project_text(), encoding="utf-8")
    env_setup.resolve_and_instantiate(base, capture=quiet)


def _make_with_base(plugin: Plugin, env: Path, quiet: bool) -> None:

    held = _hold(plugin)
    for start in (env_dir(), None):
        if start is None:
            shutil.rmtree(env)  # what Pkg left of the try beside the base
            env.mkdir()
            (env / "Project.toml").write_text("[deps]\n", encoding="utf-8")
        else:
            for name in ("Project.toml", "Manifest.toml"):
                shutil.copyfile(start / name, env / name)
        try:
            # Beside the base it is read, not shown: what Pkg says tells
            # packages that do not fit from a step that failed.
            env_setup.add_plugin_packages(plugin, env, held, capture=quiet or start is not None)
            break
        except env_setup.EnvSetupError as exc:
            if start is None or not env_setup.unsatisfiable(str(exc)):
                raise
    # Compiled here, with Julia's word on whether the warm-up package built.
    env_setup.precompile_env(env, capture=quiet)


def base_left_out(env: Path) -> list[str]:
    """The base packages the environment in ``env`` does not list."""
    return [name for name in base_packages() if name not in project_deps(env)]


def is_copy(env: Path) -> bool:
    """Whether the environment in ``env`` is one made here: it names the runtime
    where the machine holds it, and has no package folder of its own."""

    return _is_held(_declared_sources(env).get(RUNTIME))


def followed(env: Path) -> str:
    """Which prepared environment a project's copy follows: ``BASE``, or a plugin's name."""
    return _followed(env)[2]


def _digest(path: Path) -> str:
    return hashlib.sha256(_read(path).encode()).hexdigest()


def _build(name: str) -> str:
    """Which build of a prepared environment this is: what it was made from,
    and the versions it found that day."""
    env = env_dir(name)
    found = _read(env / STAMP) + _read(env / "Manifest.toml")
    return hashlib.sha256(found.encode()).hexdigest()


def _copy(name: str, target: Path) -> None:
    """Make ``target`` a copy of the prepared environment ``name``."""

    target.mkdir(parents=True, exist_ok=True)
    for file in ("Project.toml", "Manifest.toml", WARM_FAILURE_MARKER):
        if (env_dir(name) / file).is_file():
            shutil.copyfile(env_dir(name) / file, target / file)
    if not (env_dir(name) / WARM_FAILURE_MARKER).is_file():
        # A copy made again in place: its warm package failed in an older build.
        (target / WARM_FAILURE_MARKER).unlink(missing_ok=True)
    # Which build of which prepared environment it follows, and its list as it
    # was copied: a list that differs later is the project's own.
    listed = _digest(target / "Project.toml")
    (target / STAMP).write_text(f"{_build(name)}\n{listed}\n{name}\n", encoding="utf-8")


def _followed(env: Path) -> tuple[str, str, str]:
    """What a project's copy records: the build it follows, its list as it was
    copied, and which prepared environment that is."""
    build, listed, name = [*_read(env / STAMP).split("\n"), "", ""][:3]
    return build, listed, name or BASE


class Made(NamedTuple):
    """A project's Julia environment as :func:`project_env` left it."""

    path: Path
    # What the session should be told about its making, or ``None``.
    note: str | None = None
    # The environment of each plugin whose packages do not fit in it, by name.
    apart: Mapping[str, Path] = MappingProxyType({})


def project_env(workspace: Path, plugins: Sequence[Plugin] = ()) -> Made:
    """The Julia environment of a project, made where it has none and kept
    current for ``plugins``: every project's, the one way.

    A new one is a copy of a prepared environment (the first of ``plugins``
    with Julia packages of its own, else the base), which is prepared first
    where it is not. Each other plugin's packages are brought in where they
    fit; one whose packages do not gets an environment of its own beside it
    (:func:`apart`), a copy of its prepared one. A copy follows its prepared
    environment when that is renewed: copied again where the project added
    nothing to it, else kept, with Makker's own packages in it brought up to
    date (:func:`_bring_up`), as is an environment an earlier version of
    Makker made. Then the checkout of a plugin's package the project's
    config names (``[plugin.<name>] source_path``) is developed in it.

    Where what is prepared cannot be renewed (offline, say), an environment the
    project has is used as it is, and the note says so. A folder with a
    ``Project.toml`` of its own is used as it is.
    """

    requirements.require_julia()
    with env_setup.workspace_env_lock(workspace):
        if not user_owns_root_project(workspace):
            return _make(workspace, plugins)
        return Made(workspace)


# Where a plugin whose packages do not fit the project's environment has one
# of its own, in a folder named after it.
APART_DIRNAME = "julia-envs"


def apart(workspace: Path) -> dict[str, Path]:
    """The environments a project has beside its own, of plugins whose packages
    do not fit in it, by plugin name."""

    folder = workspace_dir(workspace) / APART_DIRNAME
    if not folder.is_dir():
        return {}
    return {env.name: env for env in sorted(folder.iterdir()) if (env / "Project.toml").is_file()}


class _Layout(NamedTuple):
    """What a project's environments are to be, for its plugins."""

    target: Path  # the project's own
    wanted: list[Plugin]  # the plugins with Julia packages
    together: list[Plugin]  # those whose packages go into the project's own
    own: dict[str, Path]  # those with one of their own, by name
    start: Plugin | None  # the one whose prepared environment it follows; None: the base

    @property
    def name(self) -> str:
        return self.start.name if self.start else BASE


def _layout(workspace: Path, plugins: Sequence[Plugin]) -> _Layout:

    target = workspace_julia_env(workspace)
    wanted = with_julia(plugins)
    names = {p.name for p in wanted}
    own = {name: env for name, env in apart(workspace).items() if name in names}
    together = [p for p in wanted if p.name not in own]
    return _Layout(target, wanted, together, own, _start(target, together, workspace))


def _start(target: Path, wanted: Sequence[Plugin], workspace: Path) -> Plugin | None:
    """The plugin whose prepared environment the project's copy follows: the one
    it follows now while that is known here, else the first of ``wanted``.
    ``None`` is the base."""

    if is_copy(target):
        name = followed(target)
        if name == BASE:
            return None
        if (found := environments.find(name, workspace)) is not None:
            return found
    return wanted[0] if wanted else None


def _outgrown(target: Path, name: str) -> bool:
    """Whether the environment in ``target`` is behind the prepared one
    ``name``: it was made by an earlier version, or what it follows was
    renewed since it was copied."""
    if not is_copy(target):
        return True
    build, _, followed_name = _followed(target)
    return followed_name != name or build != _build(name)


def outdated(env: Path) -> bool:
    """Whether the next session brings the project's environment in ``env`` up
    to date: an earlier Makker made it, or what it follows was prepared since."""
    return (env / "Project.toml").is_file() and _outgrown(env, followed(env))


def _untouched(target: Path) -> bool:
    """Whether the project has added nothing to its copy."""
    return _digest(target / "Project.toml") == _followed(target)[1]


def due(workspace: Path, plugins: Sequence[Plugin] = ()) -> bool:
    """Whether :func:`project_env` compiles packages first: minutes, where it
    otherwise takes seconds. Reads files only."""

    if user_owns_root_project(workspace):
        return False
    at = _layout(workspace, plugins)
    target = at.target
    # A plugin whose packages the project's environment has is prepared for
    # nothing: only what it follows, and what it is still to get.
    missing = [p for p in at.together if not _has(target, p)]
    if not all(ready(each) for each in (at.start, *missing)):
        return True
    checkouts = agreed_checkouts(workspace)
    for plugin in at.wanted:
        env = at.own.get(plugin.name)
        if env is not None and (_kept(env, plugin.name) or _checkout(env, plugin, checkouts)):
            return True
    if not (target / "Project.toml").is_file():
        return False
    if _kept(target, at.name):
        return True
    # One plugin goes into an untouched copy of the base as a copy of its
    # prepared environment, in no time; any other is added, and compiled.
    fast = is_copy(target) and _untouched(target) and followed(target) == BASE
    if len(missing) > fast:
        return True
    return any(_checkout(target, p, checkouts) for p in at.together)


def unprepared(workspace: Path, plugins: Sequence[Plugin] = ()) -> list[Plugin]:
    """The plugins whose prepared environment :func:`project_env` waits for,
    as :func:`due` asks, and the machine does not have: the one the project's
    environment follows, and those whose packages it is still to get."""

    if user_owns_root_project(workspace):
        return []
    at = _layout(workspace, plugins)
    asked = [at.start, *(p for p in at.together if not _has(at.target, p))]
    return [p for p in {p.name: p for p in asked if p is not None}.values() if not ready(p)]


def _kept(target: Path, name: str) -> bool:
    """Whether the environment in ``target`` is kept, with what the project
    added to it, and brought up to date with the renewed prepared ``name``:
    resolved and compiled. Also where that failed, for the next try."""
    edited = not is_copy(target) or not _untouched(target)
    return edited and _outgrown(target, name)


def current(workspace: Path, plugins: Sequence[Plugin] = ()) -> bool:
    """Whether :func:`project_env` leaves the project's environments as they
    are, and prepares nothing first. True where there is none yet. Reads files
    only."""

    if user_owns_root_project(workspace):
        return True  # Makker changes nothing in the user's own environment
    at = _layout(workspace, plugins)
    if not (at.target / "Project.toml").is_file():
        return True
    if _outgrown(at.target, at.name) or any(not _has(at.target, p) for p in at.together):
        return False
    if any(_outgrown(env, name) for name, env in at.own.items()):
        return False
    return not due(workspace, plugins)


def julia_changed(workspace: Path) -> str:
    """A sentence for when the Julia that runs is not the one the project's
    environment was made with, which makes it again and compiles; "" when it is.
    Which Julia runs is Makker's own when `makker setup` fetched one, else the
    first on PATH (``requirements.check_julia``)."""

    made = read_toml(resolve_julia_project(workspace) / "Manifest.toml").get("julia_version")
    julia = requirements.check_julia()
    if not made or not julia.version_str or made == julia.version_str:
        return ""
    which = "Makker's own" if is_own(julia.path) else f"from PATH, {julia.path}"
    return (
        f"Julia {julia.version_str} ({which}) runs here, and this project's Julia "
        f"environment was made with Julia {made}, so it is made again for this one."
    )


def _make(workspace: Path, plugins: Sequence[Plugin]) -> Made:

    at = _layout(workspace, plugins)
    target = at.target
    switched = julia_changed(workspace)
    unready = [each for each in (at.start, *at.wanted) if not ready(each)]
    try:
        prepare(at.start, quiet=True)
    except (env_setup.EnvSetupError, OSError) as exc:
        if not (target / "Manifest.toml").is_file():
            raise
        why = str(exc).strip().splitlines()[-1].rstrip(".")
        note = (
            "This project's Julia environment is as it was, since its packages could not "
            f"be prepared for this Makker: {why}. The next start tries again."
        )
        return Made(target, note, at.own)
    checkouts = agreed_checkouts(workspace)
    notes: list[str] = []
    new, kept = _follow(target, at.name, at.together, notes)
    left_out, failed = bring(workspace, at.together)
    if _finish(target, kept, at.together, checkouts):
        notes += _compile(target)

    # A plugin whose packages do not fit gets an environment of its own.
    own = dict(at.own)
    gone_apart: dict[str, str] = {}
    for plugin in at.together:
        if plugin.name not in left_out:
            continue
        try:
            prepare(plugin, quiet=True)
        except env_setup.EnvSetupError:
            continue  # left out, for the reason it does not fit
        own[plugin.name] = _apart_dir(workspace, plugin)
        gone_apart[plugin.name] = left_out.pop(plugin.name)
    for plugin in at.wanted:
        if plugin.name in own:
            _keep_apart(workspace, plugin, checkouts, notes)

    titles = {each.name: each.label for each in plugins}
    built = any(ready(each) for each in unready)  # prepared in this call
    said = [switched] if switched else []
    if new or built:
        said.append(f"Made this project's Julia environment at {target}.")
    elif kept:
        said.append(
            f"Brought Makker's own packages in this project's Julia environment at {target} "
            "up to date for this Makker; what the project added to it stays."
        )
    if built:
        said.append("Its packages were compiled for this machine first, which took the time.")
    if (new or built or kept) and any(map(warm_failure_is_current, (target, *own.values()))):
        said.append(env_setup.slow_start())
    said += [
        f"{titles.get(name, name)} does not fit in it ({why}), so it has a Julia "
        f"environment of its own at {own[name]}."
        for name, why in gone_apart.items()
    ]
    said += [
        f"{titles.get(left, left)} is left out of it: {why.rstrip('.')}."
        for left, why in left_out.items()
    ]
    said += [
        f"{titles.get(name, name)}'s Julia packages could not be added to it, and are "
        f"tried again when Julia next starts: {why.rstrip('.')}."
        for name, why in failed.items()
    ]
    said += notes
    return Made(target, " ".join(said) or None, own)


def set_apart(workspace: Path, plugin: Plugin) -> Path:
    """Give ``plugin`` a Julia environment of its own beside the project's, a
    copy of the one prepared for it (prepared first where it is not); where
    it is. Raises ``EnvSetupError`` when its packages do not resolve at all."""

    prepare(plugin, quiet=True)
    with env_setup.workspace_env_lock(workspace):
        _keep_apart(workspace, plugin, agreed_checkouts(workspace), [])
    return _apart_dir(workspace, plugin)


def _apart_dir(workspace: Path, plugin: Plugin) -> Path:

    return workspace_dir(workspace) / APART_DIRNAME / plugin.name


def _keep_apart(
    workspace: Path, plugin: Plugin, checkouts: Mapping[str, Path], notes: list[str]
) -> None:
    """Make the environment of its own of ``plugin``, or keep it current."""
    env = _apart_dir(workspace, plugin)
    _, kept = _follow(env, plugin.name, [plugin], notes)
    if _finish(env, kept, [plugin], checkouts):
        notes += _compile(env)


def _follow(
    target: Path, name: str, wanted: Sequence[Plugin], notes: list[str]
) -> tuple[bool, bool]:
    """Make ``target`` a copy of the prepared environment ``name`` where it is
    none, and follow that where it was renewed: a copy the project added
    nothing to is copied again, and any other is kept and brought up to date
    (:func:`_bring_up`). Whether it is new, and whether it was kept and
    changed, to be compiled."""
    if not (target / "Project.toml").is_file():
        _copy(name, target)
        return True, False
    if not _outgrown(target, name):
        return False, False
    if is_copy(target) and _untouched(target):
        _copy(name, target)  # what is prepared, compiled already
        return False, False
    return False, _bring_up(target, name, wanted, notes)


def _bring_up(target: Path, name: str, wanted: Sequence[Plugin], notes: list[str]) -> bool:
    """Bring Makker's own packages in the environment in ``target`` up to date
    with the renewed prepared ``name``, and keep what the project added: each is
    named where this Makker holds it, and the rest is resolved around them.
    Whether that was done; where it was not, ``notes`` says why, and the next
    session tries again."""

    held = {RUNTIME: held_dir()}
    for plugin in wanted:
        with _locked() if _stale(plugin) else nullcontext():
            held |= _hold(plugin)
    listed = project_deps(target)
    held = {package: path for package, path in held.items() if package in listed}
    # The packages every environment has that an earlier Makker made this one without.
    base = tomllib.loads(BASE_TEMPLATE.read_text(encoding="utf-8"))["deps"]
    lacking = {n: uuid for n, uuid in base.items() if n not in listed and n != RUNTIME}

    def write(deps: Mapping[str, str]) -> None:
        project = read_toml(target / "Project.toml")
        named = {package: {"path": path.as_posix()} for package, path in held.items()}
        project["deps"] = dict(deps)
        if named:
            project["sources"] = {**project.get("sources", {}), **named}
        (target / "Project.toml").write_text(tomli_w.dumps(project), encoding="utf-8")

    if held or lacking:
        write({**listed, **lacking})
    try:
        try:
            env_setup.develop_held(target, list(held.values()))
        except env_setup.EnvSetupError as exc:
            if not (lacking and env_setup.unsatisfiable(str(exc))):
                raise
            write(listed)  # without them, then: what the project has keeps working
            env_setup.develop_held(target, list(held.values()))
            notes.append(
                f"{', '.join(lacking)} could not be added beside what the project added "
                f"({env_setup.why_unsatisfiable(str(exc))}); `Pkg.add` adds one that is needed."
            )
    except env_setup.EnvSetupError as exc:
        why = (
            env_setup.why_unsatisfiable(str(exc)) if env_setup.unsatisfiable(str(exc)) else str(exc)
        )
        notes.append(
            "Makker's own packages in it could not be brought up to date beside what "
            f"the project added ({why}); the next session tries again. Without "
            f"{target}, Makker makes it anew, without what the project added."
        )
        return False
    # Those an earlier Makker kept in the environment's folder are held at one place now.
    for package in held:
        if (target / package / "Project.toml").is_file():
            shutil.rmtree(target / package, ignore_errors=True)
    listed_then = _followed(target)[1]  # still the project's own list after this
    (target / STAMP).write_text(f"{_build(name)}\n{listed_then}\n{name}\n", encoding="utf-8")
    return True


def _finish(
    target: Path, kept: bool, wanted: Sequence[Plugin], checkouts: Mapping[str, Path]
) -> bool:
    """Develop the agreed checkouts the config names in the environment in ``target``;
    whether it changed, with ``kept``, one brought up to date in place."""

    changed = kept
    for plugin in wanted:
        if (source := _checkout(target, plugin, checkouts)) is not None:
            env_setup.develop_checkout(target, plugin.julia.package, source)
            changed = True
    return changed


def _checkout(target: Path, plugin: Plugin, checkouts: Mapping[str, Path]) -> Path | None:
    """The checkout of ``plugin``'s package the project's config names, where the
    environment in ``target`` does not develop it yet."""

    source = checkouts.get(plugin.name)
    if source is None or not plugin.julia.package:
        return None
    path = manifest_entries(target).get(plugin.julia.package, {}).get("path")
    if path is not None and (target / str(path)).resolve() == Path(source).resolve():
        return None
    return Path(source)


def _compile(target: Path) -> list[str]:
    """Compile the environment in ``target`` after a change; what to tell the session."""

    try:
        env_setup.precompile_env(target, capture=True)
    except env_setup.EnvSetupError as exc:
        return [f"Its packages were not all compiled ({exc}); the first `using` compiles them."]
    return []


def _has(env: Path, plugin: Plugin) -> bool:
    """Whether the environment in ``env`` lists every package of the plugin's own list."""
    listed = project_deps(env)
    return bool(listed) and not project_deps(plugin.julia.env).keys() - listed.keys()


# The project's lists as :func:`stage` read them, in what it makes: a list
# that differs when that is adopted was changed meanwhile.
_STAGED_FROM = ".makker-staged-from"


def _lists(env: Path) -> str:
    return _digest(env / "Project.toml") + _digest(env / "Manifest.toml")


def stage(workspace: Path, plugin: Plugin) -> Path | None:
    """The project's environment with a plugin's Julia packages in it, made in a
    folder beside it for :func:`adopt`. ``None`` when it has them, or is the
    folder's own project, which stays as it is.

    A copy of the base the project has added nothing to becomes a copy of the
    plugin's prepared environment. Any other list gets the packages added,
    its versions kept where they fit. Raises ``EnvSetupError`` when the
    packages do not resolve with what the project lists.
    """

    target = workspace_julia_env(workspace)
    if user_owns_root_project(workspace) or _has(target, plugin):
        return None
    staged = Path(tempfile.mkdtemp(prefix=f"{target.name}-", dir=target.parent))
    try:
        # Read whole, not while another session makes or adopts it.
        with env_setup.workspace_env_lock(workspace):
            (staged / _STAGED_FROM).write_text(_lists(target), encoding="utf-8")
            _, listed, name = _followed(target)
            untouched = name == BASE and _digest(target / "Project.toml") == listed
            for file in ("Project.toml", "Manifest.toml", STAMP):
                if not untouched and (target / file).is_file():
                    shutil.copyfile(target / file, staged / file)
        if untouched:
            prepare(plugin, quiet=True)
            _copy(plugin.name, staged)
        else:
            with _locked() if _stale(plugin) else nullcontext():
                held = _hold(plugin)
            env_setup.add_plugin_packages(plugin, staged, held)
            # Here, where a failure is seen, and not at the first `using` in a call.
            env_setup.precompile_env(staged, capture=True)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return staged


def moved(staged: Path, loaded: Mapping[str, str]) -> list[str]:
    """The packages a running Julia has loaded (``loaded``: UUID to version)
    that the environment in ``staged`` has in another version. That Julia
    cannot go on in it: what it loads next is compiled against the others."""
    manifest = tomllib.loads((staged / "Manifest.toml").read_text(encoding="utf-8"))
    entries = manifest.get("deps", {})
    return sorted(
        name
        for name, found in entries.items()
        for entry in found
        if "version" in entry
        and loaded.get(entry.get("uuid"), entry["version"]) != entry["version"]
    )


def adopt(staged: Path) -> None:
    """Make what :func:`stage` made the project's environment. Raises
    ``env_setup.EnvSetupError``, and drops what was staged, where the project's lists
    changed since they were read: another session added a package, which the
    staged ones do not have."""

    target = staged.with_name(WORKSPACE_JULIA_ENV_DIRNAME)
    with env_setup.workspace_env_lock(staged.parent.parent):
        if _read(staged / _STAGED_FROM) != _lists(target):
            shutil.rmtree(staged, ignore_errors=True)
            raise env_setup.EnvSetupError(
                "this project's Julia environment was changed while the packages were "
                "being added, so it was left as it is; try again"
            )
        (staged / _STAGED_FROM).unlink()
        for file in staged.iterdir():
            file.replace(target / file.name)
    staged.rmdir()


def bring(workspace: Path, plugins: Sequence[Plugin]) -> tuple[dict[str, str], dict[str, str]]:
    """Bring each plugin's Julia packages into the project's environment, for a
    Julia that starts after. By plugin name: why not, for each whose packages
    do not fit in it, and what went wrong, for each that could not be brought
    for another reason (a download that failed), which the next call tries
    again."""

    left_out: dict[str, str] = {}
    failed: dict[str, str] = {}
    for plugin in plugins:
        try:
            if staged := stage(workspace, plugin):
                adopt(staged)
        except env_setup.EnvSetupError as exc:
            if env_setup.unsatisfiable(str(exc)):
                left_out[plugin.name] = env_setup.why_unsatisfiable(str(exc))
            else:
                failed[plugin.name] = str(exc).strip().splitlines()[-1]
    return left_out, failed
