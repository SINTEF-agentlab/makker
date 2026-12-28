"""Julia in a project without a simulator of its own: the packages prepared on
the machine, the project's copy of them, the REPL that starts on its first
call, and a simulator that is added to it."""

from __future__ import annotations

import asyncio
import tomllib
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from _config import write_config
from makker.agent.prompts import assemble_session_prompt
from makker.agent.tools import make_run_julia_tool
from makker.julia import prepared
from makker.julia.env_setup import EnvSetupError
from makker.julia.repl import JuliaRepl
from makker.julia.requirements import JuliaCheck, JuliaRequirementError
from makker.lab.fakes import FakeJulia
from makker.session import Session
from makker.session_host import SessionHost
from makker.workspace import workspace_julia_env


@pytest.fixture
def julia(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand in for Julia: a version on PATH, and a resolve that writes a manifest."""
    seen: dict[str, Any] = {"resolved": [], "version": (1, 12, 3)}

    def check() -> JuliaCheck:
        version = seen["version"]
        text = ".".join(str(n) for n in version)
        return JuliaCheck(found=True, path="/bin/julia", version=version, version_str=text)

    def resolve(project: Path, *, precompile: bool = True, capture: bool = False) -> None:
        seen["resolved"].append((project, capture))
        (project / "Manifest.toml").write_text(f"# resolved {len(seen['resolved'])}\n")

    seen["check"] = check
    monkeypatch.setattr("makker.julia.requirements.check_julia", check)
    monkeypatch.setattr("makker.julia.env_setup.resolve_and_instantiate", resolve)
    monkeypatch.setattr("makker.julia.env_setup.julia_probe", lambda project: (True, ""))
    return seen


@pytest.fixture
def pkg(julia: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand in for Pkg: it writes a manifest of what the project lists, in the
    versions ``versions`` names, and finds no set of versions that has all of ``clash``.
    Each of ``fails`` is how one step fails for another reason, in turn."""
    julia.update(ran=[], versions={}, clash=set(), fails=[])

    def run_pkg(project: Path, cmds: list[str], *, capture: bool = False, echo: bool = True):
        julia["ran"].append((project, cmds, capture))
        if julia["fails"]:
            raise EnvSetupError(f"Julia failed (exit code 1):\n{julia['fails'].pop(0)}")
        listed = tomllib.loads((project / "Project.toml").read_text(encoding="utf-8"))["deps"]
        if julia["clash"] and julia["clash"] <= set(listed):
            first, other = sorted(julia["clash"])[:2]
            if not capture:  # what Pkg said is on the terminal, and not in the error
                raise EnvSetupError("Julia failed (exit code 1); see output above")
            raise EnvSetupError(
                f"Unsatisfiable requirements detected for package {first} [8221]:\n"
                f" restricted by compatibility requirements with {other} [0000] to versions: "
                "0.1 or uninstalled — no versions left"
            )
        versions = julia["versions"]
        entries = (
            f'[[deps.{name}]]\nuuid = "{uuid}"\nversion = "{versions.get(name, "1.0.0")}"\n'
            for name, uuid in listed.items()
        )
        (project / "Manifest.toml").write_text("\n".join(entries), encoding="utf-8")

    monkeypatch.setattr("makker.julia.env_setup._run_pkg", run_pkg)
    return julia


def _jutuldarcy() -> Any:
    from makker.plugins import environments

    return environments.get("jutuldarcy")


def _deps(env: Path) -> dict[str, str]:
    return tomllib.loads((env / "Project.toml").read_text(encoding="utf-8"))["deps"]


def test_the_base_is_prepared_once_with_the_runtime_at_one_place(julia: dict[str, Any]) -> None:
    assert not prepared.ready()
    base = prepared.prepare_base()

    project = tomllib.loads((base / "Project.toml").read_text(encoding="utf-8"))
    assert set(prepared.base_packages()) | {"Makker"} == set(project["deps"])
    # The runtime is not copied into the environment: it is named where it lies.
    assert project["sources"]["Makker"]["path"] == prepared.held_dir().as_posix()
    assert (prepared.held_dir() / "Project.toml").is_file()
    assert julia["resolved"] == [(base, False)] and prepared.ready()

    prepared.prepare_base(quiet=True)
    assert len(julia["resolved"]) == 1  # prepared already
    prepared.prepare_base(force=True, quiet=True)
    assert julia["resolved"][1:] == [(base, True)]

    # Another Julia compiles its own: the base is prepared for the one on PATH.
    julia["version"] = (1, 13, 0)
    assert not prepared.ready()


def test_a_runtime_that_changed_is_prepared_again(
    julia: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from makker import workspace

    runtime = tmp_path / "Makker"
    shutil.copytree(workspace.shared_julia_package_path(), runtime)
    monkeypatch.setattr(workspace, "shared_julia_package_path", lambda: runtime)
    monkeypatch.setattr(prepared, "shared_julia_package_path", lambda: runtime)
    prepared.prepare_base()
    assert prepared.ready()

    source = runtime / "src" / "Makker.jl"
    source.write_text(source.read_text() + "\n# changed\n")
    assert not prepared.ready()
    prepared.prepare_base()
    assert "# changed" in (prepared.held_dir() / "src" / "Makker.jl").read_text()


def test_a_base_that_does_not_start_is_not_called_prepared(
    julia: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "makker.julia.env_setup.julia_probe", lambda project: (False, "no such package")
    )
    with pytest.raises(EnvSetupError, match="no such package"):
        prepared.prepare_base()
    assert not prepared.ready()


def test_a_preparation_that_fails_leaves_what_was_prepared_and_projects_run_on(
    pkg: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline after an update, no project could start Julia: the old base was
    gone before the new one was resolved."""
    from makker.julia import env_setup

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    env = prepared.project_env(old).path
    files = {p.name: p.read_bytes() for p in prepared.env_dir().iterdir()}
    resolve = env_setup.resolve_and_instantiate

    def offline(project: Path, **_: Any) -> None:
        (project / "Manifest.toml").write_text("half a list", encoding="utf-8")
        raise EnvSetupError("Julia failed (exit code 1):\ncould not download CSV")

    monkeypatch.setattr(env_setup, "resolve_and_instantiate", offline)
    with pytest.raises(EnvSetupError, match="could not download"):
        prepared.prepare_base(force=True)
    assert {p.name: p.read_bytes() for p in prepared.env_dir().iterdir()} == files

    pkg["version"] = (1, 13, 0)  # so the base is prepared again
    made = prepared.project_env(old)
    assert made.path == env and "could not download CSV" in made.note
    assert "as it was" in made.note and prepared.due(old)
    with pytest.raises(EnvSetupError, match="could not download"):
        prepared.project_env(new)  # nothing to go on with there

    # A preparation that was killed left the old one aside: that one comes back.
    prepared.env_dir().rename(prepared.env_dir().with_name("base.before"))
    prepared.env_dir().mkdir()
    with pytest.raises(EnvSetupError):
        prepared.prepare_base(force=True)
    assert {p.name: p.read_bytes() for p in prepared.env_dir().iterdir()} == files

    monkeypatch.setattr(env_setup, "resolve_and_instantiate", resolve)
    prepared.project_env(old)
    assert prepared.ready() and prepared.current(old)
    assert [p.name for p in prepared.env_dir().parent.iterdir()] == ["base"]


def test_a_project_gets_a_copy_of_the_base_at_its_first_call(
    julia: dict[str, Any], tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    env, note, *_ = prepared.project_env(workspace)

    assert env == workspace_julia_env(workspace)
    base = prepared.env_dir()
    for name in ("Project.toml", "Manifest.toml"):
        assert (env / name).read_text() == (base / name).read_text()
    # Nothing was prepared here, so that is done first, quietly, and said.
    assert julia["resolved"] == [(base, True)]
    assert note is not None and str(env) in note and "compiled for this machine" in note

    assert prepared.project_env(workspace) == prepared.Made(env)  # made already

    other = tmp_path / "other"
    other.mkdir()
    _, note, *_ = prepared.project_env(other)
    assert note is not None and "compiled" not in note  # a copy, in no time
    assert len(julia["resolved"]) == 1


def _developed(pkg: dict[str, Any]) -> list[str]:
    """The Pkg steps that developed Makker's own packages where the machine holds
    them, as Julia code; not those that add a plugin's packages, which develop
    its own package first."""
    steps = ["; ".join(cmds) for _, cmds, _ in pkg["ran"]]
    return [step for step in steps if "Pkg.develop" in step and "Pkg.add(" not in step]


def test_a_project_follows_a_renewed_base_and_keeps_what_it_added(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    plain, added = tmp_path / "plain", tmp_path / "added"
    for workspace in (plain, added):
        workspace.mkdir()
        prepared.project_env(workspace)
    env = workspace_julia_env(added)
    own = env / "Project.toml"
    own.write_text(own.read_text().replace("[deps]\n", '[deps]\nTides = "0000"\n', 1))
    preferences = '[MPIPreferences]\nbinary = "system"\n'
    (env / "LocalPreferences.toml").write_text(preferences, encoding="utf-8")

    prepared.prepare_base(force=True)
    pkg["resolved"].clear()
    renewed = (prepared.env_dir() / "Manifest.toml").read_text()

    # An untouched copy is replaced by the new versions, in no time.
    plain_env, note, *_ = prepared.project_env(plain)
    assert (plain_env / "Manifest.toml").read_text() == renewed and note is None
    assert pkg["resolved"] == [] and pkg["ran"] == []
    # One the project added to is kept: Makker's own packages in it are
    # developed from where this Makker holds them, and the rest resolved.
    note = prepared.project_env(added).note
    [developed] = _developed(pkg)
    assert f'path=raw"{prepared.held_dir().as_posix()}"' in developed
    assert "Tides" in _deps(env) and "what the project added to it stays" in note
    assert (env / "LocalPreferences.toml").read_text(encoding="utf-8") == preferences
    assert prepared.current(added) and not prepared.due(added)
    ran = len(pkg["ran"])
    prepared.project_env(added)
    assert len(pkg["ran"]) == ran  # once per renewal


def test_a_copy_made_again_drops_the_warm_failure_of_the_build_before(
    julia: dict[str, Any], tmp_path: Path
) -> None:
    from makker.workspace import WARM_FAILURE_MARKER

    workspace = tmp_path / "project"
    workspace.mkdir()
    env = prepared.project_env(workspace).path
    (env / WARM_FAILURE_MARKER).write_text("failed\n", encoding="utf-8")
    # A renewed Makker builds the warm package where the older one did not.
    prepared.prepare_base(force=True, quiet=True)
    assert not (prepared.env_dir() / WARM_FAILURE_MARKER).exists()
    assert prepared.project_env(workspace).path == env
    assert (env / "Manifest.toml").read_text() == (prepared.env_dir() / "Manifest.toml").read_text()
    assert not (env / WARM_FAILURE_MARKER).exists()


def test_a_warm_package_that_did_not_build_is_said_once(
    julia: dict[str, Any], tmp_path: Path
) -> None:
    from makker.workspace import record_warm_failure

    record_warm_failure(prepared.prepare_base())
    note = prepared.project_env(tmp_path).note
    assert "first solve and the first plot of a session are slower" in note
    assert prepared.project_env(tmp_path).note is None


def test_what_keeps_makkers_packages_from_coming_up_to_date_is_said_and_tried_again(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = prepared.project_env(workspace).path
    own = env / "Project.toml"
    own.write_text(own.read_text().replace("[deps]\n", '[deps]\nTides = "0000"\n', 1))
    prepared.prepare_base(force=True)

    # What the project added does not fit beside Makker's packages now.
    pkg["clash"] = {"Makker", "Tides"}
    note = prepared.project_env(workspace).note
    assert "could not be brought up to date beside what the project added" in note
    assert "Tides" in note and "the next session tries again" in note
    assert "Tides" in _deps(env)  # nothing the project added is taken away
    assert prepared.due(workspace) and not prepared.current(workspace)
    # Nor is it lost to a Julia that fails for another reason.
    pkg["clash"] = set()
    pkg["fails"] = ["ERROR: the registry could not be reached"]
    note = prepared.project_env(workspace).note
    assert "the registry could not be reached" in note and prepared.due(workspace)

    # The next session that can, does it, once.
    note = prepared.project_env(workspace).note
    assert "what the project added to it stays" in note
    assert prepared.current(workspace) and len(_developed(pkg)) == 3


def test_an_older_environment_gets_the_packages_every_environment_has_now(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    base = sorted(prepared.base_packages())
    old, clashing = tmp_path / "old", tmp_path / "clashing"
    for workspace in (old, clashing):
        workspace.mkdir()
        env = prepared.project_env(workspace).path
        # What an earlier Makker made: its own runtime and the simulator, little else.
        uuid = _deps(env)[prepared.RUNTIME]
        listed = f'[deps]\n{prepared.RUNTIME} = "{uuid}"\nTides = "0000"\n'
        (env / "Project.toml").write_text(listed, encoding="utf-8")
    prepared.prepare_base(force=True)

    prepared.project_env(old)
    assert set(base) | {"Tides", prepared.RUNTIME} == set(_deps(workspace_julia_env(old)))
    # Where one of them does not fit beside what the project has, it goes on without them.
    pkg["clash"] = {"Distributions", "Tides"}
    note = prepared.project_env(clashing).note
    env = workspace_julia_env(clashing)
    assert set(_deps(env)) == {"Tides", prepared.RUNTIME} and prepared.current(clashing)
    assert "Distributions" in note and "could not be added" in note and "Pkg.add" in note


def test_makkers_own_packages_are_not_taken_from_where_another_data_folder_had_them(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    # A project folder copied with its environment, or a data folder that has
    # moved: the environment names Makker's packages where they lay before, and
    # that place may still be there, with the packages as they were.
    plugin = _jutuldarcy()
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = prepared.project_env(workspace, [plugin]).path
    here, before = prepared.machine_dir().as_posix(), (tmp_path / "before" / "julia").as_posix()
    listed = env / "Project.toml"
    text = listed.read_text(encoding="utf-8")
    assert text.count(here) >= 2  # the runtime and the plugin's warm-up package
    listed.write_text(text.replace(here, before), encoding="utf-8")
    for spec in tomllib.loads(text)["sources"].values():
        (Path(before) / "runtime" / Path(spec["path"]).name).mkdir(parents=True)

    pkg["versions"]["JutulDarcy"] = "2.0.0"
    prepared.prepare(plugin, force=True, quiet=True)
    prepared.project_env(workspace, [plugin])

    # Named, and developed, where this machine holds them.
    sources = tomllib.loads((env / "Project.toml").read_text(encoding="utf-8"))["sources"]
    assert {name: Path(spec["path"]) for name, spec in sources.items()} == prepared.held(plugin)
    [developed] = _developed(pkg)
    assert before not in developed and developed.count(here) == len(sources)
    assert 'version = "2.0.0"' in (env / "Manifest.toml").read_text()


def test_a_folder_as_the_release_before_plugins_left_it_goes_through_the_update(
    pkg: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """As 0.6.0 left a project: the simulator under its old key in the config,
    and an environment that is the simulator's list with Makker's own packages
    in folders of its own, named by relative paths."""
    from makker.interfaces.cli import upgrade
    from makker.workspace import load_workspace_config

    workspace = tmp_path / "project"
    env = workspace_julia_env(workspace)
    for own in ("Makker", "MakkerJutulDarcy"):
        (env / own / "src").mkdir(parents=True)
        (env / own / "Project.toml").write_text(f'name = "{own}"\n', encoding="utf-8")
    config = workspace / ".makker" / "config.toml"
    config.write_text('[workspace]\nsimulator = "jutuldarcy"\n', encoding="utf-8")
    listed = {**_deps(_jutuldarcy().julia.env), "Tides": "0000"}  # and one the user added
    assert {"Makker", "MakkerJutulDarcy", "JutulDarcy"} <= set(listed)
    lines = ["[deps]", *(f'{name} = "{uuid}"' for name, uuid in listed.items())]
    lines += ["", "[sources]", 'Makker = {path = "Makker"}']
    lines += ['MakkerJutulDarcy = {path = "MakkerJutulDarcy"}', ""]
    (env / "Project.toml").write_text("\n".join(lines), encoding="utf-8")
    (env / "Manifest.toml").write_text("", encoding="utf-8")
    (env / ".makker-template").write_text("{}", encoding="utf-8")

    assert load_workspace_config(workspace).plugins == ("jutuldarcy",)
    plugins = upgrade.env_plugins(workspace)
    assert [plugin.name for plugin in plugins] == ["jutuldarcy"]
    assert upgrade.env_behind(workspace)

    assert upgrade.update_workspace_env(workspace, sysimage="off") == 0
    # The machine had nothing prepared: that is said, and done first.
    assert "(the base, JutulDarcy), which takes a few minutes" in capsys.readouterr().out
    # Makker's own packages are at their one place now, and what the user
    # added is still there.
    assert not (env / "Makker").exists() and not (env / "MakkerJutulDarcy").exists()
    sources = tomllib.loads((env / "Project.toml").read_text(encoding="utf-8"))["sources"]
    assert Path(sources["Makker"]["path"]) == prepared.held_dir()
    assert (
        Path(sources["MakkerJutulDarcy"]["path"]) == prepared.held(plugins[0])["MakkerJutulDarcy"]
    )
    assert len(_developed(pkg)) == 1 and {"JutulDarcy", "Tides"} <= set(_deps(env))
    assert prepared.current(workspace, plugins) and not upgrade.env_behind(workspace)


def test_an_environment_an_earlier_makker_made_is_said_to_be_outdated(
    julia: dict[str, Any], tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = prepared.project_env(workspace).path
    assert not prepared.outdated(env)
    (env / "Project.toml").write_text("[deps]\n", encoding="utf-8")  # as 0.6.0 left it
    (env / prepared.STAMP).unlink()
    assert prepared.outdated(env)
    assert not prepared.outdated(tmp_path / "none")


def test_a_julia_that_is_too_old_is_said_before_anything_is_made(
    julia: dict[str, Any], tmp_path: Path
) -> None:
    julia["version"] = (1, 6, 7)
    with pytest.raises(JuliaRequirementError, match=r"1\.6\.7"):
        prepared.project_env(tmp_path)
    assert julia["resolved"] == []


async def test_the_repl_starts_on_its_first_call() -> None:
    started: list[Path] = []
    kernel = FakeJulia()

    async def start(project: Path) -> FakeJulia:
        started.append(project)
        return kernel

    repl = JuliaRepl(
        Path("/work"), start=start, prepare=lambda ws: prepared.Made(ws / "env", "Made it.")
    )
    assert repl.kernel is None
    await repl.restart()  # nothing runs, so nothing to restart
    assert started == [] and repl.env_note is None

    await repl.eval("1 + 1")
    await repl.eval("2 + 2")
    assert started == [Path("/work/env")] and repl.env_note == "Made it."
    assert kernel.calls == ["1 + 1", "2 + 2"]
    # What the kernel has beyond the REPL's own calls is the kernel's.
    assert repl.calls is kernel.calls


async def _call(tool, **args) -> str:
    msg = await tool.ainvoke({"type": "tool_call", "name": tool.name, "id": "c1", "args": args})
    return str(getattr(msg, "content", msg))


async def test_an_environment_goes_on_being_made_behind_a_session_that_closed() -> None:
    import threading

    release = threading.Event()

    def prepare(folder: Path) -> prepared.Made:
        assert release.wait(10)
        return prepared.Made(folder)

    async def start(project: Path) -> FakeJulia:
        return FakeJulia()

    repl = JuliaRepl(Path("project"), start=start, prepare=prepare)
    begun = repl.begin()
    await asyncio.sleep(0.05)
    begun.cancel()  # the session closes
    await asyncio.wait([begun])
    await repl.aclose()
    # The front end says so and waits: what is compiled is kept for the next session.
    assert repl.preparing and repl.kernel is None
    release.set()
    await repl.prepared()
    assert not repl.preparing and repl.kernel is None


async def test_run_julia_says_once_where_the_environment_was_made(tmp_path: Path) -> None:
    async def start(project: Path) -> FakeJulia:
        return FakeJulia()

    repl = JuliaRepl(
        tmp_path, start=start, prepare=lambda ws: prepared.Made(ws, "Made the environment.")
    )
    session = Session.create(julia=repl, state_root=tmp_path / "state")
    tool = make_run_julia_tool(session)

    assert (await _call(tool, code="1 + 1")).endswith("[harness] Made the environment.")
    assert "[harness]" not in await _call(tool, code="1 + 1")


async def test_reset_julia_starts_it_on_a_plugins_own_environment_or_a_folder(
    tmp_path: Path,
) -> None:
    from makker.agent.tools import make_reset_julia_tool

    started: list[Path] = []

    async def start(project: Path) -> FakeJulia:
        if project.name == "broken":
            raise RuntimeError("Julia did not start")
        started.append(project)
        return FakeJulia()

    own = tmp_path / ".makker" / "julia-envs" / "battmo"
    (tmp_path / "study").mkdir()
    (tmp_path / "broken").mkdir()
    repl = JuliaRepl(
        tmp_path, start=start, prepare=lambda ws: prepared.Made(ws / "env", apart={"battmo": own})
    )
    session = Session.create(julia=repl, state_root=tmp_path / "state", workspace=tmp_path)
    reset = make_reset_julia_tool(session)
    await repl.eval("1 + 1")

    said = await _call(reset, environment="battmo")
    assert said.startswith(f"Julia started again on the environment in {own}")
    assert repl.chosen == "battmo" and started[-1] == own
    await _call(reset, environment="study/Project.toml")
    assert started[-1] == tmp_path / "study"
    # A name that is nothing is said before Julia is stopped.
    wrong = await _call(reset, environment="nowhere")
    assert wrong.startswith("ERROR: Julia was not started on nowhere")
    assert '"project", "battmo"' in wrong and repl.env_dir == tmp_path / "study"
    # Where Julia does not start, it stays on the one it was on, and so do jobs.
    with pytest.raises(RuntimeError):
        await repl.use(tmp_path / "broken")
    assert repl.env_dir == tmp_path / "study" and repl.chosen == tmp_path / "study"
    await _call(reset, environment="project")
    assert repl.chosen is None and started[-1] == tmp_path / "env"
    assert len(started) == 4


def test_julia_on_a_folder_makker_did_not_make_has_the_projects_behind_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from makker.session_julia import behind

    made = prepared.Made(tmp_path / "env")
    monkeypatch.delenv("JULIA_LOAD_PATH", raising=False)
    assert behind(tmp_path / "env", made) == {}
    # An empty entry is Julia's own load path, so the folder's packages come first.
    project_behind = {"JULIA_LOAD_PATH": os.pathsep + str(tmp_path / "env")}
    assert behind(tmp_path / "study", made) == project_behind
    monkeypatch.setenv("JULIA_LOAD_PATH", "/mine")
    assert behind(tmp_path / "study", made)["JULIA_LOAD_PATH"].startswith("/mine" + os.pathsep)


def test_the_projects_plugins_are_in_julia_behind_a_folder_but_not_in_a_plugins_own(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from makker.plugins.base import JuliaPackages, Plugin
    from makker.session_julia import reached

    def env(name: str, *packages: str) -> Path:
        folder = tmp_path / name
        folder.mkdir(parents=True)
        deps = "".join(f'{package} = "{i}"\n' for i, package in enumerate(packages))
        (folder / "Project.toml").write_text(f"[deps]\n{deps}", encoding="utf-8")
        return folder

    project = env("env", "JutulDarcy")
    study = env("study", "Example")
    own = env(".makker/julia-envs/battmo", "BattMo")
    jutul, battmo = (
        Plugin(name=n, title=n, julia=JuliaPackages(env=tmp_path, package=p))
        for n, p in (("jutuldarcy", "JutulDarcy"), ("battmo", "BattMo"))
    )
    made = prepared.Made(project, apart={"battmo": own})

    def on(chosen, env_dir):
        julia = SimpleNamespace(chosen=chosen, made=made)
        return [p.name for p in reached([jutul, battmo], julia, project, env_dir)]

    assert on(None, project) == ["jutuldarcy"]
    assert on(study, study) == ["jutuldarcy"]
    assert on("battmo", own) == ["battmo"]


async def test_the_figures_a_run_julia_call_saved_reach_the_user_and_the_model(
    tmp_path: Path,
) -> None:
    from PIL import Image

    from makker.agent.pictures import saved_note
    from makker.kernel.result import EvalResult
    from makker.trace.schema import ARTIFACT

    figures = tmp_path / "state" / "julia-figures"

    def draw(code: str) -> EvalResult:
        """What Julia's side does: a PNG per figure, and its title beside it."""
        figures.mkdir(parents=True, exist_ok=True)
        for n in range(int(code)):
            Image.new("RGB", (40, 30)).save(figures / f"{n}.png")
        if int(code):
            (figures / "0.txt").write_text("Pressure drop", encoding="utf-8")
        return EvalResult(output="drawn" if int(code) else "", error="no" if code == "0" else None)

    julia = FakeJulia(eval_handler=draw)
    julia.take_figures = lambda: sorted(figures.glob("*.png"))
    session = Session.create(julia=julia, state_root=tmp_path / "state")
    run = make_run_julia_tool(session)

    async def call(code: str):
        request = {"type": "tool_call", "name": "run_julia", "id": "c1", "args": {"code": code}}
        return (await run.ainvoke(request)).content

    text, *pictures = await call("2")
    shown = [event.payload for event in session.trace.events_of(ARTIFACT)]
    assert [p["caption"] for p in shown] == ["Pressure drop", "Figure"]
    assert all(p["kind"] == "step" and p["tool_call_id"] == "c1" for p in shown)
    assert all((session.output_dir / p["path"]).is_file() for p in shown)
    lines = [saved_note(session, p["path"], "figure") for p in shown]
    assert text["text"] == "\n".join(["drawn", *lines])
    assert [p["type"] for p in pictures] == ["image"] * 2
    # Handed over once, the titles with them.
    assert list(figures.iterdir()) == []

    text, *pictures = await call("6")
    assert len(pictures) == 4 and "[you are given the first 4 to look at]" in text["text"]
    # A call that draws nothing, and fails, is the text it always was.
    assert await call("0") == "ERROR: no"


def test_a_package_added_in_an_old_version_is_pointed_out() -> None:
    from makker.agent.tools import _held_back_hint

    added = (
        "   Resolving package versions...\n"
        "    Updating `/work/.makker/julia-env/Project.toml`\n"
        "⌃ [0a1b2c3d] + Tides v3.3.0\n"
        "    Updating `/work/.makker/julia-env/Manifest.toml`\n"
        "⌅ [4e5f6a7b] + Harmonics v0.7.10\n"
        "  [8c9d0e1f] + Tables v1.12.0\n"
        "⌃ [0a1b2c3d] + Tides v3.3.0\n"
    )
    hint = _held_back_hint(added)
    # The package that was asked for, not the ones it brought along.
    assert "Pkg added Tides v3.3.0, which is not the newest version" in hint
    assert "Harmonics" not in hint

    assert _held_back_hint(added.replace("⌃ [0a1b2c3d]", "  [0a1b2c3d]")) == ""
    # One the environment already had in an old version is not news.
    assert _held_back_hint(added.replace("+ Tides", "↑ Tides")) == ""


async def test_run_julia_says_why_julia_could_not_be_set_up(tmp_path: Path) -> None:
    def prepare(_workspace: Path) -> tuple[Path, str | None]:
        raise EnvSetupError("the registry could not be reached")

    async def start(project: Path) -> FakeJulia:
        raise AssertionError("started Julia without an environment")

    session = Session.create(
        julia=JuliaRepl(tmp_path, start=start, prepare=prepare),
        state_root=tmp_path / "state",
    )
    reply = await _call(make_run_julia_tool(session), code="1 + 1")
    assert reply.startswith("ERROR: Julia could not be set up for this project")
    assert "the registry could not be reached" in reply


def test_the_prompt_tells_a_session_without_a_simulator_about_its_julia() -> None:
    both = assemble_session_prompt([], workspace=Path("/work"), python=True, julia=True)
    assert "`run_julia`" in both and "`run_python`" in both
    assert "the project's own, with a base of common packages" in both
    assert "`plot_julia`" in both
    assert "pass data between them in files" in both  # two REPLs, two states
    # A few of the base packages by name; the session lists them all.
    assert "CairoMakie" in both and "DataFrames" in both and "`Pkg.status()`" in both

    alone = assemble_session_prompt([], workspace=Path("/work"), julia=True, surface="web")
    assert "`run_julia`" in alone and "run_python" not in alone
    assert "side panel" in alone and "between them in files" not in alone


async def test_a_session_without_a_simulator_has_julia_and_starts_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import makker.kernel as kernel_mod
    from makker.agent import builder as builder_mod
    from makker.plugins import base as plugins_mod

    def untouched(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a session that ran no Julia started or prepared it")

    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setattr(kernel_mod, "JuliaKernel", untouched)
    monkeypatch.setattr(prepared, "project_env", untouched)
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [])
    monkeypatch.setattr(builder_mod, "build_agent", lambda session, **kw: (object(), None))

    host = await SessionHost.start(
        workspace=workspace, state_root=tmp_path, surface="tui", julia=True
    )
    try:
        session = host.session
        assert isinstance(session.julia, JuliaRepl) and session.julia.kernel is None
        assert session.python is not None
        assert host.warmup_task is None
        # What a package's build installs "for the user" stays with the project.
        user_base = session.python._env["PYTHONUSERBASE"]
        assert Path(user_base) == workspace / ".makker" / "python-user"
    finally:
        await host.aclose()
    assert list(workspace.iterdir()) == []  # no environment for a Julia nobody ran


def test_the_agent_of_such_a_session_has_the_julia_tools(tmp_path: Path) -> None:
    from makker.agent.builder import build_agent
    from makker.lab.fakes import make_scripted_model, scripted_final

    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    session.python = object()
    agent, backend = build_agent(session, model=make_scripted_model([scripted_final("done")]))
    names = set(agent.nodes["tools"].bound.tools_by_name)

    assert {"run_julia", "reset_julia", "plot_julia", "run_python"} <= names
    # With a Julia REPL, the shell sends `julia` there.
    assert "run_julia" in backend.default.execute("julia --version").output


def test_setup_prepares_the_base_and_check_only_looks(
    julia: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli.main import main

    home = ["--state-home", str(tmp_path / "data")]
    assert main(["setup", "--check", *home]) == 1
    assert "not prepared" in capsys.readouterr().out and julia["resolved"] == []

    assert main(["setup", *home]) == 0
    out = capsys.readouterr().out
    assert "Julia 1.12.3" in out and "are prepared" in out and len(julia["resolved"]) == 1
    assert prepared.env_dir().is_relative_to(tmp_path / "data")

    assert main(["setup", "--check", *home]) == 0
    assert "Next:" not in capsys.readouterr().out
    assert main(["setup", *home]) == 0  # nothing to do, and says what is next
    assert "Next:" in capsys.readouterr().out
    assert len(julia["resolved"]) == 1
    assert main(["setup", "--force", *home]) == 0
    assert len(julia["resolved"]) == 2


def test_setup_fetches_julia_for_a_machine_without_one(
    julia: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from makker.interfaces.cli.main import main
    from makker.julia import fetch

    home = ["--state-home", str(tmp_path / "data")]
    there = julia["check"]
    there.cache_clear = lambda: None
    fetched: list[str] = []

    def fetch_julia(report) -> None:
        report("  100% of 224 MB")
        fetched.append("julia")
        monkeypatch.setattr("makker.julia.requirements.check_julia", there)

    def none() -> JuliaCheck:
        return JuliaCheck(found=False, error="`julia` is not on PATH")

    monkeypatch.setattr("makker.julia.requirements.check_julia", none)
    monkeypatch.setattr(fetch, "fetch_julia", fetch_julia)

    # Looking changes nothing, and says what the setup would do.
    assert main(["setup", "--check", *home]) == 1
    said = capsys.readouterr().out
    assert f"`makker setup` fetches Julia {fetch.JULIA_VERSION}" in said and fetched == []

    assert main(["setup", *home]) == 0
    out = capsys.readouterr().out
    assert "There is no `julia` on PATH. Fetching Julia" in out and fetched == ["julia"]
    assert "  100% of 224 MB\nJulia 1.12.3 (/bin/julia)" in out
    assert "Julia 1.12.3" in out and "are prepared" in out


def test_setup_says_what_to_do_where_julia_cannot_be_fetched(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli.main import main
    from makker.julia import fetch

    monkeypatch.setattr(
        "makker.julia.requirements.check_julia",
        lambda: JuliaCheck(found=True, path="/bin/julia", version=(1, 6, 7), version_str="1.6.7"),
    )
    monkeypatch.setattr(fetch, "build", lambda: None)
    assert main(["setup"]) == 1
    captured = capsys.readouterr()
    assert "The `julia` on PATH is 1.6.7, older than the 1.10 Makker needs" in captured.out
    assert "no official Julia build for this system" in captured.err
    assert "https://julialang.org/install" in captured.err


def test_doctor_says_whether_the_base_is_prepared(
    julia: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli import doctor

    monkeypatch.setattr(doctor, "_check_model_and_key", lambda report, model: None)
    monkeypatch.setattr(doctor, "check_julia", julia["check"])
    monkeypatch.setattr("makker.julia.requirements.julia_on_machine", lambda: True)

    doctor.run(doctor.build_parser().parse_args([]))
    said = capsys.readouterr().out
    assert "1.12.3 (/bin/julia, on PATH); not prepared on this machine: the base packages" in said
    prepared.prepare_base(quiet=True)
    doctor.run(doctor.build_parser().parse_args([]))
    assert "1.12.3 (/bin/julia, on PATH), its packages prepared" in capsys.readouterr().out


def test_a_simulator_is_prepared_with_the_base_and_its_warm_package_at_one_place(
    pkg: dict[str, Any],
) -> None:
    plugin = _jutuldarcy()
    assert not prepared.ready(plugin)
    env = prepared.prepare(plugin, quiet=True)

    project = tomllib.loads((env / "Project.toml").read_text(encoding="utf-8"))
    assert {*prepared.base_packages(), "JutulDarcy", "MakkerJutulDarcy"} <= set(project["deps"])
    assert project["compat"]["JutulDarcy"]
    # Neither package Makker ships is copied in: each is named where the machine holds it.
    held = prepared.held(plugin)["MakkerJutulDarcy"]
    assert project["sources"] == {
        "Makker": {"path": prepared.held_dir().as_posix()},
        "MakkerJutulDarcy": {"path": held.as_posix()},
    }
    assert (held / "Project.toml").is_file() and not (env / "MakkerJutulDarcy").exists()
    # Pkg adds the registered packages to the base's, so its versions stay where they fit.
    (where, cmds, quiet), *_ = pkg["ran"]
    add = next(cmd for cmd in cmds if "Pkg.add" in cmd)
    assert where == env and quiet and '"JutulDarcy"' in add and "Makker" not in add
    assert prepared.ready(plugin) and prepared.ready()

    ran = len(pkg["ran"])
    prepared.prepare(plugin, quiet=True)
    assert len(pkg["ran"]) == ran  # prepared already


@pytest.mark.parametrize("quiet", [True, False])
def test_a_simulator_the_base_does_not_resolve_with_is_prepared_alone(
    pkg: dict[str, Any], quiet: bool
) -> None:
    pkg["clash"] = {"JutulDarcy", "Unitful"}
    # Also where Julia's output is shown, as `makker setup` does.
    env = prepared.prepare(_jutuldarcy(), quiet=quiet)
    # The simulator's own list, which has the figure packages and not every base one.
    assert "JutulDarcy" in _deps(env) and "CairoMakie" in _deps(env)
    assert "Unitful" in prepared.base_left_out(env) and "CSV" not in prepared.base_left_out(env)


def test_a_source_named_as_no_package_is_given_no_folder(tmp_path: Path) -> None:
    """The names under a plugin's ``[sources]`` become folders in the state
    home, each removed before it is copied anew: only a package's name is one."""
    import os

    from makker.plugins.base import JuliaPackages, Plugin

    env = tmp_path / "julia_env"
    (env / "Warm").mkdir(parents=True)
    (env / "Warm" / "Project.toml").write_text('name = "Warm"\n', encoding="utf-8")
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "file").write_text("mine", encoding="utf-8")
    elsewhere = Path(os.path.relpath(kept, prepared.held_dir().parent)).as_posix()
    (env / "Project.toml").write_text(
        '[deps]\nWarm = "0000"\n\n[sources]\nWarm = {path = "Warm"}\n'
        f'"{elsewhere}" = {{path = "Warm"}}\n',
        encoding="utf-8",
    )
    plugin = Plugin(name="tides", title="Tides", julia=JuliaPackages(env=env, package="Warm"))

    assert list(prepared._hold(plugin)) == ["Makker", "Warm"]
    assert (prepared.held(plugin)["Warm"] / "Project.toml").is_file()
    assert (kept / "file").read_text(encoding="utf-8") == "mine"


def test_two_plugins_shipping_a_package_of_one_name_keep_their_own(tmp_path: Path) -> None:
    """Held machine-wide by name alone, one plugin's copy replaced the other's, and
    an environment that read as prepared loaded the other plugin's code."""
    from makker.plugins.base import JuliaPackages, Plugin

    def shipping(folder: str, code: str) -> Plugin:
        env = tmp_path / folder / "julia_env"
        (env / "Warm" / "src").mkdir(parents=True)
        (env / "Warm" / "Project.toml").write_text('name = "Warm"\n', encoding="utf-8")
        (env / "Warm" / "src" / "Warm.jl").write_text(code, encoding="utf-8")
        (env / "Project.toml").write_text(
            '[deps]\nWarm = "0000"\n\n[sources]\nWarm = {path = "Warm"}\n', encoding="utf-8"
        )
        return Plugin(name=folder, title=folder, julia=JuliaPackages(env=env, package="Warm"))

    mine, theirs = shipping("mine", "module Warm end # mine"), shipping("theirs", "module Warm end")
    first, second = prepared._hold(mine)["Warm"], prepared._hold(theirs)["Warm"]
    assert first != second
    assert "# mine" in (first / "src" / "Warm.jl").read_text(encoding="utf-8")
    assert not prepared._stale(mine) and not prepared._stale(theirs)


def test_a_step_that_fails_is_not_read_as_packages_that_do_not_fit(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    from makker.plugins import environments

    plugin, other = _jutuldarcy(), environments.get("fimbul")
    prepared.prepare_base(quiet=True)
    # A download that times out says nothing about the versions.
    pkg["fails"] = ["ERROR: could not download the registry (timed out)"]
    with pytest.raises(EnvSetupError, match="timed out"):
        prepared.prepare(plugin)
    assert not prepared.ready(plugin)
    # The next one gets through, with the base's packages beside the simulator's.
    env = prepared.prepare(plugin, quiet=True)
    assert prepared.ready(plugin) and prepared.base_left_out(env) == []

    # Nor is a plugin set apart for it in a project. Julia starts on the rest,
    # told what went wrong, and the next start brings the plugin in.
    prepared.prepare(other, quiet=True)
    workspace = tmp_path / "project"
    workspace.mkdir()
    pkg["fails"] = ["ERROR: could not download Fimbul (timed out)"]
    made = prepared.project_env(workspace, [plugin, other])
    assert "JutulDarcy" in _deps(made.path) and "Fimbul" not in _deps(made.path)
    assert "Fimbul's Julia packages could not be added" in (made.note or "")
    assert "timed out" in (made.note or "")
    assert made.apart == {} and prepared.apart(workspace) == {}
    beside = [p.name for p in (workspace / ".makker").iterdir() if p.is_dir()]
    assert beside == ["julia-env"]
    assert not prepared.current(workspace, [plugin, other])
    made = prepared.project_env(workspace, [plugin, other])
    assert made.apart == {} and "Fimbul" in _deps(made.path)
    assert "could not be added" not in (made.note or "")


def test_a_simulator_added_to_a_project_makes_its_copy_follow_the_simulators(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    plugin = _jutuldarcy()
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = prepared.project_env(workspace).path

    staged = prepared.stage(workspace, plugin)
    # Made beside the project's environment, which is as it was until it is adopted.
    assert staged is not None and staged.parent == env.parent and "JutulDarcy" not in _deps(env)
    prepared.adopt(staged)
    for name in ("Project.toml", "Manifest.toml"):
        assert (env / name).read_text() == (prepared.env_dir("jutuldarcy") / name).read_text()
    assert not staged.exists() and prepared.stage(workspace, plugin) is None
    assert prepared.is_copy(env) and not any(path.is_dir() for path in env.iterdir())

    # It follows the simulator's environment from now on, as it followed the base.
    pkg["versions"]["JutulDarcy"] = "2.0.0"
    prepared.prepare(plugin, force=True, quiet=True)
    assert prepared.project_env(workspace) == prepared.Made(env)
    assert 'version = "2.0.0"' in (env / "Manifest.toml").read_text()


def test_what_another_session_added_while_a_simulator_was_staged_is_not_overwritten(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    plugin = _jutuldarcy()
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = prepared.project_env(workspace).path
    files = sorted(path.name for path in env.iterdir())

    staged = prepared.stage(workspace, plugin)
    assert staged is not None
    # Another session's Julia adds a package while this one compiles.
    own = env / "Project.toml"
    own.write_text(own.read_text().replace("[deps]\n", '[deps]\nTides = "0000"\n', 1))
    with pytest.raises(EnvSetupError, match="was changed while"):
        prepared.adopt(staged)
    assert "Tides" in _deps(env) and "JutulDarcy" not in _deps(env)
    assert not staged.exists()

    # Staged again, from the list as it is now, it has both.
    prepared.adopt(prepared.stage(workspace, plugin))
    assert {"Tides", "JutulDarcy"} <= set(_deps(env))
    assert sorted(path.name for path in env.iterdir()) == files


def test_a_project_with_two_simulators_has_nothing_left_to_compile_once_it_is_made(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    from makker.plugins import environments

    plugins = [_jutuldarcy(), environments.get("fimbul")]
    workspace = tmp_path / "project"
    workspace.mkdir()
    assert prepared.due(workspace, plugins)
    env = prepared.project_env(workspace, plugins).path
    assert {"JutulDarcy", "Fimbul"} <= set(_deps(env))
    # The second one's packages were added to the project's copy: the machine
    # prepared no environment for it, and the project waits for none.
    assert prepared.ready(plugins[0]) and not prepared.ready(plugins[1])
    assert not prepared.due(workspace, plugins) and prepared.current(workspace, plugins)
    ran = len(pkg["ran"])
    assert prepared.project_env(workspace, plugins) == prepared.Made(env)
    assert len(pkg["ran"]) == ran

    # One it does not have yet is still waited for.
    mocca = environments.get("mocca")
    assert prepared.due(workspace, [*plugins, mocca])
    assert not prepared.current(workspace, [*plugins, mocca])


async def test_only_the_plugins_a_project_waits_for_are_said_to_be_unprepared(
    pkg: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import threading

    from makker.interfaces.cli import doctor
    from makker.paths import set_workspace_root
    from makker.plugins import environments

    workspace = tmp_path / "ws"
    workspace.mkdir()
    prepared.project_env(workspace, [_jutuldarcy(), environments.get("fimbul")])
    set_workspace_root(workspace)
    monkeypatch.setattr(doctor, "_check_model_and_key", lambda report, model: None)
    monkeypatch.setattr(doctor, "check_julia", pkg["check"])
    monkeypatch.setattr("makker.julia.requirements.julia_on_machine", lambda: True)

    def julia_line() -> str:
        doctor.run(doctor.build_parser().parse_args([]))
        return next(line for line in capsys.readouterr().out.splitlines() if " Julia: " in line)

    # Fimbul's packages are in the project's environment: nothing is prepared for it.
    write_config(workspace, plugins=("jutuldarcy", "fimbul"))
    assert julia_line().endswith("its packages prepared")
    listed = ("jutuldarcy", "fimbul", "mocca")
    write_config(workspace, plugins=listed)
    assert julia_line().endswith("not prepared on this machine: Mocca")

    # A call that comes while they are compiled is told the same.
    proceed, prepare = threading.Event(), prepared.project_env
    monkeypatch.setattr(prepared, "project_env", lambda *args: proceed.wait(10) and prepare(*args))
    host = await _general_session(monkeypatch, tmp_path, FakeJulia())
    try:
        waits = host.session.julia.waits_for()
        assert waits.startswith("The Julia packages of Mocca are being compiled")
    finally:
        proceed.set()
        await host.aclose()


def test_what_is_prepared_is_used_while_something_else_is_being_prepared(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    import threading

    from makker.file_lock import file_lock

    plugin = _jutuldarcy()
    prepared.prepare(plugin, quiet=True)
    done: list[Path] = []

    def start_sessions() -> None:
        for name in ("general", "simulator", "added"):
            (tmp_path / name).mkdir()
        done.append(prepared.project_env(tmp_path / "general").path)
        done.append(prepared.project_env(tmp_path / "simulator", [plugin]).path)
        prepared.project_env(tmp_path / "added")
        done.append(prepared.stage(tmp_path / "added", plugin))

    # Another simulator's build holds the machine's lock for minutes.
    with file_lock(prepared.machine_dir() / "prepare.lock"):
        thread = threading.Thread(target=start_sessions, daemon=True)
        thread.start()
        thread.join(timeout=20)
        assert not thread.is_alive() and len(done) == 3


def test_a_session_says_what_it_waits_for_while_the_packages_are_prepared(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    """The app prepares them behind its first window, where there is no other session."""
    import threading
    import time

    from makker.file_lock import file_lock
    from makker.progress import Progress

    repl = Progress()

    def first_call() -> None:
        with repl.follow():
            prepared.prepare_base(quiet=True)

    prepared.machine_dir().mkdir(parents=True, exist_ok=True)
    with file_lock(prepared.machine_dir() / "prepare.lock"):
        waits = threading.Thread(target=first_call)
        waits.start()
        end = time.monotonic() + 5
        while (setup := repl.setup) is None and time.monotonic() < end:
            time.sleep(0.01)
        assert setup is not None and setup.step == "Preparing Julia packages"
    waits.join(20)
    assert not waits.is_alive()


def _with_tides(workspace: Path) -> Path:
    """A project whose environment lists a package of its own."""
    workspace.mkdir()
    env = prepared.project_env(workspace).path
    own = env / "Project.toml"
    own.write_text(own.read_text().replace("[deps]\n", '[deps]\nTides = "0000"\n'), "utf-8")
    return env


def test_a_project_with_its_own_list_keeps_it_when_a_simulator_is_added(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    plugin = _jutuldarcy()
    workspace = tmp_path / "project"
    env = _with_tides(workspace)

    assert prepared.project_env(workspace, [plugin]) == prepared.Made(env)
    assert {"Tides", "JutulDarcy", "MakkerJutulDarcy"} <= set(_deps(env))
    # Its own list needs no prepared environment: only the warm package, at its place.
    assert not prepared.env_dir("jutuldarcy").exists()
    assert (prepared.held(plugin)["MakkerJutulDarcy"] / "Project.toml").is_file()


def test_a_plugin_that_does_not_fit_gets_an_environment_of_its_own(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    plugin = _jutuldarcy()
    workspace = tmp_path / "project"
    env = _with_tides(workspace)
    before = (env / "Project.toml").read_text()

    pkg["clash"] = {"JutulDarcy", "Tides"}
    with pytest.raises(EnvSetupError, match="Unsatisfiable"):
        prepared.stage(workspace, plugin)
    # Nothing of the project's changed, and nothing is left beside it.
    beside = [p.name for p in env.parent.iterdir() if p.name.startswith(env.name)]
    assert (env / "Project.toml").read_text() == before and beside == [env.name]
    why = "Tides and the rest of this project need different versions of JutulDarcy"
    assert prepared.bring(workspace, [plugin]) == ({"jutuldarcy": why}, {})

    made = prepared.project_env(workspace, [plugin])
    own = workspace / ".makker" / "julia-envs" / "jutuldarcy"
    assert made.apart == {"jutuldarcy": own}
    assert f"JutulDarcy does not fit in it ({why}), so it has a Julia environment" in made.note
    # A copy of what the machine prepared for it; the project's own is as it was.
    assert (own / "Manifest.toml").read_text() == (
        prepared.env_dir("jutuldarcy") / "Manifest.toml"
    ).read_text()
    assert (env / "Project.toml").read_text() == before
    assert prepared.apart(workspace) == {"jutuldarcy": own}

    # From then on it is there, and nothing is tried again.
    ran = len(pkg["ran"])
    assert not prepared.due(workspace, [plugin]) and prepared.current(workspace, [plugin])
    assert prepared.project_env(workspace, [plugin]) == prepared.Made(
        env, apart={"jutuldarcy": own}
    )
    assert len(pkg["ran"]) == ran

    # It follows what the machine prepares for it, as the project's own does.
    pkg["versions"]["JutulDarcy"] = "2.0.0"
    prepared.prepare(plugin, force=True, quiet=True)
    assert not prepared.current(workspace, [plugin])
    prepared.project_env(workspace, [plugin])
    assert 'version = "2.0.0"' in (own / "Manifest.toml").read_text()


def test_a_checkout_the_config_names_is_developed_and_kept_through_a_renewal(
    pkg: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.julia import env_setup
    from makker.workspace import agree_to_checkout

    plugin = _jutuldarcy()
    workspace = tmp_path / "project"
    workspace.mkdir()
    checkout = tmp_path / "JutulDarcy.jl"
    settings = {"jutuldarcy": {"source_path": str(checkout)}}
    write_config(workspace, plugins=("jutuldarcy",), plugin=settings)
    developed: list[Path] = []

    def develop(project: Path, package: str, source: Path) -> None:
        developed.append(source)
        entry = f'[[deps.{package}]]\npath = "{source.as_posix()}"\n'
        (project / "Manifest.toml").write_text(entry, encoding="utf-8")

    monkeypatch.setattr(env_setup, "develop_checkout", develop)
    monkeypatch.setattr(env_setup, "precompile_env", lambda project, **kw: None)

    # Compiling it runs its code, and a config can come with a cloned project.
    prepared.project_env(workspace, [plugin])
    assert developed == []
    agree_to_checkout(workspace, "jutuldarcy")
    assert not prepared.current(workspace, [plugin])
    prepared.project_env(workspace, [plugin])
    assert developed == [checkout] and prepared.current(workspace, [plugin])
    prepared.project_env(workspace, [plugin])
    assert developed == [checkout]  # once

    # Copied again for a renewed Makker, it is developed again with its own bounds.
    pkg["versions"]["Jutul"] = "2.0.0"
    prepared.prepare(plugin, force=True, quiet=True)
    prepared.project_env(workspace, [plugin])
    assert developed == [checkout, checkout] and prepared.current(workspace, [plugin])


def test_a_running_julia_goes_on_only_where_nothing_it_loaded_changes_version(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    prepared.project_env(workspace)
    pkg["versions"]["CSV"] = "0.10.17"
    staged = prepared.stage(workspace, _jutuldarcy())
    assert staged is not None
    csv = _deps(staged)["CSV"]

    assert prepared.moved(staged, {}) == []
    assert prepared.moved(staged, {csv: "0.10.17", "0000": "3.0.0"}) == []
    assert prepared.moved(staged, {csv: "1.3.0"}) == ["CSV"]


def test_a_simulators_session_starts_on_an_environment_a_general_one_made(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = prepared.project_env(workspace).path

    assert "left out" not in (prepared.project_env(workspace, [_jutuldarcy()]).note or "")
    assert "JutulDarcy" in _deps(env)
    # It stays a copy: the packages Makker ships are not put into its folder.
    assert prepared.is_copy(env) and not any(path.is_dir() for path in env.iterdir())
    # Nor are they gone through again at the launch: the machine compiled them.
    assert all(project != env for project, *_ in pkg["ran"])
    # An upgrade finds nothing to do in it, until the machine's is renewed.
    assert prepared.current(workspace, [_jutuldarcy()])
    pkg["versions"]["JutulDarcy"] = "2.0.0"
    prepared.prepare(_jutuldarcy(), force=True, quiet=True)
    assert not prepared.current(workspace, [_jutuldarcy()])


def test_a_new_project_of_a_simulator_gets_a_copy_of_what_the_machine_prepared(
    pkg: dict[str, Any], tmp_path: Path
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    plugin = _jutuldarcy()
    # Compiled first on a machine that has not prepared the simulator: minutes.
    assert prepared.due(first, [plugin])

    env, note, _ = prepared.project_env(first, [plugin])
    assert "left out" not in (note or "") and "JutulDarcy" in _deps(env)
    assert prepared.is_copy(env) and prepared.followed(env) == "jutuldarcy"
    assert not prepared.due(first, [plugin])

    # The next project finds it prepared, and nothing is resolved or compiled for it.
    ran = len(pkg["ran"])
    assert not prepared.due(second, [plugin])
    other = prepared.project_env(second, [plugin]).path
    assert "JutulDarcy" in _deps(other) and len(pkg["ran"]) == ran

    # A renewed Makker compiles the simulator's packages again, for both.
    pkg["versions"]["JutulDarcy"] = "2.0.0"
    prepared.prepare(plugin, force=True, quiet=True)
    assert not prepared.due(first, [plugin])  # prepared: a copy takes seconds
    (prepared.env_dir("jutuldarcy") / prepared.STAMP).write_text("another build\n")
    assert prepared.due(first, [plugin])


async def test_a_simulators_project_opens_while_its_packages_are_compiled(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    import makker.kernel as kernel_mod
    from makker import sysimage
    from makker.agent import builder as builder_mod
    from makker.julia import warmup
    from makker.kernel.result import OutputChunk
    from makker.plugins import base as plugins_mod

    workspace = tmp_path / "ws"
    workspace.mkdir()
    kernel = FakeJulia(answers={"1 + 1": "2"})
    built: list[Any] = []
    pkg["check"].cache_clear = lambda: None  # asked afresh at each session's start
    monkeypatch.setattr(kernel_mod, "JuliaKernel", lambda config: kernel)
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [])
    monkeypatch.setattr(
        builder_mod, "build_agent", lambda session, **kw: (built.append(kw) or object(), None)
    )
    monkeypatch.setattr(builder_mod, "resolve_package_sources", lambda project: ["sources"])
    monkeypatch.setattr(warmup, "start_warmup", lambda *a, **kw: None)
    compiled, proceed = threading.Event(), threading.Event()
    prepare = prepared.project_env

    def slow(*args: Any, **kwargs: Any) -> Any:
        compiled.set()
        assert proceed.wait(10)
        return prepare(*args, **kwargs)

    monkeypatch.setattr(prepared, "project_env", slow)

    def image(ws: Path, project: Path, *, enabled: bool) -> sysimage.Decision:
        # One that fits the folder as it is, and not what the build makes of it.
        if not project.exists():
            return sysimage.Decision(status=sysimage.OFF)
        return sysimage.Decision(status=sysimage.DIVERGENT, reason="JutulDarcy moved")

    monkeypatch.setattr(sysimage, "decide", image)

    write_config(workspace, plugins=("jutuldarcy",))
    start = partial(
        SessionHost.start,
        workspace=workspace,
        state_root=tmp_path / "sessions",
        surface="web",
        mcp=False,
        julia=True,
        virtual_display=False,
    )
    host = await start()
    try:
        # Open, with the build under way behind it and shown as Julia warming up.
        assert await asyncio.to_thread(compiled.wait, 10)
        assert host.agent is not None and not host.warmup_task.done()
        assert "being compiled" in host.session.julia.waits_for()
        # The plugin is a layer of the agent like any other, and names the session.
        assert "jutuldarcy" in [p.name for p in built[-1]["plugins"]]
        assert host.session.display_name == "JutulDarcy"
        assert not workspace_julia_env(workspace).exists()
        assert not built[-1].get("package_sources")
        # A call that arrives now is told what it waits for, and runs after.
        said: list[OutputChunk] = []
        call = asyncio.ensure_future(host.session.julia.eval("1 + 1", said.append))
        await asyncio.sleep(0)
        assert "JutulDarcy are being compiled" in said[0].text
        proceed.set()
        assert (await call).output == "2"
        assert host.session.julia.waits_for() is None
        assert prepared.followed(workspace_julia_env(workspace)) == "jutuldarcy"
        # It is told why it waited, and that Julia started without the image.
        note = host.session.julia.env_note
        assert "compiled for this machine" in note
        assert "The system image is not used: JutulDarcy moved" in note
        # The agent is built again with what the environment says of its packages.
        assert built[-1]["package_sources"] == ["sources"]
    finally:
        proceed.set()
        await host.aclose()

    # The next session finds the packages compiled: Julia starts behind it at
    # once, with nothing to wait for.
    monkeypatch.setattr(sysimage, "decide", lambda *a, **kw: sysimage.Decision(sysimage.OFF))
    built.clear()
    again = await start()
    try:
        assert again.session.julia.waits_for() is None
        await asyncio.wait([again.warmup_task])
        assert again.session.julia.kernel is not None
        assert built[-1]["package_sources"] == ["sources"]
    finally:
        await again.aclose()


async def _general_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kernel: FakeJulia,
    *,
    virtual_display: bool = False,
    configs: list[Any] | None = None,
) -> SessionHost:
    """A session without a simulator on ``kernel``; what each start of Julia is
    given goes to ``configs``."""
    import makker.kernel as kernel_mod
    from makker.agent import builder as builder_mod
    from makker.plugins import base as plugins_mod

    def start(config: Any) -> FakeJulia:
        if configs is not None:
            configs.append(config)
        return kernel

    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    monkeypatch.setattr(kernel_mod, "JuliaKernel", start)
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [])
    monkeypatch.setattr(builder_mod, "build_agent", lambda session, **kw: (object(), None))
    return await SessionHost.start(
        workspace=workspace,
        state_root=tmp_path / "sessions",
        surface="cli",
        mcp=False,
        julia=True,
        virtual_display=virtual_display,
    )


async def test_a_subagents_julia_is_one_of_its_own(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent import subagent_repls
    from makker.julia.warmup import NO_WINDOWS

    configs: list[Any] = []
    kernel = FakeJulia()
    host = await _general_session(monkeypatch, tmp_path, kernel, configs=configs)
    session = host.session
    try:
        agents = session.julia
        await agents.eval("1 + 1")
        assert NO_WINDOWS not in kernel.calls
        with monkeypatch.context() as patch:
            patch.setattr(subagent_repls, "current_task", lambda: "t1")
            own = session.julia
            assert own is session.julia and own is not agents
            await own.eval("2 + 2")
        assert session.julia is agents
        # The same environment and folder, less of the machine, and its own places
        # for what it leaves. No figure of its opens a window.
        first, its = configs
        assert (its.julia_project, its.cwd) == (first.julia_project, first.cwd)
        assert int(its.threads) == min(int(first.threads), 4)
        assert its.stderr_file != first.stderr_file
        assert its.env["MAKKER_FIGURES"] != first.env["MAKKER_FIGURES"]
        assert int(its.env["MAKKER_HYPRE_THREADS"]) <= int(its.threads)
        assert kernel.calls[-2:] == [NO_WINDOWS, "2 + 2"]
        # And again when it is started again.
        await own.kernel.restart()
        await asyncio.gather(*kernel.setups)
        assert kernel.calls.count(NO_WINDOWS) == 2
    finally:
        await host.aclose()
    assert own.kernel is None


async def test_a_session_records_where_its_julia_started_again_and_tells_the_page(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import makker.kernel as kernel_mod
    from makker.agent import subagent_repls
    from makker.interfaces.server.stream import _stream_of
    from makker.trace import schema

    host = await _general_session(monkeypatch, tmp_path, FakeJulia())
    sent: list[dict[str, Any]] = []
    setups: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> bool:
        (setups if message["type"] == "repl_setup" else sent).append(message)
        return True

    stream = _stream_of(host)
    stream._send = send
    session = host.session
    julia, trace = session.julia, session.trace
    try:
        await julia.eval("x = 1")
        assert trace.events_of(schema.REPL_RESTART) == []  # its first start is none
        # With no turn under way: the user's restart, and one that Makker makes.
        await host.restart_repl("julia")
        await julia.restart("a plugin was added to its environment")
        await asyncio.sleep(0.01)
        restarts = trace.events_of(schema.REPL_RESTART)
        assert [event.payload for event in restarts] == [{"name": "Julia"}] * 2
        assert sent == [{"type": "repl_start", "name": "Julia"}] * 2
        # A page that is loaded again finds them in the record.
        replayed = [m for m in stream._snapshot()["messages"] if m["type"] == "repl_start"]
        assert [m["name"] for m in replayed] == ["Julia", "Julia"]

        # A subagent's own Julia that starts again is its, not the agent's.
        with monkeypatch.context() as patch:
            patch.setattr(subagent_repls, "current_task", lambda: "t1")
            own = session.julia
        monkeypatch.setattr(kernel_mod, "JuliaKernel", lambda config: FakeJulia())
        await own.eval("x = 1")
        await own.restart("the subagent asked")
        await asyncio.sleep(0.01)
        assert len(trace.events_of(schema.REPL_RESTART)) == 2
        its = {"type": "repl_start", "name": "Julia"}
        assert sent[2:] == [{"type": "subagent", "task": "t1", "message": its}]
        (again,) = [m for m in stream._snapshot()["messages"] if m["type"] == "subagent"]
        assert again["task"] == "t1" and again["message"]["type"] == "repl_start"

        # How each got ready is told and recorded too, with whose it is.
        ended = [setup for setup in setups if setup["status"] == "done"]
        assert {setup["task"] for setup in ended} == {None, "t1"}
        recorded = stream._snapshot()["setups"]
        assert recorded[0]["name"] == "Julia"
        assert recorded[0]["log"].startswith("Starting Julia\nLoading Julia packages\n")
        assert [(s["at"], s["task"]) for s in recorded] == [(s["at"], s["task"]) for s in ended]
    finally:
        await host.aclose()


async def test_a_julia_that_starts_again_keeps_the_sessions_virtual_display(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from contextlib import contextmanager

    from makker import display

    started: list[str] = []
    stopped: list[str] = []

    @contextmanager
    def xvfb(**_kwargs: Any):
        started.append(f":{7 + len(started)}")
        try:
            yield {"DISPLAY": started[-1]}
        finally:
            stopped.append(started[-1])

    # A machine without a display, as a server reached over SSH is.
    monkeypatch.setattr(display, "should_wrap_xvfb", lambda: True)
    monkeypatch.setattr(display, "managed_display", xvfb)
    monkeypatch.delenv("JULIA_MAX_NUM_PRECOMPILE_FILES", raising=False)
    configs: list[Any] = []
    host = await _general_session(
        monkeypatch, tmp_path, FakeJulia(), virtual_display=True, configs=configs
    )
    try:
        await host.session.julia.eval("1 + 1")
        await host.session.julia.use(None)  # as `reset_julia(environment=...)` does
        await host.session.julia.use(None)
        # One display for the session, which every start of its Julia is given.
        assert started == [":7"] and stopped == []
        assert [config.env["DISPLAY"] for config in configs] == [":7", ":7", ":7"]
        # And room for the caches of the project's environments, every start.
        assert {config.env["JULIA_MAX_NUM_PRECOMPILE_FILES"] for config in configs} == {"30"}
    finally:
        await host.aclose()
    assert stopped == [":7"]


async def test_a_simulator_added_before_the_first_julia_call_is_in_its_environment(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent.plugin_tools import make_plugin_tools

    kernel = FakeJulia()
    host = await _general_session(monkeypatch, tmp_path, kernel)
    try:
        add, _ = make_plugin_tools(host.session)
        reply = await _call(add, name="jutuldarcy")
        env = workspace_julia_env(tmp_path / "ws")
        # Nothing runs yet, so nothing was asked of Julia and nothing started again.
        assert "JutulDarcy" in _deps(env) and kernel.calls == []
        assert "Load it with `using JutulDarcy` in `run_julia`" in reply
        assert "started again" not in reply and "Its guides" in reply and "SKILL.md" in reply
        assert host.plugin_entries == ("jutuldarcy",)

        await host.apply_plugins()  # as the end of the turn does
        assert "jutuldarcy" in [p.name for p in host.session_plugins]
        assert host.session.display_name == "JutulDarcy"
        # The first call starts Julia with what the simulator compiled ahead.
        await host.session.julia.eval("1 + 1")
        assert kernel.calls[0] == "using MakkerJutulDarcy, Makker" and kernel.calls[-1] == "1 + 1"

        await host.change_plugins(remove="jutuldarcy")
        assert "jutuldarcy" not in [p.name for p in host.session_plugins]
        assert "JutulDarcy" in _deps(env)  # what it installed stays
    finally:
        await host.aclose()


async def test_a_simulator_added_to_a_running_julia_asks_before_it_starts_again(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent.plugin_tools import make_plugin_tools
    from makker.kernel.result import EvalResult
    from makker.plugins.folder import AgentCanAdd
    from makker.session_host import _LOADED

    csv = _deps(prepared.prepare_base(quiet=True))["CSV"]
    loaded = {"said": ""}
    kernel = FakeJulia(
        eval_handler=lambda code: EvalResult(output="", stdout=loaded["said"] * (code == _LOADED))
    )
    host = await _general_session(monkeypatch, tmp_path, kernel)
    try:
        add, _ = make_plugin_tools(host.session)
        await host.session.julia.eval("using CSV")
        env = workspace_julia_env(tmp_path / "ws")
        before = (env / "Manifest.toml").read_text()

        # The simulator needs an older CSV than the one this Julia has loaded.
        loaded["said"] = f"{csv} 1.3.0\n"
        pkg["versions"]["CSV"] = "0.10.17"
        reply = await _call(add, name="jutuldarcy")
        assert reply.startswith("ERROR: JutulDarcy needs other versions of packages")
        assert "(CSV)" in reply and "restart=True" in reply and "Can be added" not in reply
        assert (env / "Manifest.toml").read_text() == before and host.plugin_entries == ()
        assert [p.name for p in env.parent.iterdir() if p.is_dir()] == [env.name]
        # The user's add is refused in a form the page offers the agent for.
        with pytest.raises(AgentCanAdd, match="ask the agent to add it"):
            await host.change_plugins(add="jutuldarcy")
        assert kernel.restart_count == 0

        before_restart = len(kernel.calls)
        reply = await _call(add, name="jutuldarcy", restart=True)
        assert "Julia was started again for it" in reply and kernel.restart_count == 1
        assert "JutulDarcy" in _deps(env) and host.plugin_entries == ("jutuldarcy",)
        # The new Julia loads the simulator's warm package; the setup calls after
        # it come in an order the event loop decides.
        assert "using MakkerJutulDarcy, Makker" in kernel.calls[before_restart:]
        assert host.session.warm.name == "MakkerJutulDarcy"
    finally:
        await host.aclose()


async def test_a_simulator_whose_packages_were_left_out_when_borrowed_is_brought_when_added(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent.plugin_tools import make_plugin_tools
    from makker.kernel.result import EvalResult
    from makker.session_host import _LOADED

    csv = _deps(prepared.prepare_base(quiet=True))["CSV"]
    loaded = f"{csv} 1.3.0\n"
    kernel = FakeJulia(eval_handler=lambda code: EvalResult("", stdout=loaded * (code == _LOADED)))
    host = await _general_session(monkeypatch, tmp_path, kernel)
    try:
        add, _ = make_plugin_tools(host.session)
        await host.session.julia.eval("using CSV")
        env = workspace_julia_env(tmp_path / "ws")
        # OPM Flow borrows JutulDarcy's packages, which need an older CSV than the
        # one this Julia has loaded: it is added without them.
        pkg["versions"]["CSV"] = "0.10.17"
        assert "Added OPM Flow" in await _call(add, name="opm")
        assert "JutulDarcy" not in _deps(env)

        # JutulDarcy itself is not taken for there, nor brought in unasked.
        reply = await _call(add, name="jutuldarcy")
        assert reply.startswith("ERROR: JutulDarcy needs other versions of packages")
        assert "JutulDarcy" not in _deps(env) and host.plugin_entries == ("opm",)
        reply = await _call(add, name="jutuldarcy", restart=True)
        assert "its packages are in this project's Julia environment" in reply
        assert "JutulDarcy" in _deps(env) and kernel.restart_count == 1
    finally:
        await host.aclose()


async def test_a_simulator_added_while_julia_starts_is_checked_against_what_it_loaded(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.kernel.result import EvalResult
    from makker.plugins.folder import PluginError
    from makker.session_host import _LOADED

    csv = _deps(prepared.prepare_base(quiet=True))["CSV"]
    up = asyncio.Event()

    class Starting(FakeJulia):
        async def __aenter__(self) -> FakeJulia:
            await up.wait()
            return self

    loaded = f"{csv} 1.3.0\n"
    kernel = Starting(eval_handler=lambda code: EvalResult("", stdout=loaded * (code == _LOADED)))
    host = await _general_session(monkeypatch, tmp_path, kernel)
    try:
        host.session.julia.begin()
        await asyncio.sleep(0)
        # The simulator needs an older CSV than the one the starting Julia loads.
        pkg["versions"]["CSV"] = "0.10.17"
        adding = asyncio.ensure_future(host.change_plugins(add="jutuldarcy", by="agent"))
        await asyncio.sleep(0.05)
        assert not adding.done()  # it waits for Julia to be up
        up.set()
        with pytest.raises(PluginError, match="needs other versions"):
            await adding
        assert host.plugin_entries == () and "JutulDarcy" not in _deps(
            workspace_julia_env(tmp_path / "ws")
        )
    finally:
        up.set()
        await host.aclose()


async def test_only_a_plugin_that_brings_julia_packages_waits_for_a_julia_that_starts(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    begun, proceed = threading.Event(), threading.Event()
    make = prepared._make

    def slow(*args: Any) -> Any:  # packages compiled for minutes, the project's lock held
        begun.set()
        assert proceed.wait(10)
        return make(*args)

    def plugin(name: str, text: str) -> str:
        (tmp_path / name).mkdir()
        (tmp_path / name / "plugin.toml").write_text(f'name = "{name}"\n{text}\n', "utf-8")
        return str(tmp_path / name)

    monkeypatch.setattr(prepared, "_make", slow)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    # OPM Flow asks for JutulDarcy's environment: Julia starts behind the session.
    write_config(workspace, plugins=("opm",))
    host = await _general_session(monkeypatch, tmp_path, FakeJulia())
    try:
        assert await asyncio.to_thread(begun.wait, 10)
        # One that asks for what the session has already is added at once, and
        # the agent rebuilt on it.
        history = plugin("history", 'plugins = ["opm"]')
        await asyncio.wait_for(host.change_plugins(add=history), 5)
        assert "history" in [p.name for p in host.session_plugins]
        assert host.julia_plugins == {"jutuldarcy"}
        assert not host.warmup_task.done() and host.session.julia.kernel is None

        # One that borrows another environment waits, and then brings it.
        cells = plugin("cells", '[julia]\nenvironment = "battmo"')
        adding = asyncio.ensure_future(host.change_plugins(add=cells))
        await asyncio.sleep(0.05)
        assert not adding.done()
        proceed.set()
        await asyncio.wait_for(adding, 10)
        assert {"JutulDarcy", "BattMo"} <= set(_deps(workspace_julia_env(workspace)))
        assert host.julia_plugins == {"jutuldarcy", "battmo"}
    finally:
        proceed.set()
        await host.aclose()


async def test_a_simulator_is_not_set_apart_when_the_projects_environment_cannot_be_made(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.julia.env_setup import EnvSetupError
    from makker.plugins.folder import PluginError

    def unreachable(*args: Any, **kwargs: Any) -> Any:
        raise EnvSetupError("the registry could not be reached")

    host = await _general_session(monkeypatch, tmp_path, FakeJulia())
    monkeypatch.setattr(prepared, "project_env", unreachable)
    try:
        with pytest.raises(PluginError, match="could not be made: the registry could not"):
            await host.change_plugins(add="jutuldarcy")
        assert host.plugin_entries == ()
        assert not (tmp_path / "ws" / ".makker" / "julia-envs").exists()
    finally:
        await host.aclose()


async def test_a_julia_whose_start_fails_after_it_runs_is_closed(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent import builder as builder_mod

    closed: list[bool] = []

    class Closing(FakeJulia):
        async def __aexit__(self, *_: Any) -> None:
            closed.append(True)

    def broken(project: Path) -> list[Any]:
        raise RuntimeError("no sources")

    monkeypatch.setattr(builder_mod, "resolve_package_sources", broken)
    host = await _general_session(monkeypatch, tmp_path, Closing())
    try:
        with pytest.raises(RuntimeError, match="no sources"):
            await host.session.julia.eval("1 + 1")
        assert closed == [True] and host.session.julia.kernel is None
    finally:
        await host.aclose()


async def test_a_simulator_joins_a_running_julia_that_has_nothing_of_it_loaded(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    kernel = FakeJulia()
    host = await _general_session(monkeypatch, tmp_path, kernel)
    # Replacing the environment waits for whoever is making it: not on the
    # server's event loop, which every session shares.
    adopted_on = []
    adopt = prepared.adopt
    monkeypatch.setattr(
        prepared,
        "adopt",
        lambda staged: adopted_on.append(threading.current_thread()) or adopt(staged),
    )
    try:
        await host.session.julia.eval("1 + 1")
        await host.change_plugins(add="jutuldarcy", by="agent")
        assert "JutulDarcy" in _deps(workspace_julia_env(tmp_path / "ws"))
        assert kernel.restart_count == 0 and "using MakkerJutulDarcy, Makker" in kernel.calls
        assert adopted_on and threading.main_thread() not in adopted_on
    finally:
        await host.aclose()


async def test_julia_starts_apart_from_a_plugin_that_is_being_prepared(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    from makker import progress
    from makker.julia.progress import LOADING

    begun, proceed = threading.Event(), threading.Event()
    stage = prepared.stage

    def slow(*args: Any) -> Any:
        progress.step("Compiling")
        begun.set()
        assert proceed.wait(10)
        return stage(*args)

    monkeypatch.setattr(prepared, "stage", slow)
    host = await _general_session(monkeypatch, tmp_path, FakeJulia())
    ended = []
    host.on_repl_setup = lambda _name, _task, setup, over: ended.append(setup) if over else None
    try:
        adding = asyncio.ensure_future(host.change_plugins(add="jutuldarcy"))
        assert await asyncio.to_thread(begun.wait, 10)
        await host.session.julia.eval("1 + 1")
        await asyncio.sleep(0.01)
        # Each is one of its own: the plugin's is still at what it was.
        assert [setup.at() for setup in host.setups] == ["Compiling"]
        assert [setup.log[0] for setup in ended] == ["Starting Julia"]
        proceed.set()
        await asyncio.wait_for(adding, 10)
        await asyncio.sleep(0.01)
        assert host.setups == {} and ended[-1].log == ["Compiling", LOADING]
    finally:
        proceed.set()
        await host.aclose()


async def test_a_simulator_is_not_added_over_what_another_session_added_meanwhile(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.plugins.folder import PluginError

    host = await _general_session(monkeypatch, tmp_path, FakeJulia())
    stage = prepared.stage

    def stage_while_another_adds(workspace: Path, plugin: Any) -> Path | None:
        staged = stage(workspace, plugin)
        own = workspace_julia_env(workspace) / "Project.toml"
        own.write_text(own.read_text().replace("[deps]\n", '[deps]\nTides = "0000"\n', 1))
        return staged

    try:
        await host.session.julia.eval("1 + 1")
        monkeypatch.setattr(prepared, "stage", stage_while_another_adds)
        with pytest.raises(PluginError, match="was changed while") as refused:
            await host.change_plugins(add="jutuldarcy", by="agent")
        assert str(refused.value).startswith("JutulDarcy was not added: this project's")
        env = workspace_julia_env(tmp_path / "ws")
        assert host.plugin_entries == () and "Tides" in _deps(env)
        assert [p.name for p in env.parent.iterdir() if p.is_dir()] == [env.name]
    finally:
        await host.aclose()


async def test_a_simulator_is_not_added_behind_julia_code_that_still_runs(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent.plugin_tools import make_plugin_tools
    from makker.jobs.manager import StillRunning
    from makker.plugins.folder import PluginError

    turn, release, prepped = asyncio.Lock(), asyncio.Event(), asyncio.Event()

    class OneAtATime(FakeJulia):
        async def eval(self, code: str, on_chunk: Any = None) -> Any:
            async with turn:  # as a kernel takes its calls
                if code == "solve()":
                    await release.wait()
                if code == "prep()":
                    await prepped.wait()
                return await super().eval(code, on_chunk)

    host = await _general_session(monkeypatch, tmp_path, OneAtATime())
    try:
        add, _ = make_plugin_tools(host.session)
        julia, jobs = host.session.julia, host.session.jobs
        await julia.eval("1 + 1")
        # A call of the same turn, still within its wait, holds it back too: it
        # can run for hours, and the adding would wait behind it all that time.
        jobs.eval_wait = 30
        prepping = asyncio.ensure_future(
            jobs.run_eval("run_julia", lambda write: julia.eval("prep()"), repl=julia)
        )
        await asyncio.sleep(0.05)
        reply = await asyncio.wait_for(_call(add, name="jutuldarcy"), 5)
        assert reply.startswith("ERROR: Julia is busy with a run")
        prepped.set()
        await prepping
        jobs.eval_wait = 0.05
        with pytest.raises(StillRunning):  # a long call, moved to the background
            await jobs.run_eval("run_julia", lambda write: julia.eval("solve()"), repl=julia)

        # Asking Julia what it has loaded would wait for that call to end.
        reply = await asyncio.wait_for(_call(add, name="jutuldarcy"), 5)
        assert reply.startswith("ERROR: Julia is still running eval-2")
        assert "`wait_job` waits for it; `stop_job` interrupts it." in reply
        # A person gets it in words for people: no tool names, no job id.
        with pytest.raises(PluginError, match=r"^Julia is busy with a run\. Let it finish"):
            await asyncio.wait_for(host.change_plugins(add="jutuldarcy"), 5)
        env = workspace_julia_env(tmp_path / "ws")
        assert host.plugin_entries == () and "JutulDarcy" not in _deps(env)
        assert [p.name for p in env.parent.iterdir() if p.is_dir()] == [env.name]

        release.set()
        await jobs.attend("eval-2")
        assert "Added JutulDarcy" in await _call(add, name="jutuldarcy")
    finally:
        release.set()
        prepped.set()
        await host.aclose()


async def test_a_simulator_whose_adding_is_stopped_leaves_no_folder_beside_the_environment(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    from makker import progress

    host = await _general_session(monkeypatch, tmp_path, FakeJulia())
    begun, proceed = threading.Event(), threading.Event()
    stage, made = prepared.stage, []

    def slow(workspace: Path, plugin: Any) -> Path | None:
        progress.step("Compiling")
        begun.set()
        assert proceed.wait(10)
        made.append(stage(workspace, plugin))
        return made[-1]

    monkeypatch.setattr(prepared, "stage", slow)
    try:
        adding = asyncio.ensure_future(host.change_plugins(add="jutuldarcy", by="agent"))
        assert await asyncio.to_thread(begun.wait, 10)
        adding.cancel()  # the user stops the turn while the packages are compiled
        with pytest.raises(asyncio.CancelledError):
            await adding
        # The build is on a thread, which goes on to its end with nobody waiting, and
        # is shown until then.
        assert [setup.at() for setup in host.setups] == ["Compiling"]
        proceed.set()
        for _ in range(250):
            if made and not made[0].exists():
                break
            await asyncio.sleep(0.02)
        env = workspace_julia_env(tmp_path / "ws")
        assert made and made[0] is not None and not made[0].exists()
        assert [p.name for p in env.parent.iterdir() if p.is_dir()] == [env.name]
        assert host.setups == {}
        assert host.plugin_entries == () and "JutulDarcy" not in _deps(env)
    finally:
        proceed.set()
        await host.aclose()


async def test_a_simulator_that_does_not_fit_a_running_session_gets_its_own_environment(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent.plugin_tools import make_plugin_tools
    from makker.interfaces.server.routes.plugins import _listing

    kernel = FakeJulia()
    host = await _general_session(monkeypatch, tmp_path, kernel)
    try:
        add, _ = make_plugin_tools(host.session)
        await host.session.julia.eval("1 + 1")
        env = workspace_julia_env(tmp_path / "ws")
        own = env / "Project.toml"
        own.write_text(own.read_text().replace("[deps]\n", '[deps]\nTides = "0000"\n'))
        before = own.read_text()

        pkg["clash"] = {"JutulDarcy", "Tides"}
        reply = await _call(add, name="jutuldarcy")
        apart = tmp_path / "ws" / ".makker" / "julia-envs" / "jutuldarcy"
        assert f"so they are in one of their own at {apart}" in reply
        assert "JutulDarcy" in _deps(apart) and own.read_text() == before
        # The running Julia goes on as it was.
        assert kernel.restart_count == 0 and host.plugin_entries == ("jutuldarcy",)
        assert "using MakkerJutulDarcy, Makker" not in kernel.calls
        # And the Plugins dialog says where its packages are.
        await host.apply_plugins()
        [row] = [p for p in _listing(host)["plugins"] if p["name"] == "jutuldarcy"]
        assert row["on"] and row["note"] == "In its own Julia environment"
    finally:
        await host.aclose()


async def test_a_simulator_whose_packages_could_not_be_fetched_is_not_set_apart(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.plugins.folder import PluginError

    host = await _general_session(monkeypatch, tmp_path, FakeJulia())
    try:
        await host.session.julia.eval("1 + 1")
        env = workspace_julia_env(tmp_path / "ws")
        own = env / "Project.toml"
        own.write_text(own.read_text().replace("[deps]\n", '[deps]\nTides = "0000"\n'))

        pkg["fails"] = ["ERROR: could not download JutulDarcy (timed out)"]
        with pytest.raises(PluginError, match="timed out") as failed:
            await host.change_plugins(add="jutuldarcy", by="agent")
        assert str(failed.value).startswith("JutulDarcy was not added: its Julia packages")
        assert host.plugin_entries == () and prepared.apart(tmp_path / "ws") == {}
        # Added again when the download gets through, it is in the project's own.
        await host.change_plugins(add="jutuldarcy", by="agent")
        assert "JutulDarcy" in _deps(env) and prepared.apart(tmp_path / "ws") == {}
    finally:
        await host.aclose()


def test_setup_prepares_the_simulators_it_is_asked_for(
    pkg: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli.main import main

    home = ["--state-home", str(tmp_path / "data")]
    assert main(["setup", "--with", "nothing", *home]) == 2
    assert "no plugin named nothing has a Julia environment" in capsys.readouterr().err

    assert main(["setup", "--with", "jutuldarcy", *home]) == 0
    out = capsys.readouterr().out
    assert "JutulDarcy's packages are prepared" in out and prepared.ready(_jutuldarcy())
    assert prepared.env_dir("jutuldarcy").is_relative_to(tmp_path / "data")
    # Once prepared, a simulator is looked at and renewed with the base.
    assert main(["setup", "--check", *home]) == 0
    assert "JutulDarcy's packages: prepared" in capsys.readouterr().out
    assert main(["setup", "--check", "--with", "battmo", "--with", "jutuldarcy", *home]) == 1
    out = capsys.readouterr().out
    # Each is said, also after one that is not prepared.
    assert "BattMo's packages: not prepared" in out and "JutulDarcy's packages: prepared" in out
    ran = len(pkg["ran"])
    assert main(["setup", "--force", *home]) == 0
    assert len(pkg["ran"]) > ran


def test_setup_asks_at_a_terminal_before_it_builds_and_not_with_yes(
    pkg: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from makker.interfaces.cli import setup as setup_cmd
    from makker.interfaces.cli.main import main

    home = ["--state-home", str(tmp_path / "data")]
    asked: list[str] = []

    def answer(_prompt: str) -> str:
        asked.append("simulators")
        assert not prepared.ready()  # asked first, so the build needs no one
        return "jutuldarcy"

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(setup_cmd, "_ask_key", lambda: asked.append("key"))
    monkeypatch.setenv("OPENAI_API_KEY", "")

    assert main(["setup", *home]) == 0
    out = capsys.readouterr().out
    assert asked == ["simulators", "key"]
    assert "jutuldarcy   JutulDarcy (not prepared)" in out
    assert prepared.ready(_jutuldarcy())
    # No key was given, so the last line says how one is.
    assert out.rstrip().endswith(
        "Next: `makker key openai` for a model, then `makker` in any folder."
    )

    # A script answers nothing: --yes, or no terminal.
    asked.clear()
    assert main(["setup", "--yes", "--force", *home]) == 0
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(["setup", "--force", *home]) == 0
    assert asked == []


def test_setup_can_leave_julia_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli.main import main
    from makker.julia import fetch

    def untouched(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("--no-julia fetched or prepared something")

    monkeypatch.setattr(fetch, "fetch_julia", untouched)
    monkeypatch.setattr(prepared, "prepare_base", untouched)
    monkeypatch.setenv("OPENAI_API_KEY", "set")
    home = ["--state-home", str(tmp_path / "data")]

    assert main(["setup", "--no-julia", "--yes", *home]) == 0
    out = capsys.readouterr().out
    assert "a session works in Python" in out
    assert out.rstrip().endswith("Next: `makker` in any folder.")
    assert main(["setup", "--no-julia", "--with", "jutuldarcy", *home]) == 2


def test_setup_can_leave_compiling_to_the_first_session(
    pkg: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from makker.interfaces.cli import web
    from makker.interfaces.cli.main import main

    monkeypatch.setenv("OPENAI_API_KEY", "set")
    home = ["--state-home", str(tmp_path / "data")]
    assert main(["setup", "--no-compile", "--yes", *home]) == 0
    assert "compiled when a session first uses them" in capsys.readouterr().out
    assert pkg["ran"] == [] and not prepared.ready()
    assert main(["setup", "--no-compile", "--with", "jutuldarcy", *home]) == 2

    # The desktop app installs so, and compiles behind its window.
    monkeypatch.setattr("makker.julia.requirements.julia_on_machine", lambda: True)
    web._prepare_julia().join()
    assert prepared.ready()


def test_an_upgrade_prepares_again_what_the_machine_had_and_this_makker_outgrew(
    pkg: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli.main import main

    here = ["--state-home", str(tmp_path / "data"), "--workspace", str(tmp_path)]
    # A machine that prepared nothing has nothing to renew.
    assert main(["upgrade", "--env-only", *here]) == 0
    assert pkg["ran"] == [] and not prepared.env_dir().exists()

    env = prepared.project_env(tmp_path, [_jutuldarcy()]).path
    (tmp_path / ".makker" / "config.toml").write_text('plugins = ["jutuldarcy"]\n')
    capsys.readouterr()
    assert main(["upgrade", "--env-only", *here]) == 0
    assert "Preparing" not in capsys.readouterr().out

    # A new Makker ships another runtime: what was prepared is prepared again,
    # and the folder's copy follows it.
    for name in ("base", "jutuldarcy"):
        (prepared.env_dir(name) / prepared.STAMP).write_text("an older Makker\n")
    assert main(["upgrade", "--env-only", *here]) == 0
    said = capsys.readouterr().out
    assert "(the base)" in said and "(JutulDarcy)" in said
    assert prepared.ready() and prepared.ready(_jutuldarcy())
    assert not prepared.env_dir("battmo").exists()
    assert prepared.current(tmp_path, [_jutuldarcy()])
    assert prepared.followed(env) == "jutuldarcy"


async def test_julia_starts_again_on_a_folder_of_the_agents_choice(
    pkg: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    configs: list[Any] = []
    host = await _general_session(monkeypatch, tmp_path, FakeJulia(), configs=configs)
    study = tmp_path / "study"
    study.mkdir()
    (study / "Project.toml").write_text('[deps]\nExample = "0"\n', encoding="utf-8")
    try:
        # As `reset_julia(environment="<folder>")` does, before Julia's first call
        # and after it.
        assert await host.session.julia.use(study) == study
        await host.session.julia.use(None)
        assert await host.session.julia.use(study) == study
        assert [config.julia_project for config in configs][-1] == study
    finally:
        await host.aclose()
