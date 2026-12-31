"""``show``: put a file any program wrote in front of the user.

The way in for a picture, a film or a page that no plot tool made: a figure a
script saved, a job's output, an animation, an interactive figure written as
HTML. It ends as the same record every surface reads (see ``pictures.py``).
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from langchain_core.tools import InjectedToolCallId

from makker.agent.evidence import attach
from makker.agent.pages import ask_window
from makker.agent.pictures import FILMS, PAGES, copy_to_show, model_image_block, record_shown
from makker.agent.tool_output import error_reply_tool
from makker.paths import resolve_agent_path
from makker.session import Session


def make_show_tool(session: Session):
    @error_reply_tool
    async def show(
        path: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        caption: str = "",
        view: bool = True,
        with_steps: bool = False,
    ) -> str | list[dict[str, Any]]:
        """Show the user a file: a picture (png, jpg, gif, webp, svg), a film (mp4, webm) or an
        HTML page. For anything a program wrote to a file that the user should see. A
        picture also comes back to you, and of a page how it looks and the errors it
        reports. The file is copied, so what was shown stays as it was when the file changes.
        A page opens beside the conversation with its scripts running, without the other
        files it loads.

        A page that tells what was found carries its proof. Link each finding in it to the
        step that shows it, by the step's number in `history` (`<a href="#step-12">`, for
        another session's `#step-<session>-12`), and show the page `with_steps`: the steps
        are put in the file, with their code and output, for its reader to check.

        Args:
            path: The file, absolute or relative to the working directory.
            caption: One line that says what it shows.
            view: False when you do not need the picture back.
            with_steps: Put the steps the page links to in its file.
        """
        source = resolve_agent_path(path, workspace=session.workspace)
        if source is None or not source.is_file():
            return f"ERROR: there is no file {path}."
        page = source.suffix.lower() in PAGES
        try:
            # Off the event loop: a film can be a large copy.
            note = await asyncio.to_thread(attach, source, session) if page and with_steps else ""
            rel = await asyncio.to_thread(copy_to_show, session, source)
        except (ValueError, OSError) as exc:
            return f"ERROR: {exc}."
        record_shown(session, rel, caption=caption, tool_call_id=tool_call_id, source=source)
        shown = f"Shown to the user: {source.name}. {note}".rstrip()
        if source.suffix.lower() in FILMS:
            return f"{shown} A film is not given to you to look at."
        if not view:
            return shown
        if page:
            try:
                return await ask_window(session, source, said=shown)
            except ValueError as exc:
                return f"{shown} It is not given to you to look at: {exc}."
        try:
            return [{"type": "text", "text": shown}, model_image_block(source)]
        except Exception:
            return f"{shown} It could not be given to you to look at."

    return show
