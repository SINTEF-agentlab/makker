"""The Julia ``Pkg`` steps behind a project's environment.

How an environment is made, and when, is ``makker.julia.prepared``: every
project's is a copy of one prepared on the machine. Here are the steps it runs
in Julia: resolve, add a plugin's packages, develop a checkout, precompile,
and what Julia says about the warm-up package.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import tomli_w

from makker import progress
from makker.file_lock import file_lock
from makker.julia.progress import INSTALLING, TO_COMPILE, hear
from makker.julia.run import JuliaRunError, failure, output_tail, run_julia
from makker.plugins.base import Plugin
from makker.workspace import (
    SHARED_JULIA_PACKAGE_DIRNAME,
    WARM_FAILURE_MARKER,
    add_listed_packages,
    ensure_workspace_dir,
    env_declares_warm_packages,
    manifest_entries,
    project_deps,
    read_toml,
    record_warm_failure,
    warm_failure_is_current,
)


class EnvSetupError(RuntimeError):
    pass


def manifest_has_package(julia_project: Path, package: str) -> bool:
    """True if the env's ``Manifest.toml`` actually resolves ``package``.

    A ``Project.toml`` can list a dependency that the manifest never resolved
    (deps edited, or a template merged, without a follow-up ``Pkg.resolve`` /
    ``Pkg.instantiate``). Such a package is *declared* but not installed, and
    ``using <package>`` then fails at runtime with "is required but does not
    seem to be installed", even though ``makker doctor``'s Julia-runs check
    passes. Inspecting the manifest catches that before launch.
    """

    return package in manifest_entries(julia_project)


def project_has_package(julia_project: Path, package: str) -> bool:
    """True if ``package`` is a direct dependency in the env's Project.toml."""

    return package in project_deps(julia_project)


# One tab-separated "JPKG" line per resolved package: name, on-disk source dir,
# and whether it is a `Pkg.develop` checkout (writable) rather than a registry
# install. Run through a Julia subprocess to resolve installed sources without
# loading them; the JPKG tag lets the parser skip any unrelated output
# interleaved on stdout.
ENUMERATE_PACKAGES_CODE = (
    "import Pkg\n"
    "for (_u, _i) in Pkg.dependencies()\n"
    "    _i.source === nothing && continue\n"
    '    println("JPKG\\t", _i.name, "\\t", _i.source, "\\t", _i.is_tracking_path ? 1 : 0)\n'
    "end\n"
)


def parse_enumerated_packages(output: str) -> dict[str, tuple[Path, bool]]:
    """Parse ``ENUMERATE_PACKAGES_CODE`` output to ``{name: (source_dir, is_dev)}``.

    Lines without the JPKG tag and packages whose source dir no longer exists
    are skipped.
    """

    sources: dict[str, tuple[Path, bool]] = {}
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) != 4 or parts[0] != "JPKG":
            continue
        _, name, path, is_dev = (p.strip() for p in parts)
        candidate = Path(path)
        if name and candidate.is_dir():
            sources[name] = (candidate, is_dev == "1")
    return sources


def resolve_env_package_sources(julia_project: Path) -> dict[str, tuple[Path, bool]]:
    """Source dir + dev flag of every package the env resolves.

    Enumerates ``Pkg.dependencies()`` (reads the manifest, no loading/compiling)
    so the agent can browse the simulator, its dependencies, and anything it
    later installs at their real ``pkgdir`` paths. Returns ``{name: (source_dir,
    is_dev)}`` where ``is_dev`` marks a ``Pkg.develop`` checkout (writable).
    Best-effort: an unresolved manifest, missing Julia, or a vanished path
    yields ``{}``.
    """

    try:
        result = run_julia("-e", ENUMERATE_PACKAGES_CODE, project=julia_project, timeout=120)
    except JuliaRunError:
        return {}
    if result.returncode != 0:
        return {}
    return parse_enumerated_packages(result.stdout)


# Install deps without precompiling: auto-precompile is off so one package's
# precompile error can't abort the download/resolve step.
_INSTANTIATE = 'withenv("JULIA_PKG_PRECOMPILE_AUTO" => "0") do; Pkg.instantiate(); end'
# Precompile everything that can be, best-effort. GLMakie is a default dep but can
# fail to precompile on a headless box with no GL/display (Makie issue #2791); that
# must not break the env, so we swallow the rest (plotting then errors at use).
_PRECOMPILE = (
    "try; Pkg.precompile(); catch e; "
    '@warn "Some packages failed to precompile (continuing; GL plotting may be '
    'unavailable here)" exception=e; end'
)

# Which packages that is to compile, said first where a session shows how far it
# has come. Julia finds that out again for itself: seconds, before minutes.
_COUNT = (
    "try; ids = filter(p -> !(Base.in_sysimage(p) || Base.isprecompiled(p)), "
    "[Base.PkgId(id, info.name) for (id, info) in Pkg.dependencies()]); "
    f'isempty(ids) || println("{TO_COMPILE} ", join([p.name for p in ids], " ")); catch; end'
)


def _precompile(cmd: str = _PRECOMPILE) -> list[str]:
    return [cmd] if progress.current() is None else [_COUNT, cmd]


# ``Pkg.precompile`` is best-effort above, so its return says nothing about any one
# package. A plugin's warm package is the one whose outcome a session acts on
# (it loads without it, see ``julia.warmup``), so the same Julia process says
# whether it built, in a file next to the Project.toml.
WARM_REPORT_FILENAME = ".makker-warm-report"
_WARM_REPORT = (
    'try; id = Base.identify_package("{package}"); '
    f'write(joinpath(dirname(Base.active_project()), "{WARM_REPORT_FILENAME}"), '
    'id !== nothing && Base.isprecompiled(id) ? "ready" : "failed"); catch; end'
)


def _precompile_cmds(project: Path) -> list[str]:
    """``Pkg.precompile``, then Julia's word on whether the env's warm package built.

    A warm package on record as not building here is left out instead, by naming
    every other dependency: the bare call would spend another minute on it, and
    launch precompiles more often than the env changes.
    """

    deps = list(project_deps(project))
    shared = SHARED_JULIA_PACKAGE_DIRNAME
    package = next((name for name in deps if name.startswith(shared) and name != shared), None)
    if package is None:
        return _precompile()
    if warm_failure_is_current(project):
        others = json.dumps(sorted(name for name in deps if name != package))
        return _precompile(_PRECOMPILE.replace("Pkg.precompile()", f"Pkg.precompile({others})"))
    (project / WARM_REPORT_FILENAME).unlink(missing_ok=True)
    return [*_precompile(), _WARM_REPORT.replace("{package}", package)]


def _settle_warm_package(project: Path, *, quiet: bool = False) -> None:
    """Act on Julia's report after a precompile; without one, conclude nothing.
    ``quiet`` says of a package that did not build only where the session shows
    what its Julia is at."""

    report = project / WARM_REPORT_FILENAME
    try:
        built = report.read_text(encoding="utf-8").strip() == "ready"
        report.unlink()
    except OSError:
        return
    if built:
        (project / WARM_FAILURE_MARKER).unlink(missing_ok=True)
    elif quiet:
        record_warm_failure(project)
        if (session := progress.current()) is not None:
            session.say(slow_start())
    else:
        _record_warm_failure(project)


def slow_start() -> str:
    """What a session without its warm package is like, and what may help."""

    from makker.julia.requirements import check_julia

    return (
        f"The fast start-up could not be prepared on Julia {check_julia().version_str}. "
        "Makker works as usual, but the first solve and the first plot of a session are "
        "slower. Updating Julia may fix it; Makker tries again when Julia or the "
        "packages change."
    )


def _record_warm_failure(project: Path) -> None:
    """Remember that the warm package does not build here, and tell the user once."""

    record_warm_failure(project)
    print(f"warning: {slow_start()}", file=sys.stderr, flush=True)


def note_warm_load_failure(project: Path, error: str) -> None:
    """A session found that the warm package does not build, in an env with no
    current record of that: its packages changed since it was compiled, or it is
    the folder's own project, which Makker does not compile. Any other load
    error may not repeat, so it is not recorded."""

    if "failed to precompile" in error.lower() and env_declares_warm_packages(project):
        _record_warm_failure(project)


def develop_checkout(project: Path, package: str, source: Path) -> None:
    """Develop the checkout ``source`` of ``package`` in the environment in
    ``project``, with the checkout's own compat bounds in place of the
    prepared ones. Raises ``EnvSetupError`` when it does not resolve, and
    leaves the environment as it was."""

    with _checkout_compat(project, package, source):
        _run_pkg(
            project,
            ["using Pkg", f'Pkg.develop(path=raw"{source}")', _INSTANTIATE],
            capture=True,
        )


@contextmanager
def _checkout_compat(project: Path, package: str, source_path: Path) -> Iterator[None]:
    """Let a plugin package's checkout decide its own compat; roll back on failure.

    The prepared environment bounds the package and the packages it shares
    with others (Jutul, say) to the released versions this install was made
    for. A checkout can be ahead of those: an unreleased JutulDarcy that needs a
    newer Jutul. So drop the bound on the package and on every package the
    checkout itself declares compat for, and let the checkout's bounds govern.
    """
    project_file = project / "Project.toml"
    before = project_file.read_bytes()
    data = tomllib.loads(before.decode("utf-8"))
    try:
        source = tomllib.loads((source_path / "Project.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise EnvSetupError(f"Cannot read {source_path}/Project.toml: {exc}") from exc
    wanted = data.get("deps", {}).get(package)
    if source.get("name") != package or (wanted is not None and source.get("uuid") != wanted):
        raise EnvSetupError(f"{source_path} must be a {package} checkout with its UUID")
    compat = data.get("compat", {})
    source_compat = source.get("compat", {})
    relaxed = [
        name for name in compat if name == package or (name in source_compat and name != "julia")
    ]
    backups = {project_file: before, **{p: p.read_bytes() for p in project.glob("Manifest*.toml")}}
    if relaxed:
        for name in relaxed:
            compat.pop(name)
        project_file.write_text(tomli_w.dumps(data), encoding="utf-8")
    try:
        yield
    except BaseException:
        for path in project.glob("Manifest*.toml"):
            if path not in backups:
                path.unlink()
        for path, contents in backups.items():
            path.write_bytes(contents)
        raise


def precompile_env(project: Path, *, capture: bool = False) -> None:
    """Instantiate and precompile the env in place; bakes the warm-up packages.

    Idempotent and quick when the env is already precompiled. Streams Julia's
    progress so a real bake reads as work in progress, not a hang, unless
    ``capture``: a running session has a screen of its own there.
    Precompile is best-effort (a headless GLMakie failure is warned, not fatal);
    a hard instantiate failure raises ``EnvSetupError``.
    """
    cmds = ["using Pkg", _INSTANTIATE, *_precompile_cmds(project)]
    _run_pkg(project, cmds, capture=capture, echo=False)
    _settle_warm_package(project, quiet=capture)


def uncompiled(project: Path, packages: Sequence[str]) -> list[str]:
    """Those of ``packages`` the environment in ``project`` has no compiled code
    for. A precompile is best-effort and goes on past a package that failed, or
    whose compile was killed; this says which. Nothing where Julia cannot say."""

    if not packages:
        return []
    code = (
        "for n in ARGS; id = Base.identify_package(n); "
        "(id === nothing || !Base.isprecompiled(id)) && println(n); end"
    )
    try:
        result = run_julia("-e", code, *packages, project=project, timeout=600.0)
    except JuliaRunError:
        return []
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip() in packages]


def julia_probe(project: Path, *, timeout: float = 600.0) -> tuple[bool, str]:
    """Run a trivial eval in ``project``; ``(ok, output tail)`` for diagnosis.

    The kernel's server is stdlib-only, so the real failure mode is a broken or
    half-resolved manifest. One probe shared by env verification and doctor.
    """
    try:
        result = run_julia("-e", "print(1 + 1)", project=project, timeout=timeout)
    except JuliaRunError as exc:
        return False, str(exc)
    if result.returncode == 0:
        return True, ""
    return False, output_tail(result)


# The bounds of a list have chosen its versions: without them, a project can add a
# package that needs a newer one.
_UNBOUND = """let file = Base.active_project(), project = Pkg.TOML.parsefile(file)
    delete!(project, "compat")
    open(io -> Pkg.TOML.print(io, project), file, "w")
end"""


def resolve_and_instantiate(
    project: Path, *, precompile: bool = True, capture: bool = False
) -> None:
    """Resolve the manifest with today's versions within the bounds the list has,
    drop the bounds, and install deps.

    Plain ``Pkg.instantiate`` errors if a dep appears in Project.toml but
    not the Manifest.toml (e.g. after auto-syncing new deps in). Running
    ``Pkg.resolve`` first updates the manifest from Project.toml before
    install.

    ``Pkg.resolve`` assumes the General registry already exists and fails with
    "no registries have been installed" on a fresh Julia depot (unlike
    ``Pkg.instantiate``, ``resolve`` does not bootstrap it). So install General
    first when none is reachable. ``resolve`` does not update one either, so that
    comes before it; offline, the one there is stays in use.

    ``precompile=False`` installs without the (potentially minutes-long) precompile
    bake, for a caller that compiles afterwards with ``precompile_env``.
    ``capture=True`` hides Julia's output and folds a failure into a short
    ``EnvSetupError`` instead of dumping a backtrace.
    """

    cmds = [
        "using Pkg",
        'isempty(Pkg.Registry.reachable_registries()) && Pkg.Registry.add("General")',
        "try; Pkg.Registry.update(); catch; end",
        "Pkg.resolve()",
        _UNBOUND,
        "Pkg.resolve()",
        _INSTANTIATE,
    ]
    if precompile:
        cmds += _precompile()
    _run_pkg(project, cmds, capture=capture)


def _run_pkg(project: Path, cmds: list[str], *, capture: bool = False, echo: bool = True) -> None:
    code = "; ".join(cmds)
    if echo and not capture:
        print(f"$ julia --project={project} --startup-file=no -e {code}")
    # Under a virtual display on headless Linux, because the @compile_workload
    # bakes save a real GLMakie figure (the shared Makker package, and each
    # Makker<Sim> package's _warm_plot). Captured where a caller wants a short
    # error, not a page of backtrace (a running session has a screen of its
    # own, and shows its progress); otherwise streamed, so a real bake reads as
    # work, not a hang.
    heard = None
    if capture and (session := progress.current()) is not None:
        session.step(INSTALLING)
        heard = partial(hear, session)
    try:
        result = run_julia("-e", code, project=project, capture=capture, display=True, heard=heard)
    except JuliaRunError as exc:
        raise EnvSetupError(str(exc)) from exc
    if result.returncode != 0:
        # Spelled out because the status that matters here carries no message of
        # its own: a Julia killed for memory while precompiling prints nothing.
        raise EnvSetupError(failure(result))


# ---------------------------------------------------------------------------
# A project's environment, one maker at a time.


@contextmanager
def workspace_env_lock(workspace: Path):
    """Serialize env preparation across sessions and processes sharing a workspace."""
    with file_lock(ensure_workspace_dir(workspace) / "env-prepare.lock"):
        yield


# ``Pkg.resolve`` holds every version in the manifest fixed, so what it is asked to
# add either fits beside what is installed or fails at once, with the reason. Its
# first line, which names the package, is said again after a long one: the end of
# the output is what a caller gets.
_RESOLVE_AS_INSTALLED = (
    "try Pkg.resolve() catch e; said = sprint(showerror, e); "
    'print(stderr, said, "\\n", first(split(said, "\\n"))); exit(1) end'
)


# Puts what two bounds on the package ``name`` both allow in the project file, or
# refuses in Pkg's own words where they allow no version in common.
_HOLD_BOTH = """let (name, ours, theirs) = {clash}, file = Base.active_project()
    both = intersect(Pkg.Versions.semver_spec(ours), Pkg.Versions.semver_spec(theirs))
    if isempty(both)
        println(stderr, "empty intersection between ", name, "@", ours,
                " and project compatibility ", theirs)
        exit(1)
    end
    said(bound) = bound.n == 0 ? "0" : join(bound.t[1:bound.n], ".")
    project = Pkg.TOML.parsefile(file)
    project["compat"][name] = join(
        [r.upper.n == 0 ? ">= $(said(r.lower))" : "$(said(r.lower)) - $(said(r.upper))"
         for r in both.ranges], ", ")
    open(io -> Pkg.TOML.print(io, project), file, "w")
end"""


def _clashing_bounds(project: Path, template: Path) -> list[str]:
    """The packages the environment in ``project`` and a plugin's own list bound
    differently, each with both bounds, as Julia tuples."""
    ours, theirs = (read_toml(at / "Project.toml").get("compat", {}) for at in (project, template))
    return [
        f"({', '.join(json.dumps(each) for each in (name, ours[name], bound))})"
        for name, bound in theirs.items()
        if name != "julia" and ours.get(name, bound) != bound
    ]


def add_plugin_packages(
    plugin: Plugin, project: Path, held: Mapping[str, Path], *, capture: bool = True
) -> None:
    """Add a plugin's Julia packages to the environment in ``project``.

    ``held`` is where the machine holds the packages Makker ships; the
    environment names them there. The versions the environment has stay where
    the plugin's fit beside them and move where they do not, which is how
    ``Pkg.add`` resolves, and a package both bound keeps to both bounds. Raises
    ``EnvSetupError`` when there is no such set.
    """

    template = plugin.julia.env
    clashes = _clashing_bounds(project, template)
    added = add_listed_packages(template, project, held)
    steps = []
    if registered := sorted(set(added) - set(held)):
        # ``Pkg.add`` fails on a package listed by path that the Manifest does
        # not have yet ("type Nothing has no field path"): those are developed
        # first.
        if paths := [held[name] for name in added if name in held]:
            specs = ", ".join(f'Pkg.PackageSpec(path=raw"{path.as_posix()}")' for path in paths)
            steps.append(f"Pkg.develop([{specs}])")
        steps.append(f"Pkg.add({json.dumps(registered)})")
    cmds = [
        "using Pkg",
        *(_HOLD_BOTH.replace("{clash}", clash) for clash in clashes),
        *(
            _RESOLVE_AS_INSTALLED.replace(
                "Pkg.resolve()", f'withenv(() -> {step}, "JULIA_PKG_PRECOMPILE_AUTO" => "0")'
            )
            for step in steps
        ),
        _RESOLVE_AS_INSTALLED,
        _INSTANTIATE,
    ]
    _run_pkg(project, cmds, capture=capture, echo=False)


def develop_held(project: Path, held: Sequence[Path]) -> None:
    """Develop the packages Makker holds at ``held`` in the environment in
    ``project``, and resolve the rest of what it lists around them. Raises
    ``EnvSetupError`` with Pkg's reason where they do not fit."""

    # Written as ``[sources]`` names them, with forward slashes on every system.
    specs = ", ".join(f'Pkg.PackageSpec(path=raw"{path.as_posix()}")' for path in held)
    step = f"Pkg.develop([{specs}])" if held else "Pkg.resolve()"
    step = f'withenv(() -> {step}, "JULIA_PKG_PRECOMPILE_AUTO" => "0")'
    cmds = ["using Pkg", _RESOLVE_AS_INSTALLED.replace("Pkg.resolve()", step), _INSTANTIATE]
    _run_pkg(project, cmds, capture=True, echo=False)


_UNSATISFIABLE = re.compile(r"Unsatisfiable requirements detected for package (\S+)")
# The same refusal for a package the environment has already: a version the
# compat entry being added rules out.
_OUTSIDE_COMPAT = re.compile(
    r"empty intersection between (\S+?)@(.+?) and project compatibility ([^\n]+)"
)


def unsatisfiable(error: str) -> bool:
    """Whether a failed ``Pkg`` step is the resolver's refusal: no set of versions
    has every package asked for. Any other failure (a download that times out, a
    Julia that was stopped) says nothing about whether the packages fit."""

    return _UNSATISFIABLE.search(error) is not None or _OUTSIDE_COMPAT.search(error) is not None


def why_unsatisfiable(error: str) -> str:
    """Pkg's reason for a failed resolve in one line: the package, and what rules it out."""

    if held := _OUTSIDE_COMPAT.search(error):
        name, version, wanted = held.groups()
        return f"this project has {name} {version}, and it asks for {name} {wanted.strip()}"
    package = _UNSATISFIABLE.search(error)
    cause = re.search(
        r"restricted by compatibility requirements with (\S+)[^\n]*no versions left", error
    )
    if package and cause:
        return (
            f"{cause.group(1)} and the rest of this project need different versions "
            f"of {package.group(1)}"
        )
    return error.strip().splitlines()[-1] if error.strip() else "the packages did not resolve"
