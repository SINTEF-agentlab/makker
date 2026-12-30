"""``history``: what was said and run before, in this session and the project's others."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from _steps import call, picture, say
from makker.agent.history import make_history_tool, other_sessions, point_to_history
from makker.study import Study
from makker.trace import TraceLog, schema

NOW, BEFORE = "2026-12-27-2110-24a2", "2026-12-26-0900-1940"


@pytest.fixture
def project(tmp_path: Path):
    """A project where a plate was studied yesterday, and today is about its material."""

    def trace(session_id: str) -> TraceLog:
        folder = tmp_path / "sessions" / session_id
        folder.mkdir(parents=True)
        (folder / "title").write_text(f"The plate, {session_id[:10]}\n")
        return TraceLog(folder / "trace.sqlite")

    with trace(BEFORE) as before, trace(NOW) as now:
        yield SimpleNamespace(path=tmp_path, before=before, now=now)


async def ask(project, **given: str) -> str:
    return await make_history_tool(in_(project)).ainvoke(given)


def in_(project) -> SimpleNamespace:
    folder = project.path / "sessions" / NOW
    return SimpleNamespace(state_dir=folder, session_id=NOW, workspace=project.path)


async def test_an_outline_of_this_session_and_a_list_of_the_others(project) -> None:
    asked = say(project.now, "Would copper be cooler?")
    call(project.now, "read_file", {"file_path": "plate.py"}, "k = 205")
    ran = call(project.now, "run_python", {"code": "solve(k=390)"}, "172.3", status="error")
    told = say(project.now, "Copper is a little warmer.", schema.MESSAGE_ASSISTANT)
    say(project.before, "Where should the metal go?")

    assert await ask(project) == (
        f"#{asked} user: Would copper be cooler?\n"
        f"#{ran} run_python (failed): solve(k=390) → 172.3\n"
        f"#{told} agent: Copper is a little warmer.\n\n"
        "Other sessions of this project, the newest first:\n"
        f"{BEFORE} “The plate, 2026-12-26”"
    )


async def test_of_a_long_session_the_outline_keeps_what_was_said(project) -> None:
    asked = say(project.now, "Which alloy keeps the plate coolest?")
    first = call(project.now, "write_file", {"file_path": f"{project.path}/plate.py"}, "Written")
    for k in range(400):
        last = call(project.now, "run_python", {"code": f"solve(k={k})"}, "peak 172.3 " * 9)
    answer = "Copper, by 3 °C:\n\n| alloy | peak |\n|---|---|\n" + "| copper | 172.3 |\n" * 40
    told = say(project.now, answer, schema.MESSAGE_ASSISTANT)
    again = call(project.now, "show", {"path": f"{project.path}/plate.png"}, "Shown")

    assert (await ask(project)).startswith(
        f"#{asked} user: Which alloy keeps the plate coolest?\n"
        f"#{first}-{last} write_file, 400 run_python\n"
        f"#{told} agent: {answer.strip()}\n"
        f"#{again} show\n\n"
    )


async def test_the_outline_names_files_as_in_the_project(project) -> None:
    call(project.now, "write_file", {"file_path": f"{project.path}{os.sep}plate.py"}, "Written")
    assert "write_file: file_path: plate.py → Written" in await ask(project)


async def test_a_session_that_was_never_used_is_not_listed(project) -> None:
    say(project.now, "Would copper be cooler?")
    (project.path / "sessions" / BEFORE / "title").unlink()
    assert "Other sessions" not in await ask(project)
    # One with no title of its own is, once something was said in it.
    say(project.before, "Where should the metal go?")
    assert f"{BEFORE} “untitled”" in await ask(project)


def test_the_prompt_names_the_newest_of_the_other_sessions(project) -> None:
    assert other_sessions(in_(project)) == f"{BEFORE} “The plate, 2026-12-26”"
    for day in range(10, 16):
        folder = project.path / "sessions" / f"2026-12-{day}-0900-1940"
        folder.mkdir()
        (folder / "title").write_text(f"Day {day}\n")
        (folder / "trace.sqlite").touch()
    named = other_sessions(in_(project))
    assert named.startswith(f"{BEFORE} “The plate, 2026-12-26”, 2026-12-15-0900-1940 “Day 15”")
    assert named.endswith("“Day 12” and 2 older")


async def test_the_outline_starts_with_the_study_where_one_was_written(project) -> None:
    say(project.before, "Where should the metal go?")
    study = Study(question="Where should the metal go?", answer="In the middle, 175.5 °C.", upto=1)
    kept = project.path / "sessions" / BEFORE / "study.json"
    kept.write_text(study.model_dump_json(), encoding="utf-8")

    told = await ask(project, session_id=BEFORE)
    assert told.startswith(
        "The study as of step 1:\n\n"
        "**Where should the metal go?** In the middle, 175.5 °C.\n\n#1 user:"
    )
    # And the list of the others tells what came out of it.
    told = await ask(project)
    assert f"{BEFORE} “The plate, 2026-12-26”: In the middle, 175.5 °C. (as of step 1)" in told


async def test_a_search_tells_what_this_session_has_and_what_the_others_have(project) -> None:
    ran = call(project.now, "run_python", {"code": "k = 390\nsolve(k)"}, "copper\npeak 172.3")
    told = say(project.before, "The peak is 175.5 °C with the taper.", schema.MESSAGE_ASSISTANT)
    call(project.before, "run_python", {"code": "print('peak', 175.5)"}, "peak 175.5")

    assert await ask(project, search=r"peak \d+") == (
        f"In this session, 1 step:\n#{ran} run_python\n  → peak 172.3\n\n"
        "In other sessions (`session_id` to look in one):\n"
        f"{BEFORE} “The plate, 2026-12-26”, 1 step:\n  #2 run_python: → peak 175.5"
    )
    # What was said tells more than how it was run.
    assert f"  #{told} agent: The peak is" in await ask(project, search="peak")
    # In the session that is named, and only there.
    assert "In session" in (found := await ask(project, search="peak", session_id="2026-12-26"))
    assert "172.3" not in found


async def test_words_that_stand_nowhere_together_find_the_steps_that_have_most(project) -> None:
    say(project.now, "The plate is of aluminium.")
    say(project.now, "The plate is cooled by a fan.")
    best = say(project.now, "Copper: the plate is warmer.\nNothing on this line.")
    found = await ask(project, search="how warm copper plate (tested")
    assert found.startswith(f"In this session, 1 step:\n#{best} user\n  Copper: the plate")
    assert "Nothing on this line" not in found
    assert await ask(project, search="titanium") == (
        "Nothing in this project's sessions has 'titanium'."
    )


async def test_of_a_long_text_a_search_shows_what_is_around_its_words(project) -> None:
    line = "a" * 500 + " chi2 = 58.1 " + "b" * 500
    call(project.now, "run_python", {"code": "fit()"}, f"start\n{line}\nthe chi2 of it\nend")
    exact = await ask(project, search=r"chi2 = \d+")
    assert " chi2 = 58.1 " in exact and "  → ...aaa" in exact and len(exact) < 400
    # By its words too, and then the line with the rarest of them comes first.
    call(project.now, "run_python", {"code": "chi2(a)"}, "chi2")
    by_words = await ask(project, search="58.1 comes from chi2")
    assert " chi2 = 58.1 " in by_words.splitlines()[2]


async def test_a_pattern_that_would_take_hours_is_looked_for_by_its_words(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("makker.agent.history._PATIENCE", 0.2)
    ran = call(project.now, "run_python", {"code": "run()"}, "ab" * 50_000 + " The plate melts")
    began = time.monotonic()
    found = await ask(project, search="(a|b)*.*(a|b)*.*melts.*(a|b)*zzz")
    assert time.monotonic() - began < 5
    assert f"#{ran} run_python" in found and "The plate melts" in found


async def test_a_session_that_cannot_be_read_hides_no_other(project) -> None:
    broken = project.path / "sessions" / "2026-12-25-0900-dead"
    broken.mkdir()
    (broken / "trace.sqlite").write_bytes(b"")
    told = say(project.now, "The plate is hot.")
    assert f"#{told} user" in await ask(project, search="plate")


async def test_steps_are_read_in_full_by_their_numbers(project) -> None:
    ran = call(project.now, "run_python", {"code": "a = 1\nb = 2"}, "first\nsecond")
    picture(project.now, ran, "artifacts/a.png", "The taper")
    after = say(project.now, "Thanks")

    told = await ask(project, steps=f"#{ran}-{ran + 1}")
    assert "a = 1\nb = 2\n→ first\nsecond\n[picture artifacts/a.png: The taper]" in told
    assert "Thanks" not in told
    assert "Thanks" in await ask(project, steps=f"{ran}, {after}")
    # One is given whole, however long it is, and of several long ones the start and the end.
    long = call(project.now, "run_python", {"code": "table()"}, "row " * 12_000 + "last")
    assert (await ask(project, steps=f"{long}")).count("row ") == 12_000
    several = await ask(project, steps=f"{long}, {ran}, {after}")
    assert "last" in several and len(several) < 20_000
    assert await ask(project, steps="99") == (
        f"ERROR: this session has no step 99; the last one is {long}."
    )


async def test_a_session_that_is_not_there_is_answered_with_those_that_are(project) -> None:
    told = await ask(project, session_id="2024")
    assert told.startswith("ERROR: there is no session 2024.") and BEFORE in told


def test_a_compacted_conversation_points_to_history() -> None:
    """deepagents names the file it saved the messages to. A failure here means that its
    words changed: match them anew in ``agent/history.py``."""
    from deepagents.middleware.summarization import SummarizationMiddleware

    point_to_history()
    point_to_history()  # each agent build calls it
    build = SummarizationMiddleware._build_new_messages_with_path
    (message,) = build(None, "They found a taper.", "/state/conversation_history/a.md")
    assert "All of it is still there to look up with `history`." in message.content
    assert "conversation_history" not in message.content
    assert "They found a taper." in message.content
    (unsaved,) = build(None, "They found a taper.", None)
    assert "They found a taper." in unsaved.content
