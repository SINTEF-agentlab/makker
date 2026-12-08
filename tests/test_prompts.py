"""Tests for session-prompt assembly."""

from __future__ import annotations

from pathlib import Path

from makker.agent.prompts import assemble_session_prompt
from makker.plugins.base import JuliaPackages, Plugin


def _plugin(tmp_path: Path, name: str = "test", package: str = "Foo") -> Plugin:
    return Plugin(
        name=name,
        title=name.title(),
        description=f"Simulate things with {package}.",
        hints=f"{package} hints.",
        skill_dirs=((str(tmp_path / "skills"), name.title()),),
        julia=JuliaPackages(env=tmp_path / "julia_env", imports=(package,), package=package),
    )


def _prompt(tmp_path: Path, **kwargs) -> str:
    return assemble_session_prompt([_plugin(tmp_path)], julia=True, **kwargs)


def test_prompt_is_native_first(tmp_path: Path) -> None:
    p = _prompt(tmp_path)
    assert "native plotters" in p
    assert "Each picture comes back to you" in p
    # The old return-a-Figure contract is gone.
    assert "must return a Makie" not in p
    assert "Code must return" not in p
    # The general prompt names no simulator: no hardcoded plotter names.
    for surface, windows in (("web", True), ("tui", True), ("tui", False)):
        p = _prompt(tmp_path, surface=surface, open_windows=windows)
        assert "plot_reservoir" not in p and "plot_well_results" not in p
        assert "simulator's" not in p


def test_prompt_describes_glmakie_window_behavior(tmp_path: Path) -> None:
    p = _prompt(tmp_path)
    assert "GLMakie" in p
    assert "live window" in p


def test_prompt_states_window_availability_per_session(tmp_path: Path) -> None:
    windowed = _prompt(tmp_path, open_windows=True)
    headless = _prompt(tmp_path, open_windows=False)
    # Windowed: promises an interactive window, no caveat.
    assert "live plot windows are available" in windowed
    assert "HEADLESS" not in windowed
    # Headless: explicit caveat so the agent won't claim a window opened.
    assert "HEADLESS" in headless
    assert "Never tell the user a window opened" in headless


def test_prompt_states_working_directory_when_given(tmp_path: Path) -> None:
    with_ws = _prompt(tmp_path, workspace=tmp_path)
    without = _prompt(tmp_path)
    # Given a workspace, the absolute working directory is stated up front so
    # the agent builds correct paths without a pwd/ls round-trip.
    assert f"Working directory: {tmp_path}" in with_ws
    # Omitted when not given (the RunConfig hash path) so a per-session path
    # does not destabilize the attribution hash.
    assert "Working directory" not in without


def test_session_prompt_resume_note(tmp_path: Path) -> None:
    fresh = _prompt(tmp_path)
    resumed = _prompt(tmp_path, resumed=True)
    assert "resumed" not in fresh
    assert "Session continuity" in resumed
    assert "Julia REPL restarted" in resumed
    both = _prompt(tmp_path, resumed=True, python=True)
    assert "the Julia and Python REPLs restarted" in both


def test_prompt_leaves_maths_format_to_the_model(tmp_path: Path) -> None:
    # Every front end handles LaTeX now, so the prompt neither forbids nor asks for it.
    for surface in ("web", "tui"):
        assert "LaTeX" not in _prompt(tmp_path, surface=surface)


def test_no_plugin_is_singled_out(tmp_path: Path) -> None:
    first, second = _plugin(tmp_path, "first", "Foo"), _plugin(tmp_path, "second", "Bar")
    p = assemble_session_prompt(
        [first, second],
        julia=True,
        package_sources={"Foo": "/depot/Foo", "Bar": "/depot/Bar"},
    )
    # Each has a section of the same form, in the list's order.
    for plugin, package in ((first, "Foo"), (second, "Bar")):
        section = p[p.index(f"## {plugin.title}") :]
        assert section.index(f"Simulate things with {package}.") < section.index(
            f"Its Julia packages ({package}) are in this session's Julia environment."
        )
        assert f"{package}'s source is already on disk at:\n  /depot/{package}" in section
        assert f"{package} hints." in section
    assert p.index("## First") < p.index("## Second")
    assert "Active simulator" not in p and "Simulator hints" not in p


def test_a_plugin_with_an_environment_of_its_own_says_how_to_reach_it(tmp_path: Path) -> None:
    own = tmp_path / ".makker" / "julia-envs" / "test"
    p = _prompt(tmp_path, apart={"test": own})
    assert f"so they are in one of their own at {own}:" in p
    assert 'reset_julia(environment="test")' in p and f"julia --project={own}" in p
    # Without Julia in the session, its Julia packages go unmentioned.
    assert "Its Julia packages" not in assemble_session_prompt([_plugin(tmp_path)], python=True)


def test_the_repl_the_plugins_bring_packages_for_is_named_first(tmp_path: Path) -> None:
    with_packages = _prompt(tmp_path, python=True)
    assert with_packages.index("`run_julia` and") < with_packages.index("`run_python` runs")
    assert "Three tool families" in with_packages
    alone = assemble_session_prompt([], python=True, julia=True)
    assert alone.index("`run_python` runs") < alone.index("`run_julia` and")
    assert "made at the first call" in alone and "made at the first call" not in with_packages
