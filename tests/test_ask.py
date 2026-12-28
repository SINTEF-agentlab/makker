"""The agent's questions to the user (``makker.agent.ask``), through a real agent graph."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from textual.widgets import Static

from _host import scripted_host
from _server import open_stream
from _tui import submit_prompt
from makker.agent.approval import (
    ALLOWLIST_FILE_EDITS,
    build_resume_payload,
    pending_allowed_decisions,
    pending_questions,
)
from makker.agent.ask import answers_in
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.interfaces.server.replay import replay_events
from makker.interfaces.tui import TUIApp
from makker.interfaces.tui.approval_menu import ApprovalMenu
from makker.interfaces.tui.question_menu import AnswersBlock, QuestionMenu
from makker.interfaces.tui.widgets import ApprovalBlock, MessageBlock, ToolBlock
from makker.lab.fakes import FakeJulia, scripted_final, scripted_tool_calls
from makker.session import Session
from makker.session_host import SessionHost
from makker.trace.steps import read_steps
from makker.transcript import render_html, render_markdown

POROSITY = {
    "question": "Which porosity should the model use?",
    "options": [
        {"label": "0.2 (Recommended)", "description": "Typical of a clean sandstone."},
        {"label": "0.3"},
    ],
}
YEARS = {"question": "How many years should it run?"}


def asks(*questions: dict) -> tuple[str, str, dict]:
    return ("q1", "ask_user", {"questions": list(questions)})


def start(session: Session, *replies, **how) -> SessionHost:
    """A host for ``session`` as a new process builds it."""
    return scripted_host(session, *replies, scripted_final("done"), **how)


async def ask(host: SessionHost):
    result = await host.drive_turn(lambda: host.runner.run_prompt("go"))
    return result.interrupts


async def answer(host: SessionHost, interrupts, answers: dict[str, str], decision="approve"):
    host.session.answers = answers
    payload = build_resume_payload(interrupts, {"type": decision})
    result = await host.drive_turn(lambda: host.runner.resume(payload))
    assert result.interrupts == []


def result_of(session: Session, kind: str) -> str:
    return next(step.result for step in read_steps(session.state_dir) if step.kind == kind) or ""


async def test_a_question_waits_for_its_answer_in_every_mode(session: Session) -> None:
    host = start(session, scripted_tool_calls(asks(POROSITY, YEARS)))
    paused = await ask(host)
    assert [q.question for q in pending_questions(paused)] == [
        "Which porosity should the model use?",
        "How many years should it run?",
    ]
    assert not host.approval.approves(paused)

    await answer(host, paused, {POROSITY["question"]: "0.2"})
    assert result_of(session, "ask_user") == (
        "The user answered.\n"
        "Which porosity should the model use?\n→ 0.2\n"
        "How many years should it run?\n"
        "→ (skipped: choose what you find most reasonable, and say what you chose)"
    )


async def test_a_message_sent_instead_of_an_answer_comes_after_the_call(session: Session) -> None:
    host = start(session, scripted_tool_calls(asks(YEARS)))
    paused = await ask(host)
    session.queue.add("What is it for?")
    await answer(host, paused, {})
    said = [(step.kind, step.result or step.said) for step in read_steps(session.state_dir)]
    assert said[1:3] == [
        (
            "ask_user",
            "The user answered.\nHow many years should it run?\n"
            "→ (skipped: the user sent a message instead, which follows)",
        ),
        ("user", "What is it for?"),
    ]
    assert answers_in({"questions": [YEARS]}, said[1][1]) == [(YEARS["question"], None)]


async def test_with_nobody_there_the_agent_chooses(session: Session) -> None:
    host = start(session, scripted_tool_calls(asks(YEARS)), attended=False)
    assert await ask(host) == []
    assert result_of(session, "ask_user").startswith("Nobody can answer now.")


async def test_a_question_that_cannot_be_put_goes_back_to_the_agent(session: Session) -> None:
    host = start(session, scripted_tool_calls(asks({"options": [{"label": "0.2"}]})))
    assert await ask(host) == []
    assert "Field required" in result_of(session, "ask_user")


async def test_a_question_beside_an_approval_is_answered_with_it(session: Session) -> None:
    write = ("w1", "write_file", {"file_path": "notes.txt", "content": "hi"})
    host = start(session, scripted_tool_calls(write, asks(YEARS)), mode="ask")
    paused = await ask(host)
    # The card for the approval is what it would be without the question.
    assert pending_allowed_decisions(paused) == {"approve", "reject"}
    assert host.approval.always_allow_offer(paused[0].value) == {ALLOWLIST_FILE_EDITS}

    await answer(host, paused, {YEARS["question"]: "40"}, decision="reject")
    assert not (session.workspace / "notes.txt").exists()
    assert result_of(session, "ask_user").endswith("→ 40")


async def test_a_question_is_still_there_after_a_restart(session: Session) -> None:
    saver = InMemorySaver()
    await ask(start(session, scripted_tool_calls(asks(YEARS)), saver=saver))
    host = start(session, saver=saver)
    paused = await host.pending_interrupts()
    assert [q.question for q in pending_questions(paused)] == ["How many years should it run?"]
    await answer(host, paused, {YEARS["question"]: "40"})
    assert result_of(session, "ask_user").endswith("→ 40")


async def test_what_the_user_answered_can_be_read_from_the_call(session: Session) -> None:
    host = start(session, scripted_tool_calls(asks(POROSITY, YEARS)))
    await answer(host, await ask(host), {POROSITY["question"]: "0.2\n→ or so"})
    args = {"questions": [POROSITY, YEARS]}
    assert answers_in(args, result_of(session, "ask_user")) == [
        (POROSITY["question"], "0.2\n→ or so"),
        (YEARS["question"], None),
    ]
    assert answers_in(args, "Nobody can answer now.") == []


def test_a_page_gets_the_question_and_sends_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    made: list[Session] = []

    async def host_factory(**_options) -> SessionHost:
        made.append(Session.create(julia=FakeJulia(), state_root=tmp_path, workspace=tmp_path))
        return start(made[0], scripted_tool_calls(asks(POROSITY)))

    def card(ws) -> dict:
        return next(m for m in iter(ws.receive_json, None) if m["type"] == "interrupt")

    with TestClient(create_app(SessionManager(host_factory=host_factory, max_live=1))) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "go"})
            shown = card(ws)
        assert [q["question"] for q in shown["questions"]] == [POROSITY["question"]]
        assert shown["actions"] == []
        # A page that is opened while it waits is asked too.
        with open_stream(client, sid) as ws:
            assert card(ws)["questions"] == shown["questions"]
            answers = {POROSITY["question"]: "0.2"}
            ws.send_json({"type": "decision", "decision": "approve", "answers": answers})
            while ws.receive_json()["type"] != "turn_end":
                pass
        assert result_of(made[0], "ask_user").endswith("→ 0.2")


@pytest.fixture
def instant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(QuestionMenu, "confirm_grace_seconds", 0.0)
    monkeypatch.setattr(ApprovalMenu, "confirm_grace_seconds", 0.0)


async def shown(app: TUIApp, pilot) -> str:
    """The question at the prompt, once a turn has stopped or gone on."""
    await app.workers.wait_for_complete()
    await pilot.pause()
    menu = app.query_one(QuestionMenu)
    parts = [part for part in menu.query(Static) if menu.visible and part.display]
    lines = [part.render_line(y).text.rstrip() for part in parts for y in range(part.size.height)]
    return "\n".join(lines)


async def test_in_the_terminal_the_keys_choose_and_the_prompt_takes_the_rest(
    session: Session, instant
) -> None:
    several = {**POROSITY, "question": "Which to try?", "several": True}
    host = start(session, scripted_tool_calls(asks(POROSITY, YEARS, several)))
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 40)) as pilot:
        await submit_prompt(pilot, "go")
        assert await shown(app, pilot) == (
            "Which porosity should the model use?  1 of 3\n"
            "> A 0.2  recommended\n"
            "    Typical of a clean sandstone.\n"
            "  B 0.3\n"
            "↑/↓ move · enter choose · or type another answer · esc skip · ←/→ other questions"
        )
        assert app._activity_label() == "waiting for your answer"
        await pilot.press("down", "enter")
        assert "How many years should it run?  2 of 3" in await shown(app, pilot)
        # Back to the first, which a letter answers as the option it stands for.
        await pilot.press("left")
        await submit_prompt(pilot, "a")
        await submit_prompt(pilot, "40, or 50")
        assert "Which to try?  3 of 3" in await shown(app, pilot)
        await pilot.press("space", "down", "space", "enter")
        assert await shown(app, pilot) == ""
        said = [
            ("Which porosity should the model use?", "0.2"),
            ("How many years should it run?", "40, or 50"),
            ("Which to try?", "0.2, 0.3"),
        ]
        assert answers_in(asks(POROSITY, YEARS, several)[2], result_of(session, "ask_user")) == said
        log = "\n\n".join(f"{question}\n{answer}" for question, answer in said)
        assert str(app.query_one(AnswersBlock).content) == log
        assert not app.query(ToolBlock)


async def test_in_the_terminal_an_approval_comes_after_the_question(
    session: Session, instant
) -> None:
    write = ("w1", "write_file", {"file_path": "notes.txt", "content": "hi"})
    host = start(session, scripted_tool_calls(write, asks(YEARS)), mode="ask")
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 40)) as pilot:
        await submit_prompt(pilot, "go")
        assert "type your answer · esc skip" in await shown(app, pilot)
        assert not app.query_one(ApprovalMenu).visible
        await pilot.press("escape")
        await shown(app, pilot)
        assert app.query_one(ApprovalMenu).visible
        await pilot.press("enter")
        await shown(app, pilot)
    assert (session.workspace / "notes.txt").read_text() == "hi"
    assert "(skipped" in result_of(session, "ask_user")


async def test_in_the_terminal_no_approval_comes_after_a_switch_to_auto(
    session: Session, instant
) -> None:
    write = ("w1", "write_file", {"file_path": "notes.txt", "content": "hi"})
    host = start(session, scripted_tool_calls(write, asks(YEARS)), mode="ask")
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 40)) as pilot:
        await submit_prompt(pilot, "go")
        assert "type your answer" in await shown(app, pilot)
        await app._handle_command("/approval-mode auto")
        await pilot.press("escape")
        await shown(app, pilot)
        assert not app.query_one(ApprovalMenu).visible
    assert (session.workspace / "notes.txt").read_text() == "hi"


@pytest.mark.parametrize("key", ["ctrl+g", "ctrl+c"])
@pytest.mark.parametrize("asked", ["a question", "an approval"])
async def test_in_the_terminal_a_turn_that_waits_can_be_stopped(
    session: Session, asked: str, key: str
) -> None:
    write = ("w1", "write_file", {"file_path": "notes.txt", "content": "hi"})
    waits = asks(YEARS) if asked == "a question" else write
    host = start(session, scripted_tool_calls(waits), mode="ask")
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 40)) as pilot:
        await submit_prompt(pilot, "go")
        await shown(app, pilot)
        assert app._compute_prompt_guide() == "Ctrl+G cancel"
        await pilot.press(key)
        assert await shown(app, pilot) == ""
        assert not app.query_one(ApprovalMenu).visible and not app.query(ApprovalBlock)
        assert [block.status for block in app.query(ToolBlock)] in ([], ["cancelled"])
        assert app.query(MessageBlock).last().content_text == "Turn cancelled."
        assert await host.pending_interrupts() == []

        await submit_prompt(pilot, "go on without it")
        await shown(app, pilot)
        assert app.query(MessageBlock).last().content_text == "done"
    assert not (session.workspace / "notes.txt").exists()


async def test_in_the_terminal_an_enter_answers_only_what_was_there_to_read(
    session: Session, monkeypatch
) -> None:
    for menu in (QuestionMenu, ApprovalMenu):
        monkeypatch.setattr(menu, "confirm_grace_seconds", 3600)
    grid = {**POROSITY, "question": "Which grid?"}
    write = ("w1", "write_file", {"file_path": "notes.txt", "content": "hi"})
    host = start(session, scripted_tool_calls(write, asks(POROSITY, grid)), mode="ask")
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 40)) as pilot:
        await submit_prompt(pilot, "go")
        await shown(app, pilot)
        menu = app.query_one(QuestionMenu)
        menu._shown_at = -math.inf  # it has been there for a while
        await pilot.press("enter", "enter")
        assert "Which grid?  2 of 2" in await shown(app, pilot)

        menu._shown_at = -math.inf
        await pilot.press("enter", "enter")
        await shown(app, pilot)
        assert len(app.query(AnswersBlock)) == 1 and len(app.query(ApprovalBlock)) == 1


async def test_the_terminal_shows_question_and_answer_again_later(session: Session) -> None:
    saver = InMemorySaver()
    host = start(
        session, scripted_tool_calls(asks(YEARS)), scripted_tool_calls(asks(POROSITY)), saver=saver
    )
    host.session.answers = {YEARS["question"]: "40"}
    payload = build_resume_payload(await ask(host), {"type": "approve"})
    await host.drive_turn(lambda: host.runner.resume(payload))
    session.resumed = True
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 40)) as pilot:
        # The one answered is in the log, the one that waits at the prompt.
        assert "Which porosity should the model use?" in await shown(app, pilot)
        assert str(app.query_one(AnswersBlock).content) == "How many years should it run?\n40"


async def test_transcripts_show_question_and_answer(session: Session) -> None:
    host = start(session, scripted_tool_calls(asks(POROSITY, YEARS)))
    await answer(host, await ask(host), {POROSITY["question"]: "0.2"})
    events = session.trace.iter_events()
    text = render_markdown(events)
    assert (
        "> Which porosity should the model use?\n\n0.2\n\n"
        "> How many years should it run?\n\n_No answer_\n"
    ) in text
    page = render_html(events)
    assert "Which porosity should the model use?" in page
    for transcript in (text, page):
        assert "ask_user" not in transcript
        assert "Approval re" not in transcript


async def test_a_question_that_waits_or_was_stopped_is_in_every_record(session: Session) -> None:
    host = start(session, scripted_tool_calls(asks(POROSITY)))
    await ask(host)
    events = session.trace.iter_events()
    page = render_html(events)
    assert POROSITY["question"] in page and "awaiting approval" not in page
    assert POROSITY["question"] in render_markdown(events)

    # The user stops the turn instead of answering.
    await host.runner.drop_interrupts()
    events = session.trace.iter_events()
    for transcript in (render_html(events), render_markdown(events)):
        assert transcript.count(POROSITY["question"]) == 1
    assert POROSITY["question"] in read_steps(session.state_dir)[-1].said
    asked = replay_events(events, session.session_id)[-1]
    assert (asked["type"], asked["name"]) == ("tool", "ask_user")
