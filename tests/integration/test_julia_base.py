"""Julia's base packages, prepared on the machine, and a project's copy of them.

The claim the design rests on: an environment that is a copy of the prepared
one loads what was compiled for it, and what a project adds stays its own.
Needs Julia and its package registry; with an empty depot it compiles the
figure packages, which takes minutes.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from makker.julia import env_setup, prepared
from makker.julia.session import FIGURES_JL
from makker.kernel import JuliaKernel, KernelConfig
from makker.plugins import environments
from makker.workspace import manifest_entries

pytestmark = pytest.mark.integration


@pytest.mark.skipif(shutil.which("julia") is None, reason="Julia is required")
async def test_a_project_loads_what_the_base_compiled_and_adds_to_itself_alone(
    tmp_path: Path,
) -> None:
    one, other = tmp_path / "one", tmp_path / "other"
    one.mkdir()
    other.mkdir()
    env, note, *_ = prepared.project_env(one)
    assert note is not None and "compiled for this machine" in note
    base = prepared.env_dir()
    listed = (base / "Project.toml").read_text(encoding="utf-8")

    async with JuliaKernel(KernelConfig(julia_project=env, cwd=one)) as julia:
        # Compiled already, though this environment has loaded nothing yet.
        ready = await julia.eval('print(Base.isprecompiled(Base.identify_package("Makker")))')
        assert not ready.error and ready.stdout.strip() == "true", ready
        loaded = await julia.eval("using Makker, CairoMakie; print(nameof(Makker))")
        assert not loaded.error and loaded.stdout.strip() == "Makker", loaded.error

        added = await julia.eval('import Pkg; Pkg.add("Example"); using Example; print(1)')
        assert not added.error, added.error

    assert "Example" in (env / "Project.toml").read_text(encoding="utf-8")
    # The machine's list and another project's copy have no part in that.
    assert (base / "Project.toml").read_text(encoding="utf-8") == listed
    assert prepared.ready()
    theirs = prepared.project_env(other).path
    assert "Example" not in (theirs / "Project.toml").read_text(encoding="utf-8")
    # The project keeps what it added when its environment is looked up again.
    assert prepared.project_env(one) == prepared.Made(env)
    assert "Example" in (env / "Project.toml").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("julia") is None, reason="Julia is required")
def test_a_shipped_simulator_leaves_the_base_as_it_was_compiled(tmp_path: Path) -> None:
    base = manifest_entries(prepared.prepare_base())
    moved = {}
    for name, plugin in environments.by_name().items():
        env = tmp_path / name
        shutil.copytree(prepared.env_dir(), env)
        env_setup.add_plugin_packages(plugin, env, prepared._hold(plugin))
        now = manifest_entries(env)
        if other := [p for p in base if now.get(p, {}).get("version") != base[p].get("version")]:
            moved[name] = other
    # Each has what is built on it compiled a second time, Makie and its backends too:
    # bound it in `julia/base_env/Project.toml`.
    assert moved == {}


_DRAW = 'lines!(Axis(f[1, 1], title = "{title}"), 1:3, [2, 1, 3])'


@pytest.mark.skipif(shutil.which("julia") is None, reason="Julia is required")
async def test_a_figure_in_the_repl_is_a_still_picture_whatever_backend_is_active(
    tmp_path: Path,
) -> None:
    env = prepared.project_env(tmp_path).path
    figures = tmp_path / "figures"

    def saved() -> list[str]:
        """The titles of the pictures saved so far, oldest first."""
        files = sorted(figures.glob("*.png"))
        assert all(file.read_bytes().startswith(b"\x89PNG") for file in files)
        return [file.with_suffix(".txt").read_text(encoding="utf-8") for file in files]

    config = KernelConfig(
        julia_project=env,
        cwd=tmp_path,
        load=(FIGURES_JL,),
        env={"MAKKER_FIGURES": str(figures)},
    )
    async with JuliaKernel(config) as julia:
        # The call's value, and not a figure with nothing drawn in it yet.
        draw = _DRAW.format(title="Ends  with")
        cairo = await julia.eval(f"using CairoMakie\nf = Figure(); {draw}; f")
        assert not cairo.error, cairo.error
        await julia.eval("Figure()")
        assert saved() == ["Ends with"]

        # WGLMakie draws in a browser only. Displayed here, the figure is a
        # picture: no page is opened, and no screen without one stays on it, so
        # a figure that is displayed first and drawn after is drawn all the same.
        draw = _DRAW.format(title="In a page")
        web = await julia.eval(
            "import WGLMakie; WGLMakie.activate!()\n"
            f"f = Figure(); display(f); {draw}\n"
            "print(length(f.scene.current_screens), Makie.current_backend())"
        )
        assert not web.error and web.stdout == "0WGLMakie", web
        assert saved() == ["Ends with", "In a page"]

        # GLMakie shows it in its window without asking; the picture is taken after.
        draw = _DRAW.format(title="In a window")
        window = await julia.eval(
            "import GLMakie; GLMakie.activate!(visible = false)\n"
            f"f = Figure(); {draw}; display(f); print(Makie.current_backend())"
        )
        assert not window.error and window.stdout == "GLMakie", window
        assert saved() == ["Ends with", "In a page", "In a window"]
        # Once: the window still shows it after the next call.
        await julia.eval("1 + 1")
        assert len(saved()) == 3


def _stand_in_simulator(root: Path):
    """A simulator as Makker ships one, small: one registered package, and a
    package of its own beside the list as a warm-up package is."""
    from makker.plugins.base import JuliaPackages, Plugin

    env = root / "julia_env"
    (env / "MakkerTiny" / "src").mkdir(parents=True)
    (env / "Project.toml").write_text(
        "[deps]\n"
        'Example = "7876af07-990d-54b4-ab0e-23690620f79a"\n'
        'Makker = "0d1d1ec9-c0b9-4de0-a260-d13dbbd400b2"\n'
        'MakkerTiny = "5a3c1f0e-6c1b-4a57-9d0a-3f2b7c9e4d11"\n\n'
        '[sources]\nMakker = {path = "Makker"}\nMakkerTiny = {path = "MakkerTiny"}\n',
        encoding="utf-8",
    )
    (env / "MakkerTiny" / "Project.toml").write_text(
        'name = "MakkerTiny"\nuuid = "5a3c1f0e-6c1b-4a57-9d0a-3f2b7c9e4d11"\nversion = "0.1.0"\n\n'
        '[deps]\nExample = "7876af07-990d-54b4-ab0e-23690620f79a"\n',
        encoding="utf-8",
    )
    (env / "MakkerTiny" / "src" / "MakkerTiny.jl").write_text(
        'module MakkerTiny\nusing Example\ngreet() = Example.hello("you")\nend\n',
        encoding="utf-8",
    )
    return Plugin(
        name="tiny",
        title="Tiny",
        skill_dirs=((str(root / "skills"), "Tiny"),),
        julia=JuliaPackages(
            env=root / "julia_env",
            imports=("Example",),
            package="Example",
            warm_package="MakkerTiny",
        ),
    )


@pytest.mark.skipif(shutil.which("julia") is None, reason="Julia is required")
async def test_a_simulator_joins_a_running_julia_from_what_the_machine_prepared(
    tmp_path: Path,
) -> None:
    import tomllib

    from makker.session_host import _LOADED

    plugin = _stand_in_simulator(tmp_path / "sim")
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = prepared.project_env(workspace).path

    async with JuliaKernel(KernelConfig(julia_project=env, cwd=workspace)) as julia:
        assert not (await julia.eval("using CSV")).error
        staged = prepared.stage(workspace, plugin)
        assert staged is not None and prepared.ready(plugin)
        # What this Julia has loaded keeps its version: the base's were held.
        said = (await julia.eval(_LOADED)).stdout.splitlines()
        loaded = dict(line.split() for line in said if len(line.split()) == 2)
        manifest = tomllib.loads((staged / "Manifest.toml").read_text(encoding="utf-8"))
        csv = manifest["deps"]["CSV"][0]
        assert loaded[csv["uuid"]] == csv["version"] and prepared.moved(staged, loaded) == []
        assert prepared.moved(staged, {**loaded, csv["uuid"]: "0.0.1"}) == ["CSV"]

        prepared.adopt(staged)
        # It loads the simulator without a restart, compiled where the machine holds it.
        used = await julia.eval(
            "using MakkerTiny\n"
            'compiled = Base.isprecompiled(Base.identify_package("MakkerTiny"))\n'
            'print(MakkerTiny.greet(), " ", compiled, " ", pkgdir(MakkerTiny))'
        )
        assert not used.error, used.error
        greeting, compiled, where = used.stdout.rsplit(" ", 2)
        assert greeting == "Hello, you" and compiled == "true"
        assert Path(where).resolve() == prepared.held(plugin)["MakkerTiny"].resolve()

    for name in ("Project.toml", "Manifest.toml"):
        assert (env / name).read_text() == (prepared.env_dir("tiny") / name).read_text()
    assert not any(path.is_dir() for path in env.iterdir())


@pytest.mark.skipif(shutil.which("julia") is None, reason="Julia is required")
@pytest.mark.parametrize(("ours", "version"), [("0.5", "0.5.3"), ("0.5.4", None)])
def test_a_package_two_plugins_bound_keeps_to_both_bounds(
    tmp_path: Path, ours: str, version: str | None
) -> None:
    """The plugin does not fit where no version is within both, and has an
    environment of its own then: beside the other it would not run."""
    from makker.julia import env_setup
    from makker.workspace import manifest_entries

    plugin = _stand_in_simulator(tmp_path / "sim")
    template = plugin.julia.env / "Project.toml"
    listed = template.read_text(encoding="utf-8").splitlines()
    listed = [line for line in listed if not line.startswith("Makker =")]  # no part in this
    listed += ["[compat]", 'Example = "0.5 - 0.5.3"']
    template.write_text("\n".join(listed), encoding="utf-8")
    env = tmp_path / "env"
    env.mkdir()
    (env / "Project.toml").write_text(
        '[deps]\nExample = "7876af07-990d-54b4-ab0e-23690620f79a"\n\n'
        f'[compat]\nExample = "{ours}"\n',
        encoding="utf-8",
    )
    held = {"MakkerTiny": plugin.julia.env / "MakkerTiny"}
    if version is not None:
        env_setup.add_plugin_packages(plugin, env, held)
        assert manifest_entries(env)["Example"]["version"] == version
        return
    with pytest.raises(env_setup.EnvSetupError) as refused:
        env_setup.add_plugin_packages(plugin, env, held)
    assert env_setup.unsatisfiable(str(refused.value))
    assert env_setup.why_unsatisfiable(str(refused.value)) == (
        "this project has Example 0.5.4, and it asks for Example 0.5 - 0.5.3"
    )


@pytest.mark.skipif(shutil.which("julia") is None, reason="Julia is required")
async def test_a_session_whose_plugin_brings_julia_packages_starts_julia_behind_it(
    tmp_path: Path,
) -> None:
    from makker.session_host import SessionHost

    workspace = tmp_path / "project"
    workspace.mkdir()
    host = await SessionHost.start(
        surface="web",
        workspace=workspace,
        state_root=tmp_path / "state",
        plugins=[_stand_in_simulator(tmp_path / "sim")],
        julia=True,
        discover=False,
        with_agent=False,
    )
    try:
        # The session is up before Julia is: Julia is made ready behind it.
        assert host.warmup_task is not None and not host.warmup_task.done()
        # A first call waits for it, and finds the plugin's packages loaded.
        said = await host.session.julia.eval("print(MakkerTiny.greet())")
        assert not said.error and said.stdout == "Hello, you", said
        assert host.session.warm.name == "MakkerTiny"

        # Started again on a folder Makker did not make, it finds Makker's own
        # packages, and the project's, behind the folder's.
        study = tmp_path / "study"
        study.mkdir()
        (study / "Project.toml").write_text("[deps]\n", encoding="utf-8")
        assert await host.session.julia.use(study) == study
        said = await host.session.julia.eval(
            "using Makker, CairoMakie, MakkerTiny\nprint(basename(dirname(Base.active_project())))"
        )
        assert not said.error and said.stdout == "study", said
        assert host.session.warm.name == ""
    finally:
        await host.aclose()
