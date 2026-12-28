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
    assert "a package's own plotting functions" in p
    assert "check that it shows what you meant" in p
    # The old return-a-Figure contract is gone.
    assert "must return a Makie" not in p
    assert "Code must return" not in p
    # The general prompt names no simulator: no hardcoded plotter names.
    for surface, windows in (("web", True), ("tui", True), ("tui", False)):
        p = _prompt(tmp_path, surface=surface, open_windows=windows)
        assert "plot_reservoir" not in p and "plot_well_results" not in p
        assert "simulator's" not in p


def test_prompt_says_where_a_figure_shows_on_each_surface(tmp_path: Path) -> None:
    web = _prompt(tmp_path, surface="web")
    windowed = _prompt(tmp_path, open_windows=True)
    headless = _prompt(tmp_path, open_windows=False)
    assert "side panel they can rotate, zoom and pan" in web
    assert "in a web app" in web
    assert "opens it in a window the user can rotate" in windowed
    assert "in a terminal" in windowed and "no window opens" not in windowed
    # Headless: said outright, so the agent won't claim a window opened, and
    # it is not offered a look at the user's view of one.
    assert "Do not tell them they can rotate, zoom or drag it" in headless
    assert "Do not tell them" not in windowed and "Do not tell them" not in web
    assert "recapture_julia_plot" not in headless
    assert "recapture_julia_plot" in web and "recapture_julia_plot" in windowed


def test_the_agent_knows_where_the_user_finds_the_study(tmp_path: Path) -> None:
    web, terminal, alone = (_prompt(tmp_path, surface=on) for on in ("web", "tui", "cli"))
    assert "Under Study in the side panel" in web and "`[the study](#study)`" in web
    assert "`/study` shows the user" in terminal and "#study" not in terminal
    assert "what the answers rest on" not in alone  # where there are no commands


def test_prompt_states_working_directory_when_given(tmp_path: Path) -> None:
    with_ws = _prompt(tmp_path, workspace=tmp_path)
    without = _prompt(tmp_path)
    # Given a workspace, the absolute working directory is stated up front so
    # the agent builds correct paths without a pwd/ls round-trip.
    assert f"Working directory: {tmp_path}" in with_ws
    # Omitted when not given (the RunConfig hash path) so a per-session path
    # does not destabilize the attribution hash.
    assert "Working directory" not in without


def test_the_agent_is_told_of_the_projects_other_sessions(tmp_path: Path) -> None:
    others = "2026-12-26-0900-1940 “The plate”"
    assert f"look things up in with `history`: {others}." in _prompt(tmp_path, others=others)
    assert "`history`" not in _prompt(tmp_path)
    # A subagent has its task from the agent, which knows of them.
    assert others not in _prompt(tmp_path, others=others, subagent=True)


def test_session_prompt_resume_note(tmp_path: Path) -> None:
    fresh = _prompt(tmp_path)
    resumed = _prompt(tmp_path, resumed=True)
    assert "resumed" not in fresh
    assert "## Resumed conversation" in resumed
    assert "the Julia session was started again" in resumed
    both = _prompt(tmp_path, resumed=True, python=True)
    assert "the Julia and Python sessions were started again" in both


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
        assert (
            f"{package}'s source, with its examples and documentation, is at /depot/{package}."
            in section
        )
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
    assert "persistent Julia and Python sessions" in with_packages
    assert "holds the plugins' packages" in with_packages
    alone = assemble_session_prompt([], python=True, julia=True)
    assert "persistent Python and Julia sessions" in alone
    assert "the project's own, with a base of common packages" in alone
