"""``show``: put a file any program wrote in front of the user.

The way in for a picture, a film or a page that no plot tool made: a figure a
script saved, a job's output, an animation, an interactive figure written as
HTML. It ends as the same record every surface reads (see ``pictures.py``).
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from langchain_core.tools import InjectedToolCallId

from makker.agent.pictures import FILMS, PICTURES, copy_to_show, model_image_block, record_shown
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
    ) -> str | list[dict[str, Any]]:
        """Show the user a file: a picture (png, jpg, gif, webp, svg), a film
        (mp4, webm) or a page (html).

        Use it for anything a program wrote to a file that the user should see:
        a figure a script or a job saved, an animation, a picture another tool
        made, an interactive figure a library wrote as one HTML file. The file
        is copied into the session, so what the user was shown stays as it was
        when the file is written again. You get a picture back to look at
        yourself. A page opens beside the conversation with its scripts
        running; what it loads from other files beside it is not copied.

        Args:
            path: The file, absolute or relative to the workspace.
            caption: One line that says what it shows.
            view: Set to False when you do not need to look at the picture.

        Returns:
            A line that says it was shown, with the picture when `view` is set.
        """
        source = resolve_agent_path(path, workspace=session.workspace)
        if source is None or not source.is_file():
            return f"ERROR: there is no file {path}."
        try:
            # Off the event loop: a film can be a large copy.
            rel = await asyncio.to_thread(copy_to_show, session, source)
        except (ValueError, OSError) as exc:
            return f"ERROR: {exc}."
        record_shown(session, rel, caption=caption, tool_call_id=tool_call_id, source=source)
        shown = f"Shown to the user: {source.name}."
        if source.suffix.lower() not in PICTURES:
            what = "film" if source.suffix.lower() in FILMS else "page"
            return f"{shown} A {what} is not given to you to look at."
        if not view:
            return shown
        try:
            return [{"type": "text", "text": shown}, model_image_block(source)]
        except Exception:
            return f"{shown} It could not be given to you to look at."

    return show
