"""A browser window on a sample's session, for the tasks about pages (``needs_browser``).

The agent uses a page in the window that has the chat open (``agent/pages.py``), so
such a sample gets one: its session is served as ``makker web`` serves it, and the web
UI is opened in a Chrome no one sees. That takes a development install (Playwright and
the built web UI) and Chrome on the machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import socket
from collections.abc import AsyncIterator, Iterator, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from makker.session import Session
    from makker.session_host import SessionHost

_OPENS_WITHIN_S = 60


@contextlib.asynccontextmanager
async def in_browser(host: SessionHost) -> AsyncIterator[None]:
    """The web UI on the session of ``host``, open until the end of the block."""
    import uvicorn
    from playwright.async_api import async_playwright

    from makker.interfaces.server.app import create_app
    from makker.interfaces.server.manager import SessionManager
    from makker.paths import workspace_root

    async def this_session(**_asked: Any) -> SessionHost:
        return host

    manager = SessionManager(host_factory=this_session)
    await manager.create()
    token = secrets.token_urlsafe(32)

    class Embedded(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self) -> Iterator[None]:  # Ctrl+C is Inspect's
            yield

    app = create_app(manager, token=token, local_only=True)
    # Without its lifespan, whose end would close the session the scorers still read.
    server = Embedded(uvicorn.Config(app, log_level="error", lifespan="off"))
    sock = socket.create_server(("127.0.0.1", 0))
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    folder = str(workspace_root())
    # What a tab keeps to come back to its chat after a reload.
    tab = {"launch": folder, "project": folder, "session": host.session_id}
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel="chrome")
            page = await browser.new_page(viewport={"width": 1400, "height": 900})
            keep = f"sessionStorage.setItem('makker.tab', {json.dumps(json.dumps(tab))})"
            await page.add_init_script(f"if (window === top) {keep}")  # not in the pages shown
            await page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/?token={token}")
            async with asyncio.timeout(_OPENS_WITHIN_S):
                while host.session.ask_window is None:
                    await asyncio.sleep(0.05)
            yield
            await browser.close()
    finally:
        server.should_exit = True
        await serving


async def check_page(session: Session, check: Mapping[str, str]) -> dict[str, Any]:
    """What ``script`` came to on ``page``, a file of the workspace as the agent left it:
    the window's answer, or ``{"refused": why}``."""
    from makker.agent.pictures import copy_to_show, record_shown

    source = session.workspace / check["page"]
    if not source.is_file():
        return {"refused": f"there is no {check['page']}"}
    shown = copy_to_show(session, source)
    record_shown(session, shown, caption="", tool_call_id=None, source=source)
    ask = session.ask_window
    answer = await ask({"file": str(source), "script": check["script"]}) if ask else None
    if answer is None:
        return {"refused": "the window was gone"}
    return {key: answer.get(key) for key in ("refused", "error", "value", "reported")}
