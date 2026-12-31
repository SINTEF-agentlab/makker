"""The steps a page links to are put in the page itself (``makker.agent.evidence``)."""

from __future__ import annotations

import html
import os
from pathlib import Path

import pytest

from _steps import call, picture, say
from makker.agent.evidence import attach
from makker.agent.show import make_show_tool
from makker.session import Session
from makker.trace import TraceLog, schema


def page(session: Session, body: str) -> Path:
    file = session.workspace / "found.html"
    file.write_text(f"<html><body>{body}</body></html>", encoding="utf-8")
    return file


def test_the_steps_a_page_links_to_are_put_in_it(session: Session) -> None:
    code = f"open('{Path.home()}/a')\nx < 1"
    ran = call(session.trace, "run_python", {"code": code, "description": "Solve it"}, "175.5")
    (session.output_dir / "artifacts/a.png").write_bytes(b"\x89PNG")
    picture(session.trace, ran, "artifacts/a.png", "The taper")
    file = page(session, f'<p>It peaks at 175.5 °C (<a href="#step-{ran}">run</a>).</p>')

    assert attach(file, session) == "The step is in it now."
    text = file.read_text(encoding="utf-8")
    assert f'<details id="step-{ran}"><summary>Step {ran} · Solve it · Python · ' in text
    assert "<pre>open('~/a')\nx &lt; 1</pre>".replace("'", "&#x27;") in text
    assert "<pre>175.5</pre>" in text
    assert 'alt="The taper" src="data:image/png;base64,iVBORw=="' in text
    assert text.rstrip().endswith("</body></html>")

    # Shown again, they are put in anew and not twice; without the link they are taken out.
    attach(file, session)
    assert file.read_text(encoding="utf-8") == text
    file.write_text(text.replace(f'"#step-{ran}"', '"#top"'), encoding="utf-8")
    assert attach(file, session).startswith("It links no step")
    assert "<details" not in file.read_text(encoding="utf-8")


def test_a_step_of_another_session_is_named_by_it(session: Session) -> None:
    other = session.state_dir.parent / "2026-12-26-0900-1940"
    other.mkdir()
    with TraceLog(other / "trace.sqlite") as trace:
        asked = say(trace, "Where should the metal go?")
    file = page(session, f'<a href="#step-2026-12-26-0900-1940-{asked}">asked</a>')
    assert attach(file, session) == "The step is in it now."
    assert "The user" in file.read_text() and "Where should the metal go?" in file.read_text()


def test_a_message_is_shown_as_the_chat_shows_it(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: session.workspace)
    (session.output_dir / "artifacts/a.png").write_bytes(b"\x89PNG")
    (session.workspace / "b.png").write_bytes(b"\x89PNG")
    asked = say(session.trace, "Use **both**.\nAnd <all> of it.")
    # Its folder had this name until the session got its title.
    old = f"makker-output/sessions/{session.session_id}-old/artifacts/a.png"
    named = ["artifacts/a.png", old, "b.png", (session.workspace / "b.png").as_posix()]
    pictures = " ".join(f"![Peak]({name})" for name in named)
    reply = f"**Both** hold, by {session.workspace}/a.csv.\n\n{pictures} <script>x</script>"
    said = say(session.trace, reply, schema.MESSAGE_ASSISTANT)
    file = page(session, f'<a href="#step-{asked}">asked</a> <a href="#step-{said}">said</a>')
    assert attach(file, session) == "The 2 steps it links to are in it now."
    text = file.read_text(encoding="utf-8")
    assert "Use **both**.\nAnd &lt;all&gt; of it." in text
    assert "<strong>Both</strong> hold, by ~/a.csv." in text and "&lt;script&gt;x" in text
    assert text.count("<img ") == text.count('src="data:image/png;base64,iVBORw=="') == 4


def test_what_the_agent_hears_of_a_page(session: Session) -> None:
    say(session.trace, "Go")
    missing = page(session, '<a href="#step-999">run</a>')
    assert attach(missing, session).startswith("There is no step-999")
    # A place of the page's own is no step of the session, nor is one in another page.
    for body in (
        '<a href="#step-1">First</a><h2 id="step-1">First</h2>',
        '<a href="https://example.com/guide.html#step-1">First</a>',
    ):
        own = page(session, body)
        before = own.read_text()
        assert attach(own, session).startswith("It links no step") and own.read_text() == before


def test_a_page_stays_whole_whatever_is_in_it(session: Session) -> None:
    half = "Half an emoji: \ud83d, and İ."
    ran = call(session.trace, "run_python", {"code": half}, f"{Path.home()}/a.csv")
    file = session.workspace / "found.html"
    # Not all of it is UTF-8, and "İ" is longer in lower case.
    link = f'<a href="#step-{ran}">run</a>'
    was = b"<BODY>\xff \xc4\xb0\xc4\xb0 " + link.encode() + b"</BODY>\n</html>\n"
    file.write_bytes(was)
    assert attach(file, session) == "The step is in it now."
    now = file.read_bytes().replace(b"\r\n", b"\n")
    before, _, after = was.partition(b"</BODY>")
    assert now.startswith(before) and now.endswith(b"</BODY>" + after)
    assert "Half an emoji: ?, and İ." in now.decode("utf-8", "replace")
    # What was run stays private to the user in one thing: where their folder is.
    assert b"<pre>~/a.csv</pre>" in now and str(Path.home()).encode() not in now


def test_what_a_subagent_was_told_makes_a_short_title(session: Session) -> None:
    task = {"description": "Look up the fan's data.\n" + "Every number counts. " * 40}
    asked = call(session.trace, "task", task, "Found.")
    file = page(session, f'<a href="#step-{asked}">asked</a>')
    attach(file, session)
    title = file.read_text(encoding="utf-8").partition("<summary>")[2].partition("</summary>")[0]
    assert "Look up the fan's data." in html.unescape(title) and "counts" not in title


def test_a_step_brings_the_files_it_ran_as_they_were_then(session: Session) -> None:
    trace, tank, heat = session.trace, session.workspace / "tank.py", "heat.py"
    call(trace, "write_file", {"file_path": heat, "content": "LOSS = 1"}, "ok")
    call(trace, "write_file", {"file_path": str(tank), "content": "import heat\nsize = 200"}, "ok")
    call(trace, "write_file", {"file_path": "other.py", "content": "unused"}, "ok")
    turned_down = {"file_path": str(tank), "old_string": "200", "new_string": "999"}
    call(trace, "edit_file", turned_down, "Not found", status="error")
    changed = call(trace, "edit_file", {**turned_down, "new_string": "300"}, "ok")
    ran = call(trace, "run_python", {"code": "%run tank.py"}, "57.5 h")
    call(trace, "edit_file", {"file_path": heat, "old_string": "1", "new_string": "2"}, "ok")
    # Changed after the run, so what ran is put together from the session's own calls.
    tank.write_text("import heat\nsize = 400")
    file = page(session, f'<a href="#step-{ran}">run</a>')
    attach(file, session)
    text = file.read_text(encoding="utf-8")
    script = (
        f"<summary>tank.py, as step {changed} left it</summary><pre>import heat\nsize = 300</pre>"
    )
    assert script in text and "<pre>LOSS = 1</pre>" in text and "unused" not in text
    assert text.index("%run tank.py") < text.index(script) < text.index("57.5 h")

    # Nobody has touched it since the run, so it is what ran, whoever wrote it.
    os.utime(tank, (0, 0))
    attach(file, session)
    assert (
        "<summary>tank.py, as it was then</summary><pre>import heat\nsize = 400</pre>"
        in file.read_text(encoding="utf-8")
    )


def test_the_result_of_a_job_comes_with_the_code_that_ran(session: Session) -> None:
    trace, solve = session.trace, {"code": "solve(9)", "description": "Solve it"}
    # A session that is taken up again counts its jobs from 1 once more.
    for code in ("solve(1)", "solve(9)"):
        still = "Still running after 2 min 0 s (eval-1: run_julia)."
        started = call(trace, "run_julia", {**solve, "code": code}, still)
    call(
        trace, "run_julia", {"code": "solve(12)"}, "Still running after 2 min (eval-12: run_julia)."
    )
    (session.output_dir / "artifacts/a.png").write_bytes(b"\x89PNG")
    picture(trace, started, "artifacts/a.png", "The plume")
    waited = call(trace, "wait_job", {"job_id": "eval-1", "seconds": 600}, "175.5")
    file = page(session, f'<a href="#step-{waited}">run</a>')
    attach(file, session)
    text = file.read_text(encoding="utf-8")
    assert f"<summary>Step {waited} · Solve it · Julia · " in text
    assert "<pre>solve(9)</pre>" in text and "<pre>175.5</pre>" in text and "eval-1" not in text
    assert 'alt="The plume"' in text


async def test_the_steps_are_put_in_when_the_agent_asks_for_it(session: Session) -> None:
    """A page from elsewhere could link every step, to have the session told to it."""
    ran = call(session.trace, "run_python", {"code": "solve()"}, "175.5")
    file = page(session, f'<a href="#step-{ran}">run</a>')
    before = file.read_text()
    show = make_show_tool(session)

    async def shown(**more) -> str:
        args = {"path": str(file), "view": False, **more}
        answer = await show.ainvoke({"name": "show", "args": args, "id": "s", "type": "tool_call"})
        return answer.content

    assert await shown() == "Shown to the user: found.html."
    assert file.read_text() == before
    assert await shown(with_steps=True) == ("Shown to the user: found.html. The step is in it now.")
    assert "<pre>175.5</pre>" in file.read_text()
