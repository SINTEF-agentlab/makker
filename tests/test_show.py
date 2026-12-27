"""A picture file in front of the user: ``show``, and a link in a reply."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from makker.agent import pictures
from makker.agent.pictures import keep_linked_pictures
from makker.agent.show import make_show_tool
from makker.session import Session
from makker.trace.schema import ARTIFACT


def _png(path: Path, size: tuple[int, int] = (40, 30)) -> Path:
    from PIL import Image

    Image.new("RGB", size, "white").save(path)
    return path


async def _show(session: Session, **args: Any):
    tool = make_show_tool(session)
    call = {"type": "tool_call", "id": "call-1", "name": "show", "args": args}
    return await tool.ainvoke(call)


def _artifacts(session: Session) -> list[dict[str, Any]]:
    return [event.payload for event in session.trace.events_of(ARTIFACT)]


async def test_a_picture_is_copied_shown_and_given_to_the_model(tmp_path: Path) -> None:
    session = Session.create(julia=None, state_root=tmp_path)
    source = _png(tmp_path / "fit result.png")

    reply = await _show(session, path="fit result.png", caption="The fit")

    assert reply.status == "success"
    text, image = reply.content
    assert text["text"] == "Shown to the user: fit result.png."
    assert image["type"] == "image" and image["base64"]
    (shown,) = _artifacts(session)
    assert shown["mime"] == "image/png" and shown["caption"] == "The fit"
    assert shown["kind"] == "snapshot" and shown["size_px"] == [40, 30]
    assert shown["tool_call_id"] == "call-1"
    # A copy: drawing the file again leaves what the user was shown.
    copy = session.output_dir / shown["path"]
    assert copy.read_bytes() == source.read_bytes() and copy != source
    assert copy.name.startswith("fit_result-")
    # A reply that links the file shows that copy: it is not kept a second time.
    assert shown["linked_from"] == str(source)
    keep_linked_pictures(session, "![The fit](<fit result.png>)")
    assert len(_artifacts(session)) == 1


async def test_a_calls_picture_is_shown_large_from_the_file_the_session_has(
    tmp_path: Path,
) -> None:
    """The agent chooses: a figure a call made is beside that call until it shows it."""
    session = Session.create(julia=None, state_root=tmp_path, surface="web")
    figure = _png(tmp_path / "figure.png")
    (rel,) = pictures.show_figures(session, [figure], tool_call_id="call-0")
    note = pictures.saved_note(session, rel, "figure")
    where = pictures.agent_path(session, session.output_dir / rel)
    assert note == (
        f"[figure saved at {where}: the user has it small beside this step, and "
        f"`![caption]({where})` in your reply shows it large]"
    )

    reply = await _show(session, path=where, caption="The fit", view=False)

    assert reply.status == "success"
    made, shown = _artifacts(session)
    assert (made["kind"], shown["kind"]) == ("step", "snapshot")
    assert shown["path"] == made["path"] == rel  # no second copy
    # The file it shows is named, by which a reply that links it is known to show it too.
    assert shown["linked_from"] == str(session.output_dir / rel)
    assert len(list((session.output_dir / "artifacts").iterdir())) == 1
    # A reply that links it keeps no copy either: the file is the session's.
    pictures.keep_linked_pictures(session, f"![The fit]({where})")
    assert len(_artifacts(session)) == 2


async def test_a_session_file_with_an_upper_case_suffix_is_shown(tmp_path: Path) -> None:
    """A file under the session's artifacts is shown as it is, whatever its suffix's case."""
    session = Session.create(julia=None, state_root=tmp_path)
    folder = session.output_dir / "artifacts"
    folder.mkdir(parents=True, exist_ok=True)
    figure = _png(folder / "FIG.PNG")

    reply = await _show(session, path=str(figure), view=False)

    assert reply.status == "success"
    (shown,) = _artifacts(session)
    assert shown["path"] == "artifacts/FIG.PNG"
    assert shown["mime"] == "image/png" and shown["format"] == "png"
    assert shown["size_px"] == [40, 30]


async def test_a_film_is_shown_without_a_copy_for_the_model(tmp_path: Path) -> None:
    session = Session.create(julia=None, state_root=tmp_path)
    film = tmp_path / "run.mp4"
    film.write_bytes(b"not really a film")

    reply = await _show(session, path=str(film))

    assert reply.content == "Shown to the user: run.mp4. A film is not given to you to look at."
    (shown,) = _artifacts(session)
    assert shown["mime"] == "video/mp4" and shown["size_px"] is None


async def test_a_page_is_copied_where_it_is_served_closed_off(tmp_path: Path) -> None:
    from makker.interfaces.server.replay import artifact_wire_events

    session = Session.create(julia=None, state_root=tmp_path)
    page = tmp_path / "surface plot.html"
    page.write_text("<script>document.title = 'drawn'</script>", encoding="utf-8")

    reply = await _show(session, path=str(page), caption="The surface")

    assert reply.content == (
        "Shown to the user: surface plot.html. It is not given to you to look at: "
        "no window that can show it has this chat open."
    )
    (shown,) = _artifacts(session)
    assert shown["mime"] == "text/html" and shown["kind"] == "page"
    assert shown["path"].startswith("artifacts/pages/surface_plot-")
    assert (session.output_dir / shown["path"]).read_text() == page.read_text()
    # The browser pins it beside the conversation, as a page.
    (wire,) = artifact_wire_events([shown], "sid")
    assert wire["type"] == "viz" and wire["kind"] == "page" and wire["title"] == "The surface"
    assert wire["url"] == f"/sessions/sid/{shown['path']}"
    # The file it was copied from: a reply that links that file opens the page.
    assert wire["file"] == str(page)

    # A page the session's own folder holds is copied too: only the folder
    # for pages is served closed off.
    inside = session.output_dir / "artifacts" / "made here.html"
    inside.write_text("<p>hi</p>", encoding="utf-8")
    await _show(session, path=str(inside))
    assert _artifacts(session)[-1]["path"].startswith("artifacts/pages/made_here-")


async def test_view_off_returns_only_the_line(tmp_path: Path) -> None:
    session = Session.create(julia=None, state_root=tmp_path)
    _png(tmp_path / "a.png")

    reply = await _show(session, path="a.png", view=False)

    assert reply.content == "Shown to the user: a.png."
    assert len(_artifacts(session)) == 1


async def test_what_cannot_be_shown_is_an_error_the_model_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = Session.create(julia=None, state_root=tmp_path)
    (tmp_path / "data.csv").write_text("a,b\n")
    _png(tmp_path / "big.png")

    missing = await _show(session, path="nothing.png")
    wrong = await _show(session, path="data.csv")
    monkeypatch.setattr(pictures, "MAX_SHOWN_BYTES", 10)
    large = await _show(session, path="big.png")

    assert [reply.status for reply in (missing, wrong, large)] == ["error"] * 3
    assert missing.content == "ERROR: there is no file nothing.png."
    assert (
        "is not a picture (png, jpg, jpeg, gif, webp, svg), a film (mp4, webm) "
        "or a page (html, htm)"
    ) in wrong.content
    assert "a file is shown up to" in large.content
    assert _artifacts(session) == []


async def test_a_relative_path_is_under_the_sessions_folder(tmp_path: Path) -> None:
    session = Session.create(julia=None, state_root=tmp_path)
    session.workspace = tmp_path / "project"
    session.workspace.mkdir()
    _png(session.workspace / "p.png")

    reply = await _show(session, path="p.png", view=False)

    assert reply.status == "success"


def test_the_pictures_a_reply_links_are_kept_once(tmp_path: Path) -> None:
    from makker.interfaces.server.replay import artifact_wire_events

    session = Session.create(julia=None, state_root=tmp_path)
    fit = _png(tmp_path / "the fit.png")
    (tmp_path / "notes.txt").write_text("words")
    reply = (
        "The fit: ![Fit and residuals](the%20fit.png)\n\n"
        f"Again by its full path: ![](<{fit}>)\n"
        "Not kept: ![web](https://example.com/a.png) ![text](notes.txt) ![gone](none.png)"
    )

    keep_linked_pictures(session, reply)
    keep_linked_pictures(session, reply)  # the same picture, said again

    (kept,) = _artifacts(session)
    assert kept["kind"] == "linked" and kept["caption"] == "Fit and residuals"
    assert kept["linked_from"] == str(fit) and kept["size_px"] == [40, 30]
    assert (session.output_dir / kept["path"]).read_bytes() == fit.read_bytes()
    # The reply shows it where it stands, so the web thread adds no card for it.
    assert artifact_wire_events([kept], session.session_id) == []

    _png(fit, size=(50, 50))  # drawn again: the next reply's picture is another one
    keep_linked_pictures(session, "![Fit](the%20fit.png)")
    assert [a["size_px"] for a in _artifacts(session)] == [[40, 30], [50, 50]]

    # What the session shows itself is already its own.
    own = session.output_dir / _artifacts(session)[-1]["path"]
    keep_linked_pictures(session, f"![again]({own})")
    assert len(_artifacts(session)) == 2

    # Spaces stand in <>, and parentheses come in pairs.
    _png(tmp_path / "fit (2).png")
    _png(tmp_path / "fit(3).png")
    keep_linked_pictures(session, 'See ![a](<fit (2).png>) and ![b](fit(3).png "Fit").')
    assert [a["caption"] for a in _artifacts(session)[2:]] == ["a", "b"]


def test_the_model_sees_a_transparent_picture_on_white(tmp_path: Path) -> None:
    import base64
    import io

    from PIL import Image

    Image.new("RGBA", (4, 4), (0, 0, 0, 0)).save(tmp_path / "clear.png")
    sent = Image.open(io.BytesIO(base64.b64decode(pictures.model_image(tmp_path / "clear.png"))))
    assert sent.getpixel((0, 0)) == (255, 255, 255)


async def test_a_turn_keeps_the_pictures_its_reply_links(tmp_path: Path) -> None:
    from makker.agent.builder import build_agent
    from makker.lab.fakes import make_scripted_model, scripted_final
    from makker.session_host import SessionHost

    session = Session.create(julia=None, state_root=tmp_path)
    _png(tmp_path / "fit.png")
    model = make_scripted_model([scripted_final("Here it is: ![The fit](fit.png)")])
    agent, backend = build_agent(session, model=model)
    host = SessionHost(session=session, agent=agent, backend=backend, surface="cli")

    await host.drive_turn(lambda: host.runner.run_prompt("plot the fit"))

    (kept,) = _artifacts(session)
    assert kept["kind"] == "linked" and kept["caption"] == "The fit"
