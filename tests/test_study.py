"""The study a session is (``makker.study``): written from its trace by one call to the
session's model, brought up to date with what came since, and told to a front end."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from pydantic import Field

from _host import scripted_host
from _steps import call, end, picture, say
from makker import study
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.lab.fakes import (
    FakeJulia,
    echo_agent,
    scripted_final,
)
from makker.session import Session
from makker.session_host import SessionHost
from makker.study import Study
from makker.trace import TraceLog, schema
from makker.trace.steps import AGENT, MAKKER, SUBAGENT, USER, cut, steps_of


class Model(GenericFakeChatModel):
    """Answers with the replies it is given, and keeps what it was asked."""

    asked: list[list[Any]] = Field(default_factory=list)

    def _stream(self, messages, *args, **kwargs):
        self.asked.append([str(m.content) for m in messages])
        yield from super()._stream(messages, *args, **kwargs)


@pytest.fixture
def model(monkeypatch):
    """Have the session's model answer with ``replies``, one for each time it is asked."""

    def of(*replies: Any) -> Model:
        said = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        made = Model(messages=iter([AIMessage(content=text) for text in said]))
        monkeypatch.setattr("makker.agent.builder.chat_model", lambda model_id: made)
        return made

    return of


@pytest.fixture
def trace(tmp_path):
    with TraceLog(tmp_path / "trace.sqlite") as log:
        yield log


def write(state_dir: Path, **kwargs: Any) -> Study:
    return asyncio.run(study.write(state_dir, "fake:model", **kwargs))


def worked(log: TraceLog) -> int:
    """A question and what came of it, as the trace has them; the number of the last."""
    say(log, "Where should the metal go?")
    return say(log, "In the middle.", schema.MESSAGE_ASSISTANT)


PLATE = {
    "question": "Where should the metal go?",
    "answer": "In the middle.",
    "parts": [
        {
            "id": "1",
            "question": "Which layout is coolest?",
            "from": None,
            "measures": [{"name": "Peak", "unit": "°C", "better": "lower"}],
            "tries": [
                {
                    "id": "a",
                    "name": "Even",
                    "values": {"Peak": 185.1},
                    "outcome": "dropped",
                    "why": "Hot",
                },
                {
                    "id": "b",
                    "name": "Taper",
                    "from": "a",
                    "values": {"Peak": 175.5},
                    "outcome": "kept",
                    "steps": [1],
                },
            ],
            "answer": "The taper.",
        }
    ],
    "assumptions": [{"id": "A1", "what": "Conductivity 205 W/m·K", "by": "agent"}],
    "open": [
        {"question": "Does radiation matter?", "by": "agent"},
        {"question": "How much air does the fan give?", "by": "user"},
    ],
}

# --- the steps of a session ---------------------------------------------------


def test_a_step_is_a_message_or_a_call_with_its_result_and_pictures(trace):
    asked = say(trace, "Cool the chip")
    ran = call(trace, "run_python", {"code": "solve()", "description": "Try a taper"}, "175.5")
    shot = picture(trace, ran, "artifacts/a.png", "The taper")
    picture(trace, ran, "artifacts/data.csv")
    broke = call(trace, "run_python", {"code": "1/0"}, "ERROR: no", status="error")
    said = say(trace, "Taper it.", schema.MESSAGE_ASSISTANT)

    steps = {step.id: step for step in steps_of(trace.iter_events())}

    assert list(steps) == [asked, ran, broke, said]
    assert [steps[n].kind for n in steps] == [USER, "run_python", "run_python", AGENT]
    # What a call is for comes before its code.
    assert steps[ran].said == "Try a taper\nsolve()"
    assert steps[ran].result == "175.5"
    assert [(s.id, s.path, s.caption) for s in steps[ran].pictures] == [
        (shot, "artifacts/a.png", "The taper")
    ]
    assert steps[broke].failed and not steps[ran].failed


def test_what_a_subagent_did_is_its_steps(trace):
    task = call(trace, "task", {"description": "Look it up"}, None)
    of = trace.iter_events()[-1].payload["id"]
    trace.append(
        schema.SUBAGENT,
        {"task": of, "kind": schema.MESSAGE_ASSISTANT, "payload": {"content": "Found."}},
    )
    (whole, found) = steps_of(trace.iter_events())
    assert whole.id == task and whole.task is None
    assert (found.kind, found.said, found.task) == (SUBAGENT, "Found.", of)


def test_what_makker_told_the_agent_is_not_said_by_the_user(trace):
    trace.append(schema.MESSAGE_USER, {"content": "[harness] Job 1 is done", "note": True})
    (step,) = steps_of(trace.iter_events())
    assert step.kind == MAKKER
    assert study.digest([step]) == f"#{step.id} makker: [harness] Job 1 is done"


def test_a_long_text_loses_its_middle():
    assert cut("short", 10) == "short"
    text = cut("a" * 50 + "b" * 50, 20)
    assert text == "a" * 8 + " […] " + "b" * 12


def test_the_digest_of_a_long_session_fits(trace):
    say(trace, "Go")
    call(trace, "read_file", {"file_path": "secret.txt"}, "looked at")
    for n in range(60):
        call(trace, "run_python", {"code": f"step({n})" + "x" * 900}, "y" * 5000)
    steps = steps_of(trace.iter_events())
    text = study.digest(steps, 30_000)
    assert len(text) < 31_000
    # Every step is told of, and of what was looked up only that it was.
    assert all(f"#{step.id} {step.kind}" in text for step in steps)
    assert "secret.txt" not in text


# --- writing it ---------------------------------------------------------------


def test_it_is_written_from_the_trace_and_kept(trace, tmp_path, model):
    asked = model(PLATE)
    say(trace, "Where should the metal go?")
    call(trace, "run_python", {"code": "solve()"}, "175.5")

    written = write(tmp_path)

    assert "Where should the metal go?" in asked.asked[0][1]
    assert "175.5" in asked.asked[0][1]
    assert written.answer == "In the middle."
    assert [t.outcome for t in written.parts[0].tries] == ["dropped", "kept"]
    assert written.parts[0].tries[1].grew_from == "a"
    assert written.upto == trace.max_id()
    assert study.load(tmp_path) == written


def test_later_it_is_asked_only_about_what_came_since(trace, tmp_path, model):
    asked = model(
        PLATE,
        {
            "answer": "In the middle, also without the fan.",
            "parts": [
                {"id": "1", "tries": [{"id": "b", "why": "Coolest"}]},
                {
                    "id": "2",
                    "question": "And without the fan?",
                    "tries": [{"id": "c", "name": "Off"}],
                },
            ],
            "gone": ["A1"],
        },
    )
    worked(trace)
    first = write(tmp_path)
    say(trace, "And without the fan?")
    assert write(tmp_path) == first
    say(trace, "The same.", schema.MESSAGE_ASSISTANT)

    now = write(tmp_path)

    since = asked.asked[1][1].split("Bring it up to date")[1]
    assert "And without the fan?" in since and "The same." in since
    assert "Where should the metal go?" not in since
    assert now.question == PLATE["question"]
    assert now.answer == "In the middle, also without the fan."
    # A changed try keeps what was not said again, and its place.
    assert [(t.id, t.name, t.why) for t in now.parts[0].tries] == [
        ("a", "Even", "Hot"),
        ("b", "Taper", "Coolest"),
    ]
    assert [part.id for part in now.parts] == ["1", "2"]
    assert now.assumptions == [] and now.model_dump()["open"] == PLATE["open"]

    # Nothing new: nobody is asked.
    assert write(tmp_path) == now
    assert len(asked.asked) == 2


def test_a_question_is_read_with_what_was_done_about_it(trace, tmp_path, model):
    asked = model(PLATE)
    say(trace, "Where should the metal go?")
    assert study.shown(tmp_path) == (None, False)
    write(tmp_path)
    assert not asked.asked

    call(trace, "run_python", {"code": "solve()"}, None)
    assert study.shown(tmp_path) == (None, True)
    write(tmp_path)
    assert "Where should the metal go?" in asked.asked[0][1]


def test_written_anew_it_starts_from_the_whole_session(trace, tmp_path, model):
    asked = model(PLATE, {**PLATE, "assumptions": []})
    worked(trace)
    write(tmp_path)
    assert write(tmp_path, anew=True).assumptions == []
    assert "The record so far" not in asked.asked[1][1]


def test_an_update_that_changes_what_is_measured_keeps_each_number_with_its_measure():
    part = {
        **PLATE["parts"][0],
        "measures": [{"name": "Peak", "unit": "°C"}, {"name": "Mass", "unit": "g"}],
        "tries": [{"id": "a", "name": "Even", "values": {"Peak": 185.1, "Mass": 15}}],
    }
    old = Study.model_validate({**PLATE, "parts": [part]})

    def after(measured: Any, **values: float) -> tuple[list[str], list[list[float | None]]]:
        new = {"id": "b", "name": "Taper", "values": values}
        changed = {"id": "1", "measures": measured, "tries": [new]}
        (now,) = study.told(study.merged(old, {"parts": [changed]}), [])["parts"]
        return [m["name"] for m in now["measures"]], [item["values"] for item in now["tries"]]

    peak, mass, cost = ({"name": name} for name in ("Peak", "Mass", "Cost"))
    assert after([mass, peak], Peak=175.5, Mass=15) == (
        ["Mass", "Peak"],
        [[15, 185.1], [15, 175.5]],
    )
    # What the update does not name is measured all the same.
    assert after(None, Peak=175.5) == (["Peak", "Mass"], [[185.1, 15], [175.5, None]])
    assert after(cost, Cost=3) == (["Cost", "Peak", "Mass"], [[None, 185.1, 15], [3, None, None]])


def test_an_update_may_give_one_thing_where_several_could_be():
    old = Study.model_validate(PLATE)
    (one,) = PLATE["assumptions"]
    now = study.merged(old, {"gone": "1", "assumptions": {**one, "effect": "9 °C"}, "parts": None})
    assert now.parts == [] and [a.effect for a in now.assumptions] == ["9 °C"]
    with pytest.raises(ValueError, match="not an object"):
        study.merged(old, {"parts": ["the fan"]})


def test_the_assumption_that_changes_the_answer_most_stands_first():
    three = [{"id": name, "what": f"The {name}"} for name in ("A1", "A2", "A3")]
    old = study.merged(Study(), {**PLATE, "assumptions": three, "order": ["A2", "A3", "A1"]})
    assert [a.id for a in old.assumptions] == ["A2", "A3", "A1"]

    def after(**new: Any) -> list[str]:
        return [a.id for a in study.merged(old, new).assumptions]

    found = {"id": "A4", "what": "All of it goes into one quarter"}
    assert after(assumptions=[found]) == ["A2", "A3", "A1", "A4"]
    assert after(assumptions=[found], order=["A4", "A1", "A9"]) == ["A4", "A1", "A2", "A3"]
    with pytest.raises(ValueError, match="id"):
        after(assumptions=[{"what": "Without a name"}], order=["A1"])


def test_what_is_said_while_it_is_written_is_told_of_later(trace, tmp_path, model):
    model(PLATE)
    said = worked(trace)
    later: list[int] = []

    def drafted(_draft: Study) -> None:
        later.append(worked(trace))

    with pytest.MonkeyPatch.context() as patch:
        clock = iter(range(10_000))
        patch.setattr("makker.study.time.monotonic", lambda: next(clock))
        assert write(tmp_path, drafted=drafted).upto == said
    assert later and study.shown(tmp_path)[1]


def test_a_call_is_told_of_again_once_it_has_its_result(trace, tmp_path, model):
    asked = model(PLATE, {})
    say(trace, "Go")
    waiting = call(trace, "run_python", {"code": "long()"}, None)
    say(trace, "Is it done?")
    write(tmp_path)
    assert not study.shown(tmp_path)[1]  # nothing new while it runs

    end(trace, waiting, "175.5")
    assert study.shown(tmp_path)[1]
    write(tmp_path)
    since = asked.asked[1][1].split("Bring it up to date")[1]
    assert "long()" in since and "175.5" in since and "Is it done?" not in since


def test_a_reply_that_is_no_study_is_asked_for_again_once(trace, tmp_path, model, monkeypatch):
    worked(trace)
    # Also where what came first was shown while it was written.
    clock = iter(range(10_000))
    with monkeypatch.context() as patch:
        patch.setattr("makker.study.time.monotonic", lambda: next(clock))
        asked = model(json.dumps(PLATE).replace('"assumptions": [', '"assumptions": ]'), PLATE)
        assert write(tmp_path, anew=True, drafted=lambda _draft: None).answer == "In the middle."
        assert len(asked.asked) == 2

    asked = model("I would rather not.", f"Here it is:\n```json\n{json.dumps(PLATE)}\n```")
    assert write(tmp_path, anew=True).answer == "In the middle."
    assert len(asked.asked) == 2

    model("No.", "No.")
    with pytest.raises(ValueError, match="no study"):
        write(tmp_path, anew=True)
    # The one that was there still is.
    assert study.load(tmp_path).answer == "In the middle."


def test_a_reply_that_names_no_step_at_all_is_asked_for_again_once(trace, tmp_path, model):
    worked(trace)
    bare = json.loads(json.dumps(PLATE).replace('"steps": [1]', '"steps": []'))
    asked = model(bare, PLATE)
    assert write(tmp_path).parts[0].tries[1].steps == [1]
    assert '"steps" are missing' in asked.asked[1][-1]

    model(bare, bare)
    assert write(tmp_path, anew=True).answer == "In the middle."


def test_what_a_model_gets_slightly_wrong_is_read_all_the_same():
    read = study.merged(
        Study(),
        {
            "question": None,
            "parts": [
                {
                    "id": 1,
                    "question": "Q",
                    "measures": [{"name": name} for name in "wxyz"],
                    "tries": [
                        {
                            "id": "a",
                            "name": "A",
                            "values": {"w": "12", "x": "n/a", "y": "nan", "z": 1e999},
                            "steps": "#3, 5",
                            "picture": "#7",
                        }
                    ],
                }
            ],
            "surprise": True,
        },
    )
    tried = read.parts[0].tries[0]
    assert (tried.values, tried.steps, tried.picture) == ({"w": 12}, [3, 5], 7)
    assert (read.question, read.parts[0].id) == ("", "1")

    # One thing where several could be, a word that is not one of those asked for, and none.
    small = {"id": 2, "name": "B", "from": 1, "values": 3, "outcome": "Kept"}
    part = {"id": 1, "question": "Q", "measures": {"name": "Peak", "better": "neither"}}
    assumed = [{"id": n, "what": "W", "by": by} for n, by in enumerate(("Default", "both", None))]
    read = study.merged(
        Study(),
        {
            "parts": [{**part, "tries": small}, {**part, "id": 3, "from": 2, "measures": None}],
            "assumptions": assumed,
            "open": "Does radiation matter?",
        },
    )
    (tried,), measures = read.parts[0].tries, read.parts[0].measures
    assert (tried.values, tried.outcome, tried.grew_from) == ({"Peak": 3}, "kept", "1")
    assert measures[0].better is None and read.parts[1].grew_from == "2"
    assert [a.by for a in read.assumptions] == ["default", "agent", "agent"]
    assert read.open[0].question == "Does radiation matter?"

    # The numbers of a try as a list, in the order of what is measured.
    listed = {"id": "a", "name": "A", "values": [None, 185]}
    part["measures"] = [{"name": "Mass"}, {"name": "Peak"}]
    read = study.merged(Study(), {"parts": [{**part, "tries": [listed]}]})
    assert read.parts[0].tries[0].values == {"Peak": 185}

    # One question given twice.
    twice = [{"id": "1", "question": "Q", "tries": [{"id": "a", "name": "A"}]}] * 2
    assert len(study.merged(Study(), {"parts": twice}).parts) == 1


def test_half_a_character_does_not_make_it_unreadable(trace, tmp_path, model):
    say(trace, "It is hot \ud83d", schema.MESSAGE_ASSISTANT)
    asked = model({**PLATE, "answer": "In the middle \ud83d"})
    write(tmp_path)
    assert study.load(tmp_path).answer == "In the middle ?"
    assert asked.asked[0][1].endswith("It is hot ?")


def test_it_can_be_seen_while_it_is_written(trace, tmp_path, model, monkeypatch):
    worked(trace)
    clock = iter(range(10_000))
    monkeypatch.setattr("makker.study.time.monotonic", lambda: next(clock))
    model(PLATE)
    drafts: list[Study] = []
    write(tmp_path, drafted=drafts.append)
    tried = [sum(len(part.tries) for part in draft.parts) for draft in drafts]
    assert tried == sorted(tried) and {0, 1, 2} <= set(tried)


# --- telling it ---------------------------------------------------------------


def test_a_front_end_is_told_of_the_steps_and_pictures_it_names(trace, tmp_path, model):
    say(trace, "Go")
    ran = call(trace, "run_python", {"code": "solve()"}, "175.5")
    shot = picture(trace, ran, "artifacts/a.png", "The taper")
    kept = {**PLATE["parts"][0]["tries"][1], "steps": [ran, 999], "picture": shot}
    lost = {**PLATE["parts"][0]["tries"][0], "picture": 999, "values": {"Peak": 185}}
    measures = [{"name": "Unused"}, {"name": "Peak", "unit": "°C"}, {"name": "Mass"}]
    model(
        {
            **PLATE,
            "parts": [
                {"id": "1", "question": "Q", "measures": measures, "tries": [lost, kept]},
                {"id": "2", "question": "R", "tries": [{**kept, "id": "c"}]},
            ],
        }
    )

    assert study.shown(tmp_path) == (None, True)
    write(tmp_path)
    record, behind = study.shown(tmp_path)

    assert not behind
    # The measures there are numbers for, and those as they are to be read.
    part, after = record["parts"]
    lost, kept = part["tries"]
    assert [measure["name"] for measure in part["measures"]] == ["Peak"]
    assert (lost["values"], lost["numbers"], kept["numbers"]) == ([185], ["185.0"], ["175.5"])
    # What is not in the trace is left out.
    assert (lost["picture"], kept["picture"], kept["steps"]) == (None, shot, [ran])
    assert record["steps"][ran]["kind"] == "run_python"
    assert record["pictures"] == {shot: {"path": "artifacts/a.png", "title": "The taper"}}
    # A picture stands under the first question it is of.
    assert (part["pictures"], after["pictures"]) == ([shot], [])

    say(trace, "Thanks", schema.MESSAGE_ASSISTANT)
    assert study.shown(tmp_path)[1]
    # One that is being written is shown in its place.
    assert study.shown(tmp_path, Study(question="Half"))[0]["question"] == "Half"


@pytest.mark.parametrize(
    ("reply", "without", "written"),
    [
        ("All of it is in [the study](#study).", None, True),
        ("All of it: /study.", None, True),
        ("The files are in ~/study and /data/study/a.csv.", None, False),
        ("All of it is in [the study](#study).", "a person", False),
        ("All of it is in [the study](#study).", "a hosted model", False),
    ],
)
async def test_a_reply_that_sends_the_user_to_it_has_it_written(
    session, monkeypatch, reply, without, written
):
    begun = []

    async def write_study(self, anew: bool) -> Study:
        begun.append(anew)
        raise ValueError("no study")  # which nobody hears of, unless they look

    monkeypatch.setattr(SessionHost, "_write_study", write_study)
    host = scripted_host(
        session,
        scripted_final(reply),
        attended=without != "a person",
        model="ollama:qwen" if without == "a hosted model" else "openai:gpt-6",
    )
    await host.drive_turn(lambda: host.runner.run_prompt("Where is it all?"))
    await asyncio.sleep(0)
    assert begun == [False] * written


def test_the_server_tells_it_and_has_it_written(tmp_path, model, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    async def host_factory(*, session_id, **_: Any) -> SessionHost:
        session = Session.create(julia=FakeJulia(), session_id=session_id, state_root=tmp_path)
        return SessionHost(session=session, agent=echo_agent())

    manager = SessionManager(host_factory=host_factory)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        log = TraceLog(tmp_path / "sessions" / sid / "trace.sqlite")
        nothing = {
            "study": None,
            "behind": False,
            "writing": False,
            "problem": None,
            "local": False,
        }

        def told() -> dict:
            return client.get(f"/sessions/{sid}/study").json()

        def written(how: str = "") -> dict:
            """What is told once a writing has ended. The request for it does not wait."""
            assert client.post(f"/sessions/{sid}/study{how}").json()["writing"]
            until = time.monotonic() + 10
            while (now := told())["writing"]:
                assert time.monotonic() < until
                time.sleep(0.01)
            return now

        def page():
            return client.get(f"/sessions/{sid}/study/page")

        assert told() == nothing and page().status_code == 404

        say(log, "Where should the metal go?")
        ran = call(log, "run_python", {"code": "solve()"}, "175.5")
        shot = picture(log, ran, "artifacts/a.png", "The taper")
        assert told() == {**nothing, "behind": True}

        kept = {**PLATE["parts"][0]["tries"][1], "steps": [ran], "picture": shot}
        model({**PLATE, "parts": [{**PLATE["parts"][0], "tries": [kept]}]}, "No.", "No.")
        now = written()
        assert not now["behind"] and now["problem"] is None
        assert now["study"]["pictures"] == {
            str(shot): {"url": f"/sessions/{sid}/artifacts/a.png", "title": "The taper"}
        }
        assert page().headers["Content-Disposition"] == "attachment"
        assert f'<a href="#step-{ran}">' in page().text

        # One that cannot be written says why, and the one there was stays.
        refused = written("?anew=true")
        assert "no study" in refused["problem"]
        assert refused["study"] == now["study"]
