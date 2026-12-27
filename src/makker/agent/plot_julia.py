"""Julia plotting tools: capture Makie figures as session artifacts.

Native plotting runs on GLMakie. The tool opens a live window for the user only
when the session can show one (an interactive run with a display); otherwise it
renders offscreen to a PNG. Headless Linux still renders, via the xvfb-wrapped
Julia process (see the kernel). If GLMakie cannot load at all, the tool
returns a clear error rather than degrading to a backend where the native
plotters do not work.

The saved PNG is downscaled and returned to the model as a multimodal image block
(``view=True``, the default), so the agent sees the plot it just made before it says
what the plot shows.

On the web surface, figures render in the browser with WGLMakie. They are served
live from a per-session Bonito server when it can start, so a figure's in-figure
widgets (a timestep slider, a field selector) run their Julia callbacks and update
the view; if the server can't start, a self-contained static HTML export is
embedded instead (camera control still works, the widgets do not).

This module is the orchestration: it loads the backend, calls the ``Makker`` Julia
package that draws and serves the figure (through ``plot_julia_src``), records the
artifact, and builds the model-facing reply.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import socket
import sys
import uuid
from pathlib import Path
from typing import Annotated, Any

from langchain_core.tools import InjectedToolCallId

from makker.agent import plot_julia_src as jl
from makker.agent.job_tools import bounded, julia_busy
from makker.agent.pictures import model_image_block
from makker.agent.tool_output import error_reply_tool
from makker.julia.session import EvalResult
from makker.paths import workspace_root
from makker.session import Session
from makker.surfaces import renders_in_browser
from makker.trace.schema import ARTIFACT, artifact_payload

_SLOT_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

_INVALID_SLOT = "ERROR: invalid slot name (use letters, digits, '.', '_', '-'; max 64 characters)."


def _resolve_slot(slot: str | None) -> tuple[str | None, str | None]:
    """Validate an optional slot, returning ``(clean slot, error)``.

    A missing slot is fine (``(None, None)``); a malformed one returns the error
    string the tool should reply with, so each tool does one check instead of two.
    """
    if not slot:
        return None, None
    slot = slot.strip()
    if not slot or not _SLOT_RE.match(slot):
        return None, _INVALID_SLOT
    return slot, None


def _truncate(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "..."


async def _load_plot_backend(session: Session) -> str | None:
    """Load GLMakie and the capture helpers into the REPL once per session.

    Returns an error string, or ``None`` on success. The error is actionable when
    GLMakie can't load: the tool drives GLMakie for everything, so without it
    plotting is unavailable here.
    """

    helper = await _load_agent_runtime(session)
    if helper is not None:
        return helper

    gl = await session.julia.eval("using GLMakie")
    if gl.error:
        return (
            "ERROR: GLMakie could not load in this session's Julia environment, so "
            "plotting is unavailable here. On a headless Linux server install xvfb "
            "(Makker auto-detects it) or a GL driver; otherwise `makker doctor` checks "
            f"the environment. Julia said: {_truncate(gl.error, 300)}"
        )

    return None


async def _load_agent_runtime(session: Session) -> str | None:
    """Load the capture helpers (``Makker.MakkerPlots``), through the same
    statement the session's warm-up uses.

    They ship precompiled, so this only pays load latency, but the order the packages
    load in decides how much of that precompilation survives: a pkgimage is valid only
    for the world it was baked in, and pulling the shared package in ahead of a
    plugin's rebuilds the parts of the bake that were inferred through a method the
    plugin's package brings. Warm-up normally gets here first; a plot requested before it
    finishes must not establish a different order.

    The warm package only makes this fast: when it cannot be loaded, ``session.warm``
    loads the helpers without it and the plot is made all the same.
    """

    loaded = await session.warm.load(session.julia)
    if loaded.error:
        return f"ERROR: failed to load Makker plot helpers: {loaded.error}"
    return None


async def _load_web_plot_backend(session: Session) -> str | None:
    """Load the web plotting backends once: WGLMakie + Bonito, plus GLMakie.

    The web surface builds and renders figures with WGLMakie. The shared
    runtime also loads GLMakie for native captures, for the poster of a 3D figure
    and for packages whose plotters use GLMakie extensions. CairoMakie draws the
    other posters.
    """

    # The live figures are held by Makker.MakkerPlots, so this surface needs the
    # helpers just as the native one does, and before the backends so that the order
    # the packages load in is the one they were baked in.
    helper = await _load_agent_runtime(session)
    if helper is not None:
        return helper

    # `using` binds Makie's names into Main as the native path's `using GLMakie` does,
    # so plot code works whether or not the session's warm-up got that far.
    loaded = await session.julia.eval(jl.WEB_BACKENDS)
    if loaded.error:
        return (
            "ERROR: interactive web plots need WGLMakie + Bonito in this session's Julia "
            "environment, which did not load. `makker doctor` checks the environment. "
            f"Julia said: {_truncate(loaded.error, 300)}"
        )
    # For packages whose plotters use GLMakie extensions.
    await session.julia.eval(jl.IMPORT_GLMAKIE)
    # Two methods of Makie's are replaced, once per session and before any figure is
    # built. When one moves upstream its replacement stops applying silently, and the
    # only symptom is a mouse button that no longer works in the browser.
    repaired = await session.julia.eval(jl.call("MakkerWebPlots.repair_picking!"))
    for name in ("open_screen", "pick"):
        outcome = jl.reported(repaired.output, name)
        if outcome != "ok":
            print(
                f"warning: Makie's {name!r} method could not be replaced; clicking in a "
                f"live plot may not respond ({_truncate(outcome or repaired.error, 200)})",
                file=sys.stderr,
            )
    return None


def _free_port() -> int:
    """Pick a free localhost TCP port for the session's Bonito server."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _start_live_server(session: Session) -> str | None:
    """Start the session's Bonito server (idempotent); why it failed, or ``None``.

    Records the port the ``/live/...`` proxy dials and the secret the figure
    routes carry, both as the server reports them: an existing server keeps its
    own. Every URL it hands the browser begins with ``proxy_url``: the ``/live/...``
    reverse proxy, behind ``base_path`` where an SSO wrapper serves the UI, so that
    the browser needs no way to the port itself (an SSH, VS Code or Docker port
    forward only knows about the app's own).
    """
    started = await session.julia.eval(
        jl.call(
            "MakkerWebPlots.start_server",
            _free_port(),
            proxy_url=f"{(session.base_path or '').rstrip('/')}/live/{session.session_id}/",
            secret=secrets.token_urlsafe(18),
        )
    )
    port = jl.reported(started.output, "port")
    secret = jl.reported(started.output, "secret")
    if started.error or port is None or secret is None:
        return started.error or "the server did not report a port"
    session.web_plot_port = int(port)
    session.web_plot_secret = secret
    return None


def _reply(summary: str, png_path: Path, view: bool) -> str | list[dict[str, Any]]:
    """The model-facing reply: the summary alone, or summary plus the downscaled
    image when ``view`` asked to see it. Vision is best-effort and never fails the
    plot, so an image that can't be encoded degrades to a noted text reply.
    """

    if not view:
        return summary
    try:
        image = model_image_block(png_path)
    except Exception as exc:
        return f"{summary}; (could not attach image for viewing: {exc})"
    return [{"type": "text", "text": summary}, image]


def _finalize(
    session: Session,
    *,
    path: str,
    summary: str,
    caption: str,
    slot: str | None,
    view: bool,
    kind: str = "plot",
    **payload: Any,
) -> str | list[dict[str, Any]]:
    """Record a figure's artifact at ``path`` and build the reply (text, or text plus the
    picture when ``view``).

    ``kind`` routes the browser: ``"plot"`` pins a canvas view, anything else
    (a recapture's ``"snapshot"``) shows inline. The picture is the artifact, or the
    ``poster`` of a page.
    """
    session.trace.append(
        ARTIFACT,
        artifact_payload(
            path=path,
            caption=caption or slot or path.rsplit("/", 1)[-1],
            slot=slot,
            kind=kind,
            **payload,
        ),
    )
    return _reply(summary, session.output_dir / (payload.get("poster") or path), view)


def _saved(session: Session, lead: str, path: str, *parts: str) -> str:
    """The reply's line for a picture saved at ``path``, as the project names it."""
    shown = session.output_dir / path
    with contextlib.suppress(ValueError):
        shown = shown.relative_to(session.workspace or workspace_root())
    return "; ".join([f"{lead} {shown.as_posix()}", *parts])


async def _draw_in_browser(
    session: Session,
    code: str,
    plot_id: str,
    *,
    live: bool,
    route_suffix: str = "",
    **options: Any,
) -> tuple[EvalResult, str | None]:
    """Run plotting code for the web surface: the result, and the figure's live URL.

    Without a server to serve it ``live``, the figure is exported as a page that stands
    alone. The URL is a site-relative path, not the ``127.0.0.1:<port>`` Bonito listens
    on: the browser reaches the figure through this app server's ``/live/...`` proxy
    (``interfaces/server/live.py``), on the one port that whatever forwards the
    connection (an SSH tunnel, VS Code or Cursor remote, Docker) already knows about.
    """
    stem = session.output_dir / "artifacts" / plot_id
    options |= {"png": Path(f"{stem}.png"), "html": Path(f"{stem}.html")}
    url = None
    if live:
        route = jl.viz_route(f"{plot_id}{route_suffix}", session.web_plot_secret or "")
        url = f"/live/{session.session_id}{route}"
        options["route"] = route
    function = "MakkerWebPlots.live" if live else "MakkerWebPlots.static"
    result = await session.julia.eval(jl.call(function, code, **options))
    note_live_routes(session, result.output)
    return result, url


def _finalize_web(
    session: Session,
    plot_id: str,
    result: EvalResult,
    *,
    live_url: str | None,
    slot: str | None,
    view: bool,
    **payload: Any,
) -> str | list[dict[str, Any]]:
    """Record the interactive plot, which the browser embeds, and build the reply.

    What lasts is the PNG of a figure served live, and otherwise the page it was
    exported as: a figure without a server always has one, and a live one has it where
    its poster could not be drawn, so that no record names a file that is not
    there. The PNG, when there is one, is also the poster and what ``view`` returns.
    """
    png = f"artifacts/{plot_id}.png"
    poster = png if (session.output_dir / png).exists() else None
    picture = bool(live_url and poster)
    path = png if picture else f"artifacts/{plot_id}.html"
    summary = "served a live interactive plot" if live_url else "rendered an interactive plot"
    summary += f" ({path})" + (f"; slot={slot}" if slot else "")
    return _finalize(
        session,
        path=path,
        summary=summary,
        mime="image/png" if picture else "text/html",
        format="png" if picture else "html",
        slot=slot,
        view=view and poster is not None,
        poster=poster,
        live_url=live_url,
        size_px=_parse_size(result.output, "size"),
        authored_px=_parse_size(result.output, "authored"),
        **payload,
    )


def note_live_routes(session: Session, output: str | None) -> None:
    """Keep the routes the kernel reported it still serves: a replay offers a live view
    only of a figure that still exists; the rest show their posters."""
    routes = jl.reported(output, "live_routes")
    if routes is not None:
        session.live_routes = set(routes.split())


def _parse_size(output: str | None, name: str) -> list[int] | None:
    """A figure's reported pixel size: the ``size`` it has, or the ``authored`` one its
    code built it at."""
    size = jl.reported(output, name)
    return [int(n) for n in size.split("x")] if size else None


def _panel_fit(session: Session) -> list[int] | None:
    """The browser canvas panel's size from the client's hint, or ``None``
    without a plausible one (no client yet, or a degenerate measurement),
    which leaves the figure's authored size untouched. The fit rule itself
    is ``fit_target`` in ``web_plots.jl``.
    """
    hint = session.web_canvas_hint
    if not hint:
        return None
    w, h = hint
    if not (100 <= w <= 8192 and 100 <= h <= 8192):
        return None
    return [w, h]


def _plot_id_of(payload: dict[str, Any]) -> str:
    """A recorded plot's route identity: its slot, else its file stem.

    The tool routes a slotted plot on its slot and an unslotted one on
    ``plot-<id>`` (the artifact file stem), so replaying through the same rule
    lands on the same route and the browser view revives in place.
    """
    slot = payload.get("slot")
    if slot:
        return str(slot)
    rec = str(payload.get("path") or "")
    return rec.rsplit("/", 1)[-1].rsplit(".", 1)[0]


# How long a re-fit may hold the kernel. Evals serialize on one lock and have no
# deadline of their own, which is right for work the user asked for (a simulation
# may run for an hour) and wrong for this. A re-fit is cosmetic and nobody waits
# on its result, so an eval that wedges here would hold the lock and every later
# turn would sit silent behind it. With a deadline the view simply stays scaled,
# which is the fallback the client already renders; cancelling interrupts the
# eval in Julia and frees the lock.
REFIT_TIMEOUT_S = 20.0
# How often a re-fit checks whether the kernel has come free.
_IDLE_POLL_S = 0.25
# The newest re-fit asked of each view (session, route): one still waiting for the
# kernel when a newer one arrives is dropped, since only the last size matters.
_latest_refit: dict[tuple[int, str], object] = {}


async def refit_web(
    session: Session, route_id: str, size: list[int], authored: list[int] | None = None
) -> tuple[str | None, list[int] | None]:
    """Resize a live figure's served layout in place; ``(error, echoed size)``.

    The cheap sibling of ``replot_web`` for a view whose frame changed size:
    no code re-runs and the figure's state (camera, widget values) is kept.
    A resize in the browser relies on the served page telling Julia, which is
    measurably unreliable; one here is pushed to every view that is connected.
    Bounded by ``REFIT_TIMEOUT_S``: cosmetic work must never wedge a session.

    The re-fit waits for the kernel to be idle and only then starts, so that
    deadline times the resize itself. Queued behind other evals, it counted
    their time too, and so could expire just as the resize began: cancelling
    then interrupts Julia mid-resize, for nothing. Waiting is checked and the
    eval entered in one step (no await in between), so nothing can queue ahead.
    A view resized again while its re-fit waits drops the older one, so a run
    with many resizes leaves one re-fit for the end of it, at the latest size.
    """

    route = jl.viz_route(route_id, session.web_plot_secret or "")
    call = jl.call_if_loaded("MakkerWebPlots.refit", route, size, authored or size)
    view = (id(session), route_id)
    mine = _latest_refit[view] = object()
    try:
        while getattr(session.julia, "busy", False):
            await asyncio.sleep(_IDLE_POLL_S)
            if _latest_refit.get(view) is not mine:
                return "a newer resize of this view replaced it", None
        try:
            result = await asyncio.wait_for(session.julia.eval(call), REFIT_TIMEOUT_S)
        except TimeoutError:
            return "the resize did not finish in time", None
    finally:
        if _latest_refit.get(view) is mine:
            del _latest_refit[view]
    if result.error:
        return f"the resize failed: {_truncate(result.error, 200)}", None
    echoed = _parse_size(result.output, "size")
    if echoed is None:
        return "no live figure on that route", None
    return None, echoed


async def replot_web(
    session: Session,
    payload: dict[str, Any],
    *,
    route_suffix: str = "",
    record: bool = True,
    fit_to: list[int] | None = None,
) -> tuple[str | None, str | None, list[int] | None]:
    """Re-run a recorded plot's code through the live web path; ``(error, url, size)``.

    ``payload`` is the plot's artifact payload from the trace (the server looks
    it up there — recorded code only, never code a client sent). With ``record``
    the figure re-serves on its original route and the artifact is re-finalized,
    so the side-output flush delivers a fresh ``viz`` and the browser view
    revives in place (the regenerate button). With ``record=False`` the figure
    serves on ``route_suffix``'s separate route and only the live URL is
    returned — an independent, ephemeral view for a popout window.

    ``fit_to`` is a panel the client measured (the popup window on a popout);
    the replay fits the figure to it by the same rule as a fresh plot, never
    a raw resize that could crush a wide layout into a small window. Without
    one, the replay fits to the session's panel hint the way a fresh plot
    does. The returned size is the figure's *echoed* real size; presentation
    must trust the echo, never the request.

    The code replays into the current kernel state: variables it used may have
    changed or be gone after a restart, so a failure is reported, not hidden.
    """

    code = str(payload.get("source_code") or "")
    if not code:
        return "this plot has no recorded code to re-run", None, None
    err = await _load_web_plot_backend(session)
    if err is not None:
        return err, None, None
    # Idempotent: an existing server answers with its real port, a fresh kernel
    # gets one started. Either way the reverse proxy learns where to dial.
    reason = await _start_live_server(session)
    if reason is not None:
        reason = _truncate(reason, 200)
        return f"the session's live plot server is unavailable ({reason})", None, None

    plot_id = _plot_id_of(payload)
    result, live_url = await _draw_in_browser(
        session,
        code,
        plot_id,
        live=True,
        route_suffix=route_suffix,
        fit=fit_to if fit_to is not None else _panel_fit(session),
        poster=record,
    )
    if result.error:
        return f"the plot code failed when re-run: {_truncate(result.error, 300)}", None, None
    if record:
        _finalize_web(
            session,
            plot_id,
            result,
            live_url=live_url,
            caption=str(payload.get("caption") or ""),
            slot=payload.get("slot"),
            source_code=code,
            view=False,
        )
    return None, live_url, _parse_size(result.output, "size")


def make_plot_julia_tool(session: Session, *, surface: str | None = None):
    web = renders_in_browser(surface or session.surface)
    backend_loaded = False  # one-shot memo: the backend loads once per session
    live = False  # whether the session's Bonito server is up
    warned_no_live = False  # so a persistent server failure warns once, not per plot

    async def ensure_ready() -> str | None:
        """Load the backend on first use; return an error string if it can't load.

        On the web surface this also starts the session's Bonito server, so plots
        are served live (their in-figure widgets work). Starting the server is
        retried on each plot until it succeeds, so a transient failure (e.g. the
        picked port was grabbed in the race before Bonito bound it) doesn't disable
        live serving for the rest of the session; until it succeeds, plots render
        via the static export (a warning, not an error)."""
        nonlocal backend_loaded, live, warned_no_live
        if backend_loaded:
            # The memos outlive the kernel: a reset (`reset_julia`) silently
            # clears the backend and the Bonito server while the Python session
            # keeps both flags, so probe and redo whatever the kernel lost.
            probe = await session.julia.eval(jl.plot_state_probe(web))
            loaded, _, serving = (jl.reported(probe.output, "state") or "").partition(",")
            backend_loaded = loaded == "true"
            if serving != "true":
                live = False
                session.forget_live_plots()
        if not backend_loaded:
            loader = _load_web_plot_backend if web else _load_plot_backend
            err = await loader(session)
            if err is not None:
                return err  # don't latch: a fixable load failure can be retried
            backend_loaded = True
        if web and not live:
            reason = await _start_live_server(session)
            live = reason is None
            if reason is not None and not warned_no_live:
                warned_no_live = True
                print(
                    f"warning: live plot serving unavailable ({_truncate(reason, 200)}); "
                    "falling back to static interactive exports.",
                    file=sys.stderr,
                )
        return None

    @error_reply_tool
    async def plot_julia(
        code: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
        caption: str = "",
        size: list[int] | None = None,
        dpi: int | None = None,
        slot: str | None = None,
        view: bool = True,
        window: bool = True,
    ) -> str | list[dict[str, Any]]:
        """Run Julia code that draws a figure, show the figure to the user, and return it to
        you as a picture. The tool chooses the Makie backend, so the code does not activate
        one, and it takes whatever figure the code makes or displays: call a package's own
        plotting function or build a `Figure` as you normally would.

        Args:
            code: The plotting code.
            caption: One line that says what the figure shows.
            slot: A name for this figure. Drawing with the same slot again updates it in
                place; another slot is another figure.
            size: (width, height) in pixels. Leave it unset unless the user asked for a
                size, since the figure otherwise fits their panel.
            dpi: The saved picture's DPI.
            view: False when you do not need the picture back.
            window: False to save the picture without showing the user a live figure.
        """
        if size is not None and (len(size) != 2 or not all(int(n) > 0 for n in size)):
            # A bad size used to raise IndexError further down, which ended the turn.
            return f"ERROR: size must be [width, height] in pixels, got {size!r}."

        if busy := julia_busy(session):
            return busy
        return await bounded(
            session,
            "plot_julia",
            lambda _write: draw(code, tool_call_id, caption, size, dpi, slot, view, window),
        )

    async def draw(
        code: str,
        tool_call_id: str,
        caption: str,
        size: list[int] | None,
        dpi: int | None,
        slot: str | None,
        view: bool,
        window: bool,
    ) -> str | list[dict[str, Any]]:
        """Make the plot `plot_julia` asked for; its reply."""
        err = await ensure_ready()
        if err is not None:
            return err

        safe_slot, slot_err = _resolve_slot(slot)
        if slot_err:
            return slot_err

        # The plot id is the artifact file stem, so the plot's live route and
        # its recorded path agree: a replay derives the route from the record,
        # and only the same route revives the browser view in place.
        plot_id = safe_slot or f"plot-{uuid.uuid4().hex[:12]}"
        rel_path = f"artifacts/{plot_id}.png"
        abs_path = session.output_dir / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        about = {
            "caption": caption,
            "tool_call_id": tool_call_id,
            "slot": safe_slot,
            "source_code": code,
            "view": view,
        }

        if web:
            # Without an explicit size, fit the figure to the browser panel (the
            # client keeps the session's hint fresh): full-size text at the
            # panel's own size, width floored against squashing a wide layout.
            fit = _panel_fit(session) if size is None else None
            result, live_url = await _draw_in_browser(
                session, code, plot_id, live=live, size=size, fit=fit
            )
            if result.error:
                return f"ERROR: {result.error}"
            return _finalize_web(session, plot_id, result, live_url=live_url, **about)

        open_window = window and session.open_windows
        result = await session.julia.eval(
            jl.call(
                "MakkerPlots.draw",
                code,
                path=abs_path,
                size=size,
                dpi=dpi,
                window=plot_id if open_window else None,
            )
        )
        if result.error:
            return f"ERROR: {result.error}"

        extra: list[str] = []
        if safe_slot:
            extra.append(f"slot={safe_slot}")
        if size is not None:
            extra.append(f"size={size[0]}x{size[1]}")
        if open_window and jl.reported(result.output, "no_screen"):
            extra.append("no window: GLMakie cannot open a screen here")
        elif open_window:
            extra.append("opened window")
        return _finalize(
            session,
            path=rel_path,
            summary=_saved(session, "saved plot to", rel_path, *extra),
            mime="image/png",
            format="png",
            size_px=size,
            dpi=dpi,
            **about,
        )

    return plot_julia


def make_recapture_tool(session: Session, *, surface: str | None = None):
    web = renders_in_browser(surface or session.surface)

    @error_reply_tool
    async def recapture_julia_plot(
        tool_call_id: Annotated[str, InjectedToolCallId],
        caption: str = "",
        view: bool = True,
        slot: str | None = None,
    ) -> str | list[dict[str, Any]]:
        """Take a picture of a live Julia figure as the user has it now, with their rotation,
        zoom and slider positions, and return it to you. It changes nothing.

        Args:
            slot: The figure's slot. Empty means the latest figure.
            caption: One line that says what it shows.
            view: False when you do not need the picture back.
        """
        if busy := julia_busy(session):
            return busy
        safe_slot, slot_err = _resolve_slot(slot)
        if slot_err:
            return slot_err
        rel_path = f"artifacts/recapture-{uuid.uuid4().hex[:12]}.png"
        abs_path = session.output_dir / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)

        if web:
            # The browser owns the current view, so the snapshot comes from the plot's
            # connected live session.
            route = jl.viz_route(safe_slot, session.web_plot_secret or "") if safe_slot else None
            call = jl.call_if_loaded("MakkerWebPlots.snapshot", abs_path, route=route)
        else:
            call = jl.call("MakkerPlots.recapture", key=safe_slot, path=abs_path)
        result = await session.julia.eval(call)
        if result.error:
            return f"ERROR: {result.error}"
        if refused := jl.reported(result.output, "refused"):
            return f"ERROR: {refused}"
        if not abs_path.exists():
            return (
                "ERROR: no live plots in this session to recapture; make one with plot_julia first."
            )

        extra = [f"plot={safe_slot}" if web else f"window={safe_slot}"] if safe_slot else []
        return _finalize(
            session,
            path=rel_path,
            summary=_saved(session, "recaptured view to", rel_path, *extra),
            mime="image/png",
            format="png",
            kind="snapshot",
            caption=caption,
            tool_call_id=tool_call_id,
            slot=None,
            source_code=f"recapture_julia_plot(slot={slot!r})"
            if slot
            else "recapture_julia_plot()",
            view=view,
        )

    return recapture_julia_plot


def make_close_julia_plots_tool(session: Session, *, surface: str | None = None):
    web = renders_in_browser(surface or session.surface)

    @error_reply_tool
    async def close_julia_plots(slot: str | None = None) -> str:
        """Close a live Julia figure by its slot, or every one when the slot is empty. A live
        figure keeps its data in memory until it is closed or drawn again.
        """
        if busy := julia_busy(session):
            return busy
        safe_slot, slot_err = _resolve_slot(slot)
        if slot_err:
            return slot_err
        if web:
            call = jl.close_web_plots_call(safe_slot or "", session.web_plot_secret or "")
        else:
            call = jl.call("MakkerPlots.close_windows", safe_slot or "")
        result = await session.julia.eval(call)
        note_live_routes(session, result.output)
        if result.error:
            return f"ERROR: {result.error}"
        return f"closed plot: {safe_slot}" if safe_slot else "closed all plots"

    return close_julia_plots
