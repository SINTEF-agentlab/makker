"""A minimal Makker plugin, end to end.

This example wires a toy library and tools into the agent to show the
extension seam in one place: a ``Plugin`` that brings the Julia package
``DemoSim``, and a web ``Plugin`` that adds two tools, an interactive WGLMakie
plot served as self-contained HTML (the non-trivial bit) and a UI action. Both
are made here and handed to each session, so it doubles as a template for
adding a package and tools of your own, or for embedding the agent in another
application.

It serves the bundled web UI, so the interactive plot lands in the canvas and the
UI action shows as a note (a host app can consume it instead through
``window.onMakkerUi``). Run it with ``python examples/demo-app/demo.py`` (the web
stack ships in the core install). The first run instantiates the Julia env, then
the app is served at http://127.0.0.1:8742.
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

from langchain_core.tools import tool

from makker.julia import prepared
from makker.plugins.base import JuliaPackages, Plugin
from makker.session import Session
from makker.trace import schema

DEMO_DIR = Path(__file__).resolve().parent
JULIA_ENV = DEMO_DIR / "julia_env"
WORKSPACE = DEMO_DIR / "workspace"

_PROMPT_FRAGMENT = (
    "This app runs DemoSim, a toy library with one function, "
    "`DemoSim.response(p; n)`, returning `(; x, y)` for a damped sinusoid whose "
    "frequency scales with the parameter `p`. To show the user a figure, call "
    "`plot_response(p)`; it renders an interactive plot they can rotate and zoom. "
    "To move the parameter control in their interface, call `set_param(p)`. The "
    "user can also move that control themselves, which you will be told about."
)

DEMO_PLUGIN = Plugin(
    name="demo",
    title="DemoSim",
    hints="A toy example simulator exposing one function, DemoSim.response(p).",
    julia=JuliaPackages(env=JULIA_ENV, imports=("DemoSim",), package="DemoSim"),
)


def _make_set_param_tool(session: Session):
    @tool
    async def set_param(p: float) -> str:
        """Move the parameter control on the user's interface to ``p``."""
        session.trace.append(schema.UI_COMMAND, {"action": "set_param", "payload": {"p": p}})
        return f"Set the parameter control to p = {p}."

    return set_param


def _make_plot_tool(session: Session):
    @tool
    async def plot_response(p: float) -> str:
        """Plot DemoSim.response(p) as an interactive figure embedded in the app."""
        rel = f"artifacts/demo-{uuid4().hex[:8]}.html"
        target = session.output_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        result = await session.julia.eval(_export_snippet(p, target))
        if result.error:
            return f"ERROR: {result.error}"
        session.trace.append(
            schema.ARTIFACT,
            schema.artifact_payload(
                path=rel, mime="text/html", caption=f"DemoSim response (p={p})"
            ),
        )
        return f"Plotted the interactive response for p = {p}."

    return plot_response


def _export_snippet(p: float, target: Path) -> str:
    """Julia to render DemoSim.response(p) with WGLMakie and export it as HTML."""
    return (
        "begin\n"
        "    using DemoSim, WGLMakie, Bonito\n"
        f"    local d = DemoSim.response({float(p)})\n"
        "    local fig = WGLMakie.lines(d.x, d.y)\n"
        f'    Bonito.export_static(raw"{target.as_posix()}", Bonito.App(fig))\n'
        '    "ok"\n'
        "end"
    )


def demo_plugin() -> Plugin:
    """The web plugin for the demo: an interactive-plot tool and a UI control."""
    return Plugin(
        name="demosim-web",
        tools=(_make_set_param_tool, _make_plot_tool),
        hints=_PROMPT_FRAGMENT,
        surfaces=("web",),
    )


def create_demo_app(token: str | None = None):
    """Build the demo server: the standard app and bundled UI, running DemoSim.

    ``token`` is the one every request must carry (see the server interface
    docs); ``None`` lets anyone who reaches the port in.
    """
    from makker.interfaces.server.app import create_app
    from makker.interfaces.server.manager import SessionManager
    from makker.session_host import SessionHost

    WORKSPACE.mkdir(exist_ok=True)

    async def host_factory(*, model, approval_mode, workspace=None, resume, session_id, plugins=()):
        # The demo always runs DemoSim in its own folder, ignoring the requested
        # workspace; a real deployment would honour it.
        return await SessionHost.start(
            model=model,
            approval_mode=approval_mode,
            workspace=WORKSPACE,
            surface="web",
            plugins=[DEMO_PLUGIN, demo_plugin(), *plugins],
            resume=resume,
            session_id=session_id,
        )

    # Serve the bundled web UI; every session has DemoSim. The interactive plot
    # the agent produces is pinned in the canvas, and a `set_param` UI action
    # shows as a note.
    return create_app(SessionManager(host_factory=host_factory), token=token)


def ensure_env() -> None:
    """Make the demo's Julia environment: a copy of DemoSim's, prepared on this
    machine the first time."""

    print("Preparing the demo Julia env (this can take a while)...")
    prepared.project_env(WORKSPACE, [DEMO_PLUGIN])


def main() -> int:
    try:
        import uvicorn
    except ModuleNotFoundError:
        print("The web stack is missing; reinstall Makker (or `uv sync`).", file=sys.stderr)
        return 1
    from makker.interfaces.server.access import server_token

    ensure_env()
    token = server_token()
    print(f"Demo app: open http://127.0.0.1:8742/?token={token}")
    uvicorn.run(create_demo_app(token), host="127.0.0.1", port=8742)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
