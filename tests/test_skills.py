"""User skills: where they come from, how they parse, and how a session picks them up."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver

from makker.agent import skills as skills_mod
from makker.agent.builder import build_agent, build_backend
from makker.agent.skills import (
    SkillInstallError,
    install_skills,
    project_skills_dir,
    scan_skills,
    set_skill_enabled,
    skill_index,
    skill_sources,
    user_skills_dir,
    winning_skills,
)
from makker.agent.skills_middleware import MakkerSkillsMiddleware
from makker.agent.turns import TurnRunner
from makker.interfaces.cli.main import main
from makker.lab.fakes import FakeJulia, ScriptedChatModel, make_fake_plugin, scripted_final
from makker.paths import SHARED_SKILLS_DIR
from makker.session import Session
from makker.trace.messages import content_to_str
from makker.user_config import load_user_config


def _skill(root: Path, folder: str, body: str | bytes) -> Path:
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(body, bytes):
        path.write_bytes(body)
    else:
        path.write_text(body, encoding="utf-8")
    return path


def _good(name: str, description: str = "Does a thing. Use when asked.") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n# {name}\n"


def test_sources_run_from_bundled_to_project(tmp_path: Path) -> None:
    plugin = make_fake_plugin(tmp_path)
    ext = (str(tmp_path / "ext"), "Ext")

    sources = skill_sources(plugins=[*plugin.skill_dirs, ext], workspace=tmp_path / "ws")

    assert sources == [
        (str(SHARED_SKILLS_DIR), "Built-in"),
        *plugin.skill_dirs,
        ext,
        (str(skills_mod.agents_skills_home()), "Agents"),
        (str(user_skills_dir()), "User"),
        (str(tmp_path / "ws" / ".agents" / "skills"), "Project"),
    ]
    assert skill_sources(plugins=[*plugin.skill_dirs, ext], user_skills=False) == sources[:3]


def test_parsing_matches_deepagents(tmp_path: Path) -> None:
    """Every case the loader can meet: our index lists exactly what the agent gets."""
    first, second = tmp_path / "first", tmp_path / "second"
    _skill(first, "good", _good("good"))
    _skill(first, "folder-a", _good("other-name"))
    _skill(first, "upper", _good("Upper"))
    _skill(first, "no-frontmatter", "# Just a body\n")
    _skill(first, "bad-yaml", "---\nname: bad-yaml\ndescription: Use when: x\n---\n")
    _skill(first, "quoted", '---\nname: quoted\ndescription: "Use when: x"\n---\n')
    _skill(first, "no-such-day", _good("no-such-day", "x\nmade: 2026-13-45"))
    _skill(first, "not-mapping", "---\n- a\n- b\n---\n")
    _skill(first, "no-description", "---\nname: no-description\n---\n")
    _skill(first, "long", _good("long", "x" * 1100))
    _skill(first, "crlf", "---\r\nname: crlf\r\ndescription: Windows lines\r\n---\r\n")
    _skill(first, "latin1", b"---\nname: latin1\ndescription: caf\xe9\n---\n")
    (first / "not-a-skill").mkdir()
    _skill(first, "shadowed", _good("shadowed", "first"))
    _skill(second, "shadowed", _good("shadowed", "second"))
    sources = [(str(first), "First"), (str(second), "Second")]

    middleware = MakkerSkillsMiddleware(backend=build_backend(workspace=tmp_path), sources=sources)
    loaded = middleware.before_agent({}, None, None)["skills_metadata"]
    ours = winning_skills(scan_skills(sources))

    assert [(s["name"], s["description"]) for s in loaded] == [
        (s.name, s.description) for s in ours
    ]
    assert {s.name for s in ours} == {
        "good",
        "other-name",
        "Upper",
        "quoted",
        "no-such-day",
        "long",
        "crlf",
        "shadowed",
    }
    by_name = {s.name: s for s in scan_skills(sources) if s.error is None}
    assert by_name["other-name"].problems == ("the name doesn't match its folder ('folder-a')",)
    assert "lowercase" in by_name["Upper"].problems[0]
    assert len(by_name["long"].description) == 1024
    errors = {s.path.parent.name: s.error for s in scan_skills(sources) if s.error}
    assert set(errors) == {"no-frontmatter", "bad-yaml", "not-mapping", "no-description", "latin1"}
    assert "quoting" in errors["bad-yaml"]


def test_loader_drops_turned_off_skills_and_quietly_skips_missing_folders(
    tmp_path: Path, caplog
) -> None:
    present = tmp_path / "present"
    _skill(present, "keep", _good("keep"))
    _skill(present, "drop", _good("drop"))
    _skill(present, "broken", "# no frontmatter\n")
    sources = [(str(present), "Present"), (str(tmp_path / "missing"), "Missing")]
    set_skill_enabled("drop", False)

    middleware = MakkerSkillsMiddleware(backend=build_backend(workspace=tmp_path), sources=sources)
    update = middleware.before_agent({}, None, None)

    assert [s["name"] for s in update["skills_metadata"]] == ["keep"]
    assert update["skills_load_errors"] == []
    # Nothing on the terminal every message: `makker skills` reports the broken one.
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert "drop" not in {s.name for s in skill_index()}


class _RecordingModel(ScriptedChatModel):
    """Keeps the system prompt of every request it answers."""

    def _generate(self, messages, *args: Any, **kwargs: Any):
        # As text: a list of content blocks would repr its backslashes doubled.
        _seen.append(content_to_str(messages[0].content))
        _conversations.append([content_to_str(m.content) for m in messages[1:]])
        return super()._generate(messages, *args, **kwargs)


_seen: list[str] = []
_conversations: list[list[str]] = []


async def test_a_session_uses_a_skill_from_the_message_after_it_is_added(tmp_path: Path) -> None:
    _seen.clear()
    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    model = _RecordingModel(responses=[scripted_final(str(i)) for i in range(3)])
    agent, _ = build_agent(session, model=model, checkpointer=MemorySaver())
    runner = TurnRunner(agent, thread_id=session.session_id)

    await runner.run_prompt("one")
    _skill(user_skills_dir(), "fresh-skill", _good("fresh-skill"))
    await runner.run_prompt("two")
    set_skill_enabled("fresh-skill", False)
    await runner.run_prompt("three")

    assert len(_seen) == 3
    assert "fresh-skill" not in _seen[0]
    assert "fresh-skill" in _seen[1]
    # The subclass took the stock middleware's slot instead of running beside it.
    assert _seen[1].count("## Skills") == 1 and "## Skills System" not in _seen[1]
    assert "fresh-skill" not in _seen[2]
    # The user's folders are named to the agent, which writes new skills there,
    # but one that doesn't exist yet raises no loading warning.
    assert str(user_skills_dir()) in _seen[0]
    assert "Cannot load skills" not in _seen[0]
    session.finalize()


async def test_slash_name_pins_a_skill_even_one_the_model_is_not_offered(tmp_path: Path) -> None:
    _seen.clear()
    _conversations.clear()
    _skill(user_skills_dir(), "house-style", _good("house-style") + "Use SI units.\n")
    _skill(
        user_skills_dir(),
        "release-notes",
        "---\nname: release-notes\ndescription: Draft release notes.\n"
        "disable-model-invocation: true\n---\nList user-facing changes only.\n",
    )
    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    model = _RecordingModel(responses=[scripted_final(str(i)) for i in range(3)])
    agent, _ = build_agent(session, model=model, checkpointer=MemorySaver())
    runner = TurnRunner(agent, thread_id=session.session_id)

    await runner.run_prompt("plain question")
    await runner.run_prompt("/house-style /release-notes write them up")
    await runner.run_prompt("/tmp/data.csv is empty")

    # Offered to the model: house-style, not the user-only release-notes.
    assert "house-style" in _seen[0] and "release-notes" not in _seen[0]
    assert not any("Use SI units." in m for m in _conversations[0])
    pinned = _conversations[1]
    assert any("Use SI units." in m for m in pinned)
    assert any("List user-facing changes only." in m for m in pinned)
    assert "/house-style /release-notes write them up" in pinned
    # A path is not a skill: nothing new is pinned.
    assert sum("Use SI units." in m for m in _conversations[2]) == 1
    session.finalize()


async def test_evals_leave_the_users_skills_out(tmp_path: Path) -> None:
    _seen.clear()
    _skill(user_skills_dir(), "mine", _good("mine"))
    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    session.user_skills = False
    agent, _ = build_agent(session, model=_RecordingModel(responses=[scripted_final("ok")]))

    await TurnRunner(agent, thread_id=session.session_id).run_prompt("hi")

    assert "mine" not in _seen[0]
    assert str(user_skills_dir()) not in _seen[0]
    session.finalize()


def test_install_takes_a_folder_a_zip_or_a_lone_skill_file(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _skill(src, "from-folder", _good("from-folder"))
    (src / "from-folder" / "scripts").mkdir()
    (src / "from-folder" / "scripts" / "run.py").write_text("print(1)\n")
    lone = _skill(src / "lone", "anything", _good("lone-file"))
    archive = tmp_path / "skill.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("zipped/SKILL.md", _good("zipped"))
    dest = tmp_path / "dest"

    install_skills(src / "from-folder", dest)
    install_skills(lone, dest)
    install_skills(archive, dest)

    assert (dest / "from-folder" / "scripts" / "run.py").is_file()
    assert sorted(p.name for p in dest.iterdir()) == ["from-folder", "lone-file", "zipped"]
    with pytest.raises(SkillInstallError, match="already in"):
        install_skills(src / "from-folder", dest)


def test_an_install_that_fails_half_way_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair, dest = tmp_path / "pair", tmp_path / "skills"
    for name in ("one", "two"):
        _skill(pair, name, _good(name))
    copy = skills_mod.shutil.copytree

    def full_disk(source: Path, to: Path, **kwargs: Any) -> Any:
        copy(source, to, **kwargs)
        if source.name == "two":
            raise OSError("no space left")

    monkeypatch.setattr(skills_mod.shutil, "copytree", full_disk)
    with pytest.raises(SkillInstallError, match="no space left"):
        install_skills(pair, dest)
    assert list(dest.iterdir()) == []
    monkeypatch.undo()
    assert [skill.name for skill in install_skills(pair, dest)] == ["one", "two"]


def test_install_refuses_two_skills_of_one_name_before_copying_any(tmp_path: Path) -> None:
    archive = tmp_path / "two.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a/SKILL.md", _good("fit"))
        zf.writestr("b/SKILL.md", _good("fit"))
    dest = tmp_path / "dest"

    with pytest.raises(SkillInstallError, match="more than one skill here is named 'fit'"):
        install_skills(archive, dest)
    assert not dest.exists()


def test_a_session_started_in_the_home_folder_lists_shared_skills_once(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(skills_mod, "agents_skills_home", lambda: home / ".agents" / "skills")

    labels = [label for _, label in skill_sources(workspace=home)]

    assert labels == ["Built-in", "Agents", "User"]


def test_a_config_that_does_not_parse_turns_no_skill_off(tmp_path: Path) -> None:
    from makker.paths import user_config_path

    user_config_path().write_text("disabled_skills = [unterminated\n", encoding="utf-8")

    assert skills_mod.disabled_skills() == frozenset()


def test_install_refuses_what_would_not_load_or_would_escape(tmp_path: Path) -> None:
    broken = tmp_path / "broken"
    _skill(broken, "x", "---\nname: x\n---\n")
    bad_name = tmp_path / "bad-name"
    _skill(bad_name, "x", _good("../escape"))
    escape = tmp_path / "escape.zip"
    with zipfile.ZipFile(escape, "w") as zf:
        zf.writestr("../evil/SKILL.md", _good("evil"))
    dest = tmp_path / "dest"

    with pytest.raises(SkillInstallError, match="no description"):
        install_skills(broken / "x", dest)
    with pytest.raises(SkillInstallError, match="lowercase"):
        install_skills(bad_name / "x", dest)
    with pytest.raises(SkillInstallError, match="unsafe path"):
        install_skills(escape, dest)
    assert not dest.exists()
    assert not (tmp_path / "evil").exists()


def _cli(tmp_path: Path, *args: str) -> int:
    return main(
        ["skills", *args, "--workspace", str(tmp_path), "--state-home", str(tmp_path / "state")]
    )


def test_cli_lists_the_guides_of_every_plugin_of_the_project(tmp_path: Path, capsys) -> None:
    config = tmp_path / ".makker" / "config.toml"
    config.parent.mkdir()
    config.write_text('plugins = ["opm"]\n', encoding="utf-8")

    assert _cli(tmp_path, "list") == 0
    listing = capsys.readouterr().out
    assert "OPM Flow  " in listing and "opm-flow-running" in listing


def test_cli_adds_lists_turns_off_and_removes(tmp_path: Path, capsys) -> None:
    src = tmp_path / "src"
    _skill(src, "calibrate", _good("calibrate", "History-match a model."))
    _skill(src, "plotting-basics", _good("plotting-basics", "My plotting rules."))
    _skill(src, "team", _good("team", "Our conventions."))

    assert _cli(tmp_path, "add", str(src / "calibrate")) == 0
    assert _cli(tmp_path, "add", str(src / "plotting-basics")) == 0
    assert _cli(tmp_path, "add", str(src / "team"), "--project") == 0
    assert (project_skills_dir(tmp_path) / "team" / "SKILL.md").is_file()
    assert _cli(tmp_path, "disable", "team") == 0
    assert load_user_config().disabled_skills == ("team",)
    capsys.readouterr()

    assert _cli(tmp_path, "list") == 0
    listing = capsys.readouterr().out
    assert "calibrate" in listing and "History-match a model." in listing
    assert "[replaced by the User one]" in listing
    assert "[replaces the Built-in one]" in listing
    assert "team" in listing and "[off]" in listing

    assert _cli(tmp_path, "enable", "team") == 0
    assert load_user_config().disabled_skills == ()
    assert _cli(tmp_path, "remove", "calibrate") == 0
    assert not (user_skills_dir() / "calibrate").exists()
    capsys.readouterr()
    assert _cli(tmp_path, "remove", "ensembles") == 1
    assert "skills disable ensembles" in capsys.readouterr().err
    assert _cli(tmp_path, "disable", "no-such-skill") == 1


def test_another_agent_is_offered_the_users_skills_but_not_user_only_ones(tmp_path: Path) -> None:
    from makker.agent.prompts import assemble_mcp_instructions

    _skill(user_skills_dir(), "house-style", _good("house-style"))
    _skill(
        user_skills_dir(),
        "release-notes",
        "---\nname: release-notes\ndescription: Draft notes.\n"
        "disable-model-invocation: true\n---\n",
    )

    text = assemble_mcp_instructions(workspace=tmp_path, layers=[make_fake_plugin(tmp_path)])

    assert "- house-style:" in text
    assert "release-notes" not in text
