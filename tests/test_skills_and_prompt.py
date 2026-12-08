"""Tests for runtime prompt helpers, Deep Agents assets, and simulator registry."""

from __future__ import annotations

from pathlib import Path

from deepagents.backends import CompositeBackend, LocalShellBackend

from makker.agent.builder import build_backend, skill_sources
from makker.agent.prompts import assemble_session_prompt
from makker.lab.fakes import make_fake_plugin
from makker.paths import SHARED_SKILLS_DIR
from makker.plugins import environments
from makker.plugins.base import JuliaPackages, Plugin


def _skills(plugin: Plugin) -> Path:
    """The folder of a shipped plugin's own guides."""
    return Path(plugin.skill_dirs[0][0])


def test_registry_lists_known_simulators() -> None:
    assert "jutuldarcy" in environments.names()
    assert "battmo" in environments.names()
    assert "fimbul" in environments.names()
    assert "mocca" in environments.names()


def test_assemble_session_prompt_includes_runtime_context(tmp_path: Path) -> None:
    plugin = Plugin(
        name="testsim",
        title="TestSim",
        hints="use the runtime and inspect installed packages",
        skill_dirs=((str(tmp_path / "skills"), "TestSim"),),
        julia=JuliaPackages(
            env=tmp_path / "julia_env", imports=("Jutul", "TestSim"), package="TestSim"
        ),
    )

    prompt = assemble_session_prompt([plugin], julia=True)

    assert "## TestSim" in prompt
    assert "Jutul, TestSim" in prompt
    assert "inspect installed packages" in prompt
    assert "run_julia" in prompt
    assert "write_file" in prompt
    assert "workspace" in prompt
    # Installed source is reachable by its pkgdir path (the general mechanism); with
    # no resolved primary source, the prompt does not yet hand over a concrete path.
    assert "pkgdir(<Package>)" in prompt
    assert "already on disk at" not in prompt
    assert "/packages/" not in prompt
    # Retry guidance lives in HarnessProfile suffix, not the static prompt.
    assert "retry before responding" not in prompt


def test_assemble_session_prompt_hands_over_resolved_source_path(tmp_path: Path) -> None:
    # When the simulator package's source path is resolved at session start, the
    # prompt states it directly so the agent reads it without `using <Sim>;
    # pkgdir(<Sim>)` (which would load the package just to find a known path).
    plugin = Plugin(
        name="testsim",
        title="TestSim",
        skill_dirs=((str(tmp_path / "skills"), "TestSim"),),
        julia=JuliaPackages(
            env=tmp_path / "julia_env", imports=("Jutul", "TestSim"), package="TestSim"
        ),
    )
    src = str(tmp_path / "depot" / "TestSim")

    prompt = assemble_session_prompt([plugin], julia=True, package_sources={"TestSim": src})

    assert src in prompt
    assert "already on disk at" in prompt
    assert "Do not run `using TestSim`" in prompt  # don't pay the load to find it
    assert "pkgdir(<Package>)" in prompt  # other packages still use pkgdir


def test_build_backend_is_a_single_real_path_backend(tmp_path: Path) -> None:
    plugin = make_fake_plugin(tmp_path)

    backend = build_backend(workspace=tmp_path)

    # One real-path backend over the workspace.
    assert isinstance(backend, CompositeBackend)
    assert isinstance(backend.default, LocalShellBackend)
    assert backend.default.virtual_mode is False
    assert backend.routes == {}
    # Skills are sourced from their real directories, the bundled ones first
    # (the user's own follow; see test_skills.py).
    assert skill_sources(plugins=plugin.skill_dirs, user_skills=False) == [
        (str(SHARED_SKILLS_DIR), "Built-in"),
        *plugin.skill_dirs,
    ]


def test_repo_deepagents_skill_assets_exist() -> None:
    assert SHARED_SKILLS_DIR.joinpath("julia-and-repl", "SKILL.md").exists()
    assert SHARED_SKILLS_DIR.joinpath("workspace-and-source", "SKILL.md").exists()
    assert SHARED_SKILLS_DIR.joinpath("plotting-basics", "SKILL.md").exists()
    expected = [
        ("jutuldarcy", "jutuldarcy-overview"),
        ("jutuldarcy", "jutuldarcy-wells"),
        ("jutuldarcy", "jutuldarcy-plotting"),
        ("battmo", "battmo-overview"),
        ("battmo", "battmo-plotting"),
        ("battmo", "battmo-cycling"),
        ("fimbul", "fimbul-overview"),
        ("fimbul", "fimbul-plotting"),
        ("mocca", "mocca-overview"),
    ]
    for sim, skill in expected:
        assert _skills(environments.get(sim)).joinpath(skill, "SKILL.md").exists()


def test_real_adapters_produce_nonempty_session_prompt() -> None:
    for name in environments.names():
        plugin = environments.get(name)
        prompt = assemble_session_prompt([plugin], julia=True)
        assert f"## {plugin.label}" in prompt
        assert plugin.julia.package in prompt


def test_every_simulator_has_env_template_and_overview_skill() -> None:
    for name in environments.names():
        plugin = environments.get(name)
        template = plugin.julia.env / "Project.toml"
        assert template.exists(), f"missing env template for {name}: {template}"
        overview = _skills(plugin) / f"{name}-overview" / "SKILL.md"
        assert overview.exists(), f"missing overview skill for {name}: {overview}"


def test_every_skill_frontmatter_parses_with_name_and_description() -> None:
    """A malformed frontmatter makes deepagents silently skip the skill.

    An unquoted colon in ``description:`` is enough; the skill then never
    reaches the agent, with only a session-time warning to show for it.
    """
    import yaml

    skill_files = list(SHARED_SKILLS_DIR.glob("*/SKILL.md"))
    for name in environments.names():
        skill_files.extend(_skills(environments.get(name)).glob("*/SKILL.md"))
    assert skill_files

    for skill in skill_files:
        text = skill.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{skill}: missing frontmatter"
        frontmatter = text.split("---\n", 2)[1]
        meta = yaml.safe_load(frontmatter)
        assert isinstance(meta, dict), f"{skill}: frontmatter is not a mapping"
        assert meta.get("name"), f"{skill}: frontmatter lacks name"
        assert meta.get("description"), f"{skill}: frontmatter lacks description"
