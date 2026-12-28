"""``use_page``: the agent uses a page where the user has it, as the user would.

The page is open beside the conversation in the web UI, so the window that shows the
session does the work: it runs a script on the page and answers with what that
returned, what the page reported and a picture (``webapp/src/canvas/pages.ts``). No
browser is started or looked for.
"""

from __future__ import annotations

import base64
import binascii
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from langchain_core.tools import InjectedToolCallId

from makker.agent.pictures import (
    PAGES,
    copy_to_show,
    model_image_block,
    record_shown,
    save_picture,
)
from makker.agent.tool_output import error_reply_tool
from makker.paths import resolve_agent_path, site_of
from makker.session import Session
from makker.trace.schema import ARTIFACT


async def ask_window(
    session: Session,
    page: str | Path,
    script: str = "",
    *,
    said: str = "",
    tool_call_id: str | None = None,
) -> list[dict[str, Any]]:
    """Have the window run ``script`` on ``page``, a file's full path or an address,
    and give what came of it, after ``said``, as the blocks a tool returns. The picture
    is kept beside the step of ``tool_call_id``. Raises ``ValueError`` where there is no
    window, or it could not."""
    where = {"file": str(page)} if isinstance(page, Path) else {"url": page}
    ask = session.ask_window
    answer = await ask({**where, "script": script}) if ask is not None else None
    if answer is None:
        raise ValueError("no window that can show it has this chat open")
    if refused := answer.get("refused"):
        raise ValueError(refused)
    lines = [said] if said else []
    if (value := answer.get("value")) not in (None, ""):
        lines.append(f"The script returned: {value}")
    if error := answer.get("error"):
        lines.append(f"The script stopped: {error}")
    if at := answer.get("at"):
        lines.append(f"The page is at {at}")
    if reported := answer.get("reported"):
        lines += ["The page reported:", *(f"- {line}" for line in reported)]
    blocks: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(lines) or "Done."}]
    try:
        picture = base64.b64decode(str(answer["picture"]).partition(",")[2], validate=True)
        blocks.append(model_image_block(picture))
    except (KeyError, binascii.Error, OSError):  # none, or not a picture
        blocks[0]["text"] += "\nThere is no picture of it."
        return blocks
    if tool_call_id is not None:
        name = page.name if isinstance(page, Path) else site_of(page) or "Page"
        save_picture(
            session, picture, mime="image/png", caption=name, tool_call_id=tool_call_id, stem="page"
        )
    return blocks


def _show_as_it_is(session: Session, page: Path) -> str:
    """Show ``page`` unless what was last shown of it is the file as it is now; what to
    tell the agent of that."""
    shown = [
        session.output_dir / event.payload["path"]
        for event in session.trace.events_of(ARTIFACT)
        if event.payload.get("kind") == "page" and event.payload.get("linked_from") == str(page)
    ]
    if shown and shown[-1].is_file() and shown[-1].read_bytes() == page.read_bytes():
        return ""
    copy = copy_to_show(session, page)
    record_shown(session, copy, caption="", tool_call_id=None, source=page)
    return "Opened anew, for the file had changed." if shown else "Opened beside the conversation."


def make_use_page_tool(session: Session):
    @error_reply_tool
    async def use_page(
        page: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        script: str = "",
    ) -> str | list[dict[str, Any]]:
        """Use a page beside the conversation, where the user watches: an HTML file, or, when
        the user has the desktop app, a web address. You get what the script returns, the
        errors the page reported and a picture of it. The page is kept from call to call,
        and opened anew when its file has changed.

        Args:
            page: The HTML file, or the address (`https://...`, `http://localhost:8050`).
            script: JavaScript to run on it; `return` what you want to read. To use the page
                as a person would, there are `await click(what)`, `hover(what)`,
                `drag(from, to)`, `set(what, value)` for a field, slider, list or box,
                `key(name)` and `wait(ms)`. `what` is a CSS selector, the words on a control
                or `[x, y]` in the picture. Without a script you only look.
        """
        target: str | Path | None = page
        said = ""
        if site_of(page) is None:
            path = url2pathname(urlsplit(page).path) if page.startswith("file:") else page
            target = resolve_agent_path(path, workspace=session.workspace)
            if target is None or not target.is_file() or target.suffix.lower() not in PAGES:
                return f"ERROR: {page} is neither an HTML file nor a web address."
        try:
            if isinstance(target, Path) and session.ask_window is not None:
                said = _show_as_it_is(session, target)
            return await ask_window(session, target, script, said=said, tool_call_id=tool_call_id)
        except (ValueError, OSError) as exc:
            return f"ERROR: {page} could not be used: {exc}."

    return use_page
