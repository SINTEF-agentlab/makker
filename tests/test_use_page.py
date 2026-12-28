"""The agent uses a page beside the conversation: the tool, and ``show`` of a page."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

import pytest

from makker.agent.pages import make_use_page_tool
from makker.agent.show import make_show_tool
from makker.session import Session
from makker.trace.schema import ARTIFACT


def _picture() -> str:
    from PIL import Image

    png = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(png, "PNG")
    return f"data:image/png;base64,{base64.b64encode(png.getvalue()).decode()}"


@pytest.fixture
def session(tmp_path: Path) -> Session:
    (tmp_path / "rate.html").write_text("<p>rate</p>", encoding="utf-8")
    return Session.create(julia=None, state_root=tmp_path / "state", workspace=tmp_path)


def _window(session: Session, **answer: Any) -> list[dict[str, Any]]:
    """A window that gives ``answer``, and what it was asked."""
    asked: list[dict[str, Any]] = []

    async def ask(request: dict[str, Any]) -> dict[str, Any]:
        asked.append(request)
        return answer

    session.ask_window = ask
    return asked


async def _call(session: Session, make: Any, **args: Any) -> Any:
    tool = make(session)
    return await tool.ainvoke(
        {"type": "tool_call", "id": "call-1", "name": tool.name, "args": args}
    )


async def test_a_script_runs_on_the_page_and_its_picture_is_kept(session: Session) -> None:
    asked = _window(session, value="70", reported=["drawLegend is not defined"], picture=_picture())

    reply = await _call(session, make_use_page_tool, page="rate.html", script="return rate.value")

    assert asked == [{"file": str(session.workspace / "rate.html"), "script": "return rate.value"}]
    text, picture = reply.content
    assert text["text"] == (
        "Opened beside the conversation.\nThe script returned: 70\n"
        "The page reported:\n- drawLegend is not defined"
    )
    assert picture["type"] == "image"
    # Small, beside the call that made it.
    page, kept = [event.payload for event in session.trace.events_of(ARTIFACT)]
    assert page["kind"] == "page"
    assert (kept["kind"], kept["caption"], kept["tool_call_id"]) == ("step", "rate.html", "call-1")


async def test_a_website_tells_where_it_is(session: Session) -> None:
    asked = _window(session, error="nothing on the page is 'Send'", at="https://example.org/a")

    reply = await _call(session, make_use_page_tool, page="https://example.org/", script="x")

    assert asked == [{"url": "https://example.org/", "script": "x"}]
    assert reply.content[0]["text"] == (
        "The script stopped: nothing on the page is 'Send'\n"
        "The page is at https://example.org/a\nThere is no picture of it."
    )


async def test_a_page_is_opened_again_only_when_its_file_has_changed(session: Session) -> None:
    _window(session, value="70")
    page = session.workspace / "rate.html"

    async def use() -> tuple[str, int]:
        reply = await _call(session, make_use_page_tool, page="rate.html")
        return reply.content[0]["text"].splitlines()[0], len(session.trace.events_of(ARTIFACT))

    await _call(session, make_show_tool, path="rate.html", view=False)
    assert await use() == ("The script returned: 70", 1)
    page.write_text("<p>pressure</p>", encoding="utf-8")
    assert await use() == ("Opened anew, for the file had changed.", 2)
    assert await use() == ("The script returned: 70", 2)
    shown = session.trace.events_of(ARTIFACT)[-1].payload["path"]
    assert (session.output_dir / shown).read_text(encoding="utf-8") == "<p>pressure</p>"


async def test_a_page_can_be_named_by_its_file_address(session: Session) -> None:
    asked = _window(session, value="70")
    page = session.workspace / "rate.html"

    await _call(session, make_use_page_tool, page=page.as_uri(), script="return rate.value")

    assert asked == [{"file": str(page), "script": "return rate.value"}]


async def test_what_cannot_be_used_says_why(session: Session) -> None:
    async def error(page: str) -> str:
        reply = await _call(session, make_use_page_tool, page=page)
        assert reply.status == "error"
        return reply.content

    assert "no window that can show it" in await error("rate.html")
    _window(session, refused="it is not open; `show` it first")
    assert "`show` it first" in await error("rate.html")
    assert "neither an HTML file nor a web address" in await error("model.jl")
    assert "neither an HTML file nor a web address" in await error("file:///etc/hosts")


async def test_showing_a_page_gives_the_agent_how_it_looks(session: Session) -> None:
    asked = _window(session, reported=["no data"], picture=_picture())

    reply = await _call(session, make_show_tool, path="rate.html")

    text, picture = reply.content
    assert text["text"] == "Shown to the user: rate.html.\nThe page reported:\n- no data"
    assert picture["type"] == "image"
    assert asked == [{"file": str(session.workspace / "rate.html"), "script": ""}]
    # The page itself is what the user has: no picture of it beside the call.
    assert [e.payload["kind"] for e in session.trace.events_of(ARTIFACT)] == ["page"]
    assert (await _call(session, make_show_tool, path="rate.html", view=False)).content == (
        "Shown to the user: rate.html."
    )
