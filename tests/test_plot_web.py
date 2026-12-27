"""The web surface renders plots as interactive HTML (WGLMakie + Bonito)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from makker.agent import plot_julia_src as jl
from makker.agent.job_tools import make_job_tools
from makker.agent.plot_julia import (
    make_close_julia_plots_tool,
    make_plot_julia_tool,
    make_recapture_tool,
)
from makker.jobs.manager import Jobs
from makker.julia.session import EvalResult
from makker.julia.warmup import WarmPackage, load_statement
from makker.lab.fakes import FakeJulia
from makker.session import Session
from makker.trace import TraceLog

# What the session's plot server reports as it starts.
STARTED = "__MAKKER_PLOT__ port=51000\n__MAKKER_PLOT__ secret=s3cret\n"


def _session(tmp_path: Path, julia: FakeJulia) -> Session:
    return Session.create(julia=julia, state_root=tmp_path)


async def _call(tool, args: dict) -> str:
    msg = await tool.ainvoke({"type": "tool_call", "name": "plot_julia", "id": "c1", "args": args})
    return str(getattr(msg, "content", msg))


async def test_web_surface_serves_plot_live(tmp_path: Path) -> None:
    # With the session's Bonito server up, a plot is served live (its in-figure
    # widgets work); the recorded artifact is the PNG and a live URL is attached.
    seen: list[str] = []

    async def fake_eval(code: str) -> EvalResult:
        seen.append(code)
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output=STARTED + "[ Info: listening on :9999")
        if "MakkerWebPlots.live(" in code:  # the live render: Cairo saves the poster PNG
            (session.output_dir / "artifacts" / "pres.png").write_bytes(b"PNG")
        return EvalResult(output="")  # render "succeeds"

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    session.base_path = "/restricted/"
    tool = make_plot_julia_tool(session, surface="web")

    result = await _call(tool, {"code": "lines(1:3, 1:3)", "caption": "field", "slot": "pres"})

    assert "live" in result
    # The session's server started, and every URL it gives goes through Makker's own.
    start = next(c for c in seen if "MakkerWebPlots.start_server" in c)
    assert f'proxy_url = "/restricted/live/{session.session_id}/"' in start
    render = next(c for c in seen if "MakkerWebPlots.live(" in c)
    # A page to export to, where CairoMakie cannot draw the scene.
    assert 'pres.png"' in render and 'pres.html"' in render

    log = TraceLog(session.state_dir / "trace.sqlite")
    try:
        artifact = next(ev for ev in log.iter_events() if ev.kind == "artifact")
        assert artifact.payload["mime"] == "image/png"
        assert artifact.payload["path"] == "artifacts/pres.png"
        assert artifact.payload["kind"] == "plot"
        # The live URL is a site-relative path through this session's reverse proxy
        # (see interfaces/server/live.py), not the raw port Bonito bound -- the browser
        # never needs to reach that port directly (it may not be forwarded at all,
        # e.g. behind an SSH tunnel). The proxy resolves the port from session state.
        assert f"/live/{session.session_id}/s3cret/viz/" in (artifact.payload["live_url"] or "")
        assert session.web_plot_port == 51000
    finally:
        log.close()


async def test_plot_setup_heals_after_a_kernel_reset(tmp_path: Path) -> None:
    # The tool memoizes the backend load and the Bonito server, but a kernel
    # reset (`reset_julia`) silently clears both while the Python session keeps
    # the memos. A per-plot state probe must notice and redo the lost setup:
    # without it, every plot after a reset serves into a kernel with no
    # backend and no live-figure registry, forever.
    seen: list[str] = []
    kernel_reset = False

    async def fake_eval(code: str) -> EvalResult:
        seen.append(code)
        if code == jl.plot_state_probe(web=True):
            state = "false,false" if kernel_reset else "true,true"
            return EvalResult(output=f"__MAKKER_PLOT__ state={state}")
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output=STARTED)
        return EvalResult(output="")

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    tool = make_plot_julia_tool(session, surface="web")

    await _call(tool, {"code": "lines(1:3)", "slot": "a"})
    starts = sum("MakkerWebPlots.start_server" in c for c in seen)
    imports = sum(c.strip() == jl.WEB_BACKENDS for c in seen)
    assert starts == 1 and imports == 1

    # A healthy kernel: the probe answers true and nothing is redone.
    await _call(tool, {"code": "lines(1:3)", "slot": "b"})
    assert sum("MakkerWebPlots.start_server" in c for c in seen) == 1
    assert sum(c.strip() == jl.WEB_BACKENDS for c in seen) == 1

    # The kernel resets: the next plot reloads the backend and restarts the server.
    kernel_reset = True
    await _call(tool, {"code": "lines(1:3)", "slot": "c"})
    assert sum("MakkerWebPlots.start_server" in c for c in seen) == 2
    assert sum(c.strip() == jl.WEB_BACKENDS for c in seen) == 2
    assert session.web_plot_port == 51000


async def test_web_plot_without_size_fits_the_panel_hint(tmp_path: Path) -> None:
    # With a canvas-size hint on the session and no explicit size, the figure
    # is fitted to the panel (width floored against squash, height following
    # the panel's aspect); an explicit size from the model still wins outright.
    seen: list[str] = []

    async def fake_eval(code: str) -> EvalResult:
        seen.append(code)
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output=STARTED)
        return EvalResult(output="")

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    session.web_canvas_hint = (800, 920)
    tool = make_plot_julia_tool(session, surface="web")

    await _call(tool, {"code": "lines(1:3)", "slot": "a"})
    routed = next(c for c in seen if "MakkerWebPlots.live(" in c)
    assert "fit = (800, 920)" in routed and "size =" not in routed

    seen.clear()
    await _call(tool, {"code": "lines(1:3)", "slot": "b", "size": [640, 480]})
    routed = next(c for c in seen if "MakkerWebPlots.live(" in c)
    assert "size = (640, 480)" in routed and "fit =" not in routed


async def test_unslotted_plot_replays_onto_its_original_route(tmp_path: Path) -> None:
    # An unslotted plot's live route and its artifact stem must be the same
    # name: a replay derives the route from the record, and only the original
    # route revives the browser view in place (a drifted route shows up as a
    # duplicate view instead).
    from makker.agent.plot_julia import replot_web

    async def fake_eval(code: str) -> EvalResult:
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output=STARTED)
        return EvalResult(output="")

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    tool = make_plot_julia_tool(session, surface="web")
    await _call(tool, {"code": "lines(1:3)"})

    from makker.trace import schema

    artifact = next(e for e in session.trace.iter_events() if e.kind == schema.ARTIFACT)
    routed = next(c for c in session.julia.calls if "MakkerWebPlots.live(" in c)
    stem = str(artifact.payload["path"]).rsplit("/", 1)[-1].rsplit(".", 1)[0]
    assert f'route = "/s3cret/viz/{stem}"' in routed

    session.julia.calls.clear()
    err, url, _size = await replot_web(session, artifact.payload)
    assert err is None
    assert url == f"/live/{session.session_id}/s3cret/viz/{stem}"


async def test_web_plot_ignores_a_degenerate_panel_hint(tmp_path: Path) -> None:
    async def fake_eval(code: str) -> EvalResult:
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output=STARTED)
        return EvalResult(output="")

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    session.web_canvas_hint = (40, 8000)  # nonsense measurement
    tool = make_plot_julia_tool(session, surface="web")
    await _call(tool, {"code": "lines(1:3)", "slot": "a"})
    routed = next(c for c in session.julia.calls if "MakkerWebPlots.live(" in c)
    assert "fit =" not in routed


async def test_web_surface_live_gl_only_records_html_export(tmp_path: Path) -> None:
    # A GL-only scene Cairo can't render yields no poster PNG on the live path; the
    # durable record must then be the static HTML export, not a dead PNG path that
    # would 404 on resume. The live URL is still attached (the live view worked).
    async def fake_eval(code: str) -> EvalResult:
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output=STARTED)
        return EvalResult(output="")  # render "succeeds" but writes no poster PNG

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    tool = make_plot_julia_tool(session, surface="web")

    await _call(tool, {"code": "volume(rand(4, 4, 4))", "caption": "field", "slot": "pres"})

    log = TraceLog(session.state_dir / "trace.sqlite")
    try:
        artifact = next(ev for ev in log.iter_events() if ev.kind == "artifact")
        assert artifact.payload["mime"] == "text/html"
        assert artifact.payload["path"] == "artifacts/pres.html"
        assert f"/live/{session.session_id}/s3cret/viz/" in (artifact.payload["live_url"] or "")
    finally:
        log.close()


async def test_web_surface_static_fallback_when_server_down(tmp_path: Path) -> None:
    # If the Bonito server can't start, plots fall back to a self-contained static
    # HTML export (the camera still works; the in-figure widgets don't).
    seen: list[str] = []

    async def fake_eval(code: str) -> EvalResult:
        seen.append(code)
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output="", error="could not bind port")
        return EvalResult(output="")

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    tool = make_plot_julia_tool(session, surface="web")

    result = await _call(tool, {"code": "lines(1:3, 1:3)", "caption": "field", "slot": "pres"})

    assert ".html" in result
    assert any("MakkerWebPlots.static(" in c for c in seen)

    log = TraceLog(session.state_dir / "trace.sqlite")
    try:
        artifact = next(ev for ev in log.iter_events() if ev.kind == "artifact")
        assert artifact.payload["mime"] == "text/html"
        assert artifact.payload["format"] == "html"
        assert artifact.payload["path"] == "artifacts/pres.html"
        assert artifact.payload["live_url"] is None
    finally:
        log.close()


async def test_web_surface_reports_missing_backend(tmp_path: Path) -> None:
    async def fake_eval(code: str) -> EvalResult:
        if code.strip() == jl.WEB_BACKENDS:
            return EvalResult(output="", error="ArgumentError: Package WGLMakie not found")
        return EvalResult(output="")

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    tool = make_plot_julia_tool(session, surface="web")

    result = await _call(tool, {"code": "lines(1:3, 1:3)"})
    assert "WGLMakie" in result and "Bonito" in result


async def test_tui_surface_still_uses_glmakie(tmp_path: Path) -> None:
    session, seen = _recording(tmp_path)
    tool = make_plot_julia_tool(session)  # default surface = tui

    await _call(tool, {"code": "lines(1:3, 1:3)"})
    assert any(c.strip() == "using GLMakie" for c in seen)
    assert any("MakkerPlots.draw(" in c for c in seen)


def _recording(tmp_path: Path) -> tuple[Session, list[str]]:
    """A session whose Julia records each snippet it is given, answers emptily, and
    saves the pictures it is asked for."""

    seen: list[str] = []

    async def fake_eval(code: str) -> EvalResult:
        seen.append(code)
        if "snapshot(" in code or "recapture(" in code:
            Path(re.search(r'"([^"]+\.png)"', code)[1]).write_bytes(b"PNG")
        return EvalResult(output="")

    return _session(tmp_path, FakeJulia(eval_handler=fake_eval)), seen


async def _recapture(tool, args: dict) -> str:
    msg = await tool.ainvoke(
        {"type": "tool_call", "name": "recapture_julia_plot", "id": "c1", "args": args}
    )
    return str(getattr(msg, "content", msg))


async def test_recapture_on_web_snapshots_the_live_view(tmp_path: Path) -> None:
    """A web recapture must read the browser's canvas, not the native-window registry.

    WGLMakie runs the camera client-side, so the browser is the only place the
    user's current view exists. The GLMakie path consults a registry that only
    native windows populate, so on this surface it finds nothing and reports "no
    interactive window is open" for a plot the user is looking at.
    """

    session, seen = _recording(tmp_path)
    session.web_plot_secret = "s3cret"
    tool = make_recapture_tool(session, surface="web")

    result = await _recapture(tool, {"slot": "pres", "view": False})
    assert "recaptured view" in result
    assert "MakkerWebPlots.snapshot(" in seen[-1]
    assert 'route = "/s3cret/viz/pres"' in seen[-1]  # the slot's live route
    # Without a slot: the figure served last, which Julia knows.
    await _recapture(tool, {"view": False})
    assert "MakkerWebPlots.snapshot(" in seen[-1] and "route =" not in seen[-1]

    log = TraceLog(session.state_dir / "trace.sqlite")
    try:
        artifact = next(ev for ev in log.iter_events() if ev.kind == "artifact")
        # A snapshot, not a "plot": the browser shows it inline rather than pinning
        # another canvas view for every recapture of a plot it already displays.
        assert artifact.payload["kind"] == "snapshot"
    finally:
        log.close()


@pytest.mark.parametrize(
    ("output", "reply"),
    [
        ("__MAKKER_PLOT__ refused=bring it up in the canvas.\n", "bring it up in the canvas."),
        # Nothing is served, or Julia started anew and has not plotted.
        ("", "no live plots in this session to recapture; make one with plot_julia first."),
    ],
)
async def test_a_view_that_cannot_be_read_is_said_and_not_recorded(
    tmp_path: Path, output: str, reply: str
) -> None:
    async def fake_eval(code: str) -> EvalResult:
        return EvalResult(output=output)

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    tool = make_recapture_tool(session, surface="web")
    assert await _recapture(tool, {"slot": "pres", "view": False}) == f"ERROR: {reply}"
    assert not [e for e in session.trace.iter_events() if e.kind == "artifact"]


async def test_a_plot_that_does_not_finish_answers_still_running(tmp_path: Path) -> None:
    # A plot whose Julia does not return (a poster drawn from inside a 3D scene
    # took more than 14 minutes) held the session until the user stopped it.
    finish = asyncio.Event()

    async def fake_eval(code: str) -> EvalResult:
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output=STARTED)
        if "MakkerWebPlots.live(" in code:
            await finish.wait()
            (session.output_dir / "artifacts" / "view.png").write_bytes(b"PNG")
        return EvalResult(output="")

    session = _session(tmp_path, FakeJulia(eval_handler=fake_eval))
    session.jobs = Jobs(tmp_path, session_id=session.session_id, eval_wait=0.2)
    tool = make_plot_julia_tool(session, surface="web")
    wait = {t.name: t for t in make_job_tools(session)}["wait_job"]
    try:
        reply = await asyncio.wait_for(_call(tool, {"code": "viewer()", "slot": "view"}), 10)
        assert reply.startswith("Still running after") and "eval-1: plot_julia" in reply
        # The next Julia tool says so instead of waiting behind it.
        assert (await _call(tool, {"code": "lines(1:3)"})).startswith(
            "ERROR: Julia is still running eval-1"
        )
        finish.set()
        done = await wait.ainvoke(
            {"type": "tool_call", "name": "wait_job", "id": "c2", "args": {"job_id": "eval-1"}}
        )
        assert "served a live interactive plot" in str(done.content)
    finally:
        finish.set()
        await session.jobs.aclose()


async def test_close_julia_plots_on_web_releases_the_live_route(tmp_path: Path) -> None:
    """Closing must unroute the figure, which is what frees what it holds.

    The native path closes GLMakie windows, of which the web surface has none, so
    it reports success while the figure stays routed and in memory.
    """

    session, seen = _recording(tmp_path)
    tool = make_close_julia_plots_tool(session, surface="web")

    await tool.ainvoke(
        {"type": "tool_call", "name": "close_julia_plots", "id": "c1", "args": {"slot": "pres"}}
    )
    assert 'MakkerWebPlots.close_plots("/' in seen[-1] and "/viz/pres" in seen[-1]

    # Closing everything names no route.
    await tool.ainvoke({"type": "tool_call", "name": "close_julia_plots", "id": "c2", "args": {}})
    assert "MakkerWebPlots.close_plots(;" in seen[-1]


async def test_close_julia_plots_on_tui_still_closes_native_windows(tmp_path: Path) -> None:
    session, seen = _recording(tmp_path)
    tool = make_close_julia_plots_tool(session)  # default surface = tui

    await tool.ainvoke({"type": "tool_call", "name": "close_julia_plots", "id": "c1", "args": {}})
    assert "MakkerPlots.close_windows" in seen[-1]


async def test_recapture_on_tui_still_uses_the_native_window(tmp_path: Path) -> None:
    """The GLMakie path is the right one off the web surface and must stay put."""

    session, seen = _recording(tmp_path)
    tool = make_recapture_tool(session)  # default surface = tui

    await _recapture(tool, {"slot": "pres", "view": False})
    assert 'MakkerPlots.recapture(; key = "pres"' in seen[-1]


async def test_web_surface_loads_the_warm_package_before_it_serves(tmp_path: Path) -> None:
    # Session warm-up loads the warm package too, but in the background: relying on
    # that makes an early plot race it. Loading through the same statement warm-up
    # uses means whichever gets there first establishes the baked load order.
    seen: list[str] = []

    async def fake_eval(code: str) -> EvalResult:
        seen.append(code)
        if "MakkerWebPlots.start_server" in code:
            return EvalResult(output=STARTED)
        return EvalResult(output="")

    session = Session.create(julia=FakeJulia(eval_handler=fake_eval), state_root=tmp_path)
    session.warm = WarmPackage("MakkerFakeSim", "FakePkg")  # as the start makes it
    tool = make_plot_julia_tool(session, surface="web")

    await _call(tool, {"code": "lines(1:3, 1:3)", "slot": "pres"})

    expected = load_statement("MakkerFakeSim")
    load = next(i for i, c in enumerate(seen) if c.strip() == expected)
    serve = next(i for i, c in enumerate(seen) if "MakkerWebPlots.live(" in c)
    assert load < serve
