"""The card under a finished turn (``makker.agent.next_steps``)."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from _host import scripted_host
from _server import open_stream
from _tui import submit_prompt, wait_until_ready
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.interfaces.server.replay import replay_events
from makker.interfaces.tui import TUIApp
from makker.interfaces.tui.prompt import PromptTextArea
from makker.lab.fakes import (
    FakeJulia,
    ScriptedChatModel,
    scripted_final,
    scripted_tool_call,
)
from makker.session import Session
from makker.session_host import SessionHost
from makker.trace import schema
from makker.transcript import render_html, render_markdown
from makker.user_config import update_user_config

CARD = {
    "stands": "The tank holds 8 m³. It rests on 80 % capture.",
    "requests": ["Try 60 % capture", "Compare two roofs"],
}


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the model that writes the card was given, each time."""
    given: list[str] = []

    class Model:
        async def ainvoke(self, messages):
            given.append(messages[-1]["content"])
            card = json.dumps(CARD).replace('capture"', 'capture. "')
            return SimpleNamespace(content=f"```json\n{card}\n```")

    monkeypatch.setattr("makker.agent.builder.chat_model", lambda _id: Model())
    return given


def start(session: Session, *replies, **how) -> SessionHost:
    return scripted_host(session, *replies, **{"model": "openai:gpt-6"} | how)


LOOKS = scripted_tool_call(tool_name="ls", args={"path": "."})


async def turn(host: SessionHost, text: str = "How big a tank?") -> list[dict]:
    """The cards a turn ended with."""
    cards: list[dict] = []
    await host.drive_turn(lambda: host.runner.run_prompt(text))
    if (task := host.suggest_next(cards.append)) is not None:
        await task
    return cards


async def test_a_turn_that_ran_something_ends_with_what_could_follow(
    session: Session, asked: list[str]
) -> None:
    host = start(session, LOOKS, scripted_final("8 m³."), scripted_final("Sure."))
    assert await turn(host) == [CARD]
    assert asked == ["ASKED\nHow big a tank?\n\nLAST REPLY\n8 m³."]

    # A page that opens the chat later finds it, until the user has gone on.
    def last() -> dict:
        return replay_events(session.trace.iter_events(), session.session_id)[-1]

    assert last() == {"type": "next_steps", **CARD}
    assert await turn(host, "Thanks") == []  # this one only talked
    assert last()["type"] == "assistant"


async def test_a_turn_that_nothing_follows_from_has_no_card(
    session: Session, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(CARD, "requests", [])
    assert await turn(start(session, LOOKS, scripted_final("8 m³."))) == []
    assert asked and not session.trace.events_of(schema.NEXT_STEPS)


async def test_what_was_passed_over_is_not_to_be_offered_again(
    session: Session, asked: list[str]
) -> None:
    again = scripted_tool_call(tool_name="ls", args={"path": "."})
    host = start(session, LOOKS, scripted_final("8 m³."), again, scripted_final("9 m³."))
    await turn(host)
    await turn(host, "Try 60 % capture")
    first, second = asked
    assert "OFFERED BEFORE" not in first
    assert "\n\nOFFERED BEFORE\nCompare two roofs\n\nLAST REPLY\n9 m³." in second


@pytest.mark.parametrize("without", ["a person", "the setting"])
async def test_there_is_no_card(session: Session, asked: list[str], without: str) -> None:
    host = start(session, LOOKS, scripted_final("8 m³."), attended=without != "a person")
    if without == "the setting":
        update_user_config(next_steps=False)
    assert await turn(host) == []
    assert asked == []


async def test_the_next_turn_ends_a_card_that_is_being_written(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its call would keep a model that takes one at a time from answering the user."""
    asked = asyncio.Event()

    class Writing:
        async def ainvoke(self, _messages):
            asked.set()
            await asyncio.sleep(60)

    monkeypatch.setattr("makker.agent.builder.chat_model", lambda _id: Writing())
    host = start(session, LOOKS, scripted_final("8 m³."), scripted_final("Sure."))
    await host.drive_turn(lambda: host.runner.run_prompt("How big a tank?"))
    card = host.suggest_next(lambda _card: None)
    await asyncio.wait_for(asked.wait(), 5)
    await host.drive_turn(lambda: host.runner.run_prompt("Thanks"))
    assert card.cancelled()


async def test_the_card_is_of_no_transcript(session: Session, asked: list[str]) -> None:
    await turn(start(session, LOOKS, scripted_final("8 m³.")))
    events = session.trace.iter_events()
    assert asked and events[-1].kind == schema.NEXT_STEPS
    for transcript in (render_markdown(events), render_html(events)):
        assert "8 m³." in transcript and "60 % capture" not in transcript


async def test_of_a_long_chat_it_is_given_the_first_request_and_the_latest(
    session: Session, asked: list[str]
) -> None:
    for number in range(20):
        session.trace.append(schema.MESSAGE_USER, {"content": f"Request {number}."})
    await turn(start(session, LOOKS, scripted_final("8 m³.")), "How big a tank?")
    given = re.findall(r"Request (\d+)", asked[0])
    assert given == ["0", "17", "18", "19"] and "How big a tank?" in asked[0]


class Fails(ScriptedChatModel):
    """Runs a call, and then has no reply: the provider answers with an error, or never."""

    never: bool = False

    async def _agenerate(self, *args, **kwargs):
        if self.i == 1:
            if self.never:
                await asyncio.sleep(60)
            raise RuntimeError("the provider is down")
        return self._generate(*args, **kwargs)


@pytest.mark.parametrize("stopped", [False, True])
async def test_a_turn_that_did_not_end_well_has_none(
    session: Session, asked: list[str], stopped: bool
) -> None:
    model = Fails(responses=[LOOKS, scripted_final("8 m³.")], never=stopped)
    host = start(session, says=model)
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("g", "o", "enter")
        if stopped:
            until = time.monotonic() + 5
            while not any(e.kind == schema.TOOL_RESULT for e in session.trace.iter_events()):
                assert time.monotonic() < until
                await pilot.pause(0.02)
            await app.action_cancel_turn()
        await wait_until_ready(app)
        await pilot.pause()
    assert asked == []


def test_a_page_opened_during_the_next_turn_does_not_show_it(
    tmp_path: Path, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    going_on = threading.Event()

    class Waits(ScriptedChatModel):
        async def _agenerate(self, *args, **kwargs):
            if self.i == 2:
                await asyncio.to_thread(going_on.wait, 10)
            return self._generate(*args, **kwargs)

    async def host_factory(**_options) -> SessionHost:
        made = Session.create(julia=FakeJulia(), state_root=tmp_path, workspace=tmp_path)
        replies = [LOOKS, scripted_final("8 m³."), scripted_final("Sure.")]
        return start(made, says=Waits(responses=replies))

    def until(ws, kind: str) -> None:
        while ws.receive_json()["type"] != kind:
            pass

    with TestClient(create_app(SessionManager(host_factory=host_factory))) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "How big a tank?"})
            until(ws, "next_steps")
            ws.send_json({"type": "prompt", "text": "Try 60 % capture"})
            until(ws, "turn_start")
        with client.websocket_connect(f"/sessions/{sid}/stream") as ws:
            snapshot = ws.receive_json()
            assert snapshot["busy"]
            assert "next_steps" not in [message["type"] for message in snapshot["messages"]]
            going_on.set()
            until(ws, "turn_end")


async def test_in_the_terminal_tab_takes_up_the_first(session: Session, asked: list[str]) -> None:
    host = start(session, LOOKS, scripted_final("8 m³."), scripted_final("Sure."))
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 30)) as pilot:
        await submit_prompt(pilot, "go")
        await pilot.pause()
        assert app.query_one(PromptTextArea).placeholder == "Try 60 % capture"
    # It is still there when the session is opened again, until the user goes on.
    session.resumed = True
    app = TUIApp(agent=host.agent, session=session, host=host)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        prompt = app.query_one(PromptTextArea)
        assert prompt.placeholder == "Try 60 % capture"
        assert app._compute_prompt_guide().startswith("Tab take this up")
        await pilot.press("tab")
        assert prompt.value == "Try 60 % capture"
        await pilot.press("enter")
        assert prompt.placeholder == "Ask a question or describe a task"
