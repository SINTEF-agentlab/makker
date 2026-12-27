"""Integration tests: real Julia + GLMakie via plot_julia.

Three intentional layers:

- ``test_plot_julia_captures_figure_shapes`` and ``..._view_returns_image_blocks``
  exercise *our* capture/view machinery against plain Makie. They don't touch a
  simulator's plotters, so they stay stable across upstream changes; they guard
  the code we own.
- ``test_native_plotters_render_to_png`` is a *canary* over JutulDarcy's own
  plotters: it confirms the end-to-end wiring works today, and it embeds
  JutulDarcy's setup/plotter API, so it will need updating when that API drifts.

Skipped unless the JutulDarcy env is instantiated (the shipped template has no
Manifest). The shared Makker package lives once in ``julia_runtime/`` and is
synced into the env at bootstrap; an in-place instantiate must do the same first.
To run locally:

    uv run python -c "from pathlib import Path; from makker.workspace import \
        sync_shared_julia_package as s; \
        s(Path('src/makker/plugins/bundled/jutuldarcy/julia_env'))"
    julia --project=src/makker/plugins/bundled/jutuldarcy/julia_env \
        -e 'using Pkg; Pkg.instantiate()'
    uv run pytest tests/integration/test_julia_plot_integration.py

Set MAKKER_TEST_JULIA_PROJECT to reuse a prepared JutulDarcy environment.

On headless Linux GLMakie needs a virtual display; the ``plot_display`` fixture
starts a private Xvfb (as production does via ``managed_display``). CI runs these
in the JutulDarcy job of the ``Simulators`` workflow.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import pytest

from makker.agent import plot_julia_src as jl
from makker.agent.plot_julia import make_plot_julia_tool
from makker.display import has_display, managed_display, xvfb_available
from makker.julia.env_setup import manifest_has_package
from makker.julia.session import FIGURES_JL
from makker.julia.warmup import NO_WINDOWS
from makker.kernel import JuliaKernel, KernelConfig
from makker.plugins import environments
from makker.session import Session
from makker.workspace import sync_shared_julia_package

JUTULDARCY = environments.get("jutuldarcy")

JUTULDARCY_ENV = Path(os.environ.get("MAKKER_TEST_JULIA_PROJECT", JUTULDARCY.julia.env))


@pytest.fixture(autouse=True)
def _materialize_shared_package() -> None:
    """Keep the shared Makker package present in the in-place template env.

    It lives once in ``julia_runtime/`` and is copied into an env at bootstrap;
    these tests instantiate the template directly, so sync it here too (idempotent).
    Skipped when the env was never instantiated; those tests skip anyway.
    """
    if (JUTULDARCY_ENV / "Project.toml").exists():
        sync_shared_julia_package(JUTULDARCY_ENV)


@pytest.fixture
def plot_display():
    """A DISPLAY for GLMakie, faithful to production.

    GLMakie needs an OpenGL context; with none, its ``save`` *hard-crashes* the
    Julia process (a GL abort, not a catchable Julia error), surfaced as "the
    Julia kernel exited unexpectedly". Production gives the kernel a private Xvfb
    display via ``display.managed_display``, as the variables that name it;
    the test does the same, so it doesn't depend on the outer process owning one.
    Yields ``None`` when a real display is already present (use the ambient one).
    """

    if has_display():
        yield None
        return
    if not xvfb_available():
        pytest.skip("no display and Xvfb is not available")
    with managed_display() as display:
        yield display


@pytest.fixture(autouse=True)
def stills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where the kernels here save a still picture of what plain Julia code
    displays, as a session's Julia does (``julia_runtime/figures.jl``)."""
    folder = tmp_path / "julia-figures"
    monkeypatch.setenv("MAKKER_FIGURES", str(folder))
    return folder


def _plot_kernel_config(display: dict[str, str] | None, cwd: Path | None = None) -> KernelConfig:
    return KernelConfig(julia_project=JUTULDARCY_ENV, env=display, cwd=cwd, load=(FIGURES_JL,))


def _julia_available() -> bool:
    return shutil.which("julia") is not None


def _gl_ready(env_dir: Path) -> bool:
    """Env is instantiated *and* actually resolved GLMakie."""
    return (
        (env_dir / "Project.toml").exists()
        and (env_dir / "Manifest.toml").exists()
        and manifest_has_package(env_dir, "GLMakie")
    )


def _wgl_ready(env_dir: Path) -> bool:
    """Env is instantiated *and* actually resolved WGLMakie (the web plotting stack)."""
    return (
        (env_dir / "Project.toml").exists()
        and (env_dir / "Manifest.toml").exists()
        and manifest_has_package(env_dir, "WGLMakie")
    )


def _session(julia: JuliaKernel, tmp_path: Path, sid: str) -> Session:
    return Session.create(julia=julia, state_root=tmp_path, session_id=sid)


async def _plot(tool, code: str, slot: str):
    msg = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "plot_julia",
            "id": f"call_{slot}",
            "args": {"code": code, "slot": slot},
        }
    )
    return str(getattr(msg, "content", msg))


pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
async def test_web_warmup_does_not_open_native_screens(plot_display) -> None:
    from makker.julia.warmup import start_warmup

    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        await start_warmup(julia, JUTULDARCY.julia.warm_package, native_plotting=False)
        result = await julia.eval(
            "@assert WGLMakie.Makie.current_backend() === WGLMakie; "
            "@assert isempty(Makker.GLMakie.ALL_SCREENS); nothing"
        )
        assert not result.error, result.error


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
async def test_web_capture_preserves_backend_attributes_and_display_state(
    plot_display, tmp_path: Path
) -> None:
    config = _plot_kernel_config(plot_display)
    async with JuliaKernel(config) as julia:
        loaded = await julia.eval("using Makker")
        assert not loaded.error, loaded.error
        source = Path(__file__).with_name("web_capture.jl")
        result = await julia.eval(f'include(raw"{source.as_posix()}")')
        assert not result.error, result.error
        # The code a tool sends, with Julia's top-level scope and dollar interpolation.
        code = r"""
web_capture_number = 123
web_capture_function(x) = x + web_capture_number
web_capture_literal = "\$ stays literal"
web_capture_figure = WGLMakie.Figure()
WGLMakie.lines!(WGLMakie.Axis(web_capture_figure[1, 1]), 1:3)
display(web_capture_figure)
nothing
"""
        page = {"png": tmp_path / "a.png", "html": tmp_path / "a.html"}
        rendered = await julia.eval(jl.call("MakkerWebPlots.static", code, **page))
        assert not rendered.error, rendered.error
        persisted = await julia.eval(
            "@assert web_capture_function(1) == 124\n"
            '@assert web_capture_literal == "\\$ stays literal"\n'
            '"persistent definitions ok"'
        )
        assert not persisted.error, persisted.error
        failed = await julia.eval(
            jl.call("MakkerWebPlots.static", 'error("expected capture error")', **page)
        )
        assert "expected capture error" in (failed.error or "")
        restored = await julia.eval(
            "@assert !any(d -> d isa Makker.MakkerPlots.WebPlotDisplay, Base.Multimedia.displays)"
        )
        assert not restored.error, restored.error


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
@pytest.mark.parametrize("tests", ["web_views.jl", "web_plots.jl"])
async def test_web_views_and_plots(plot_display, tests: str) -> None:
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        loaded = await julia.eval("using Makker")
        assert not loaded.error, loaded.error
        source = Path(__file__).with_name(tests)
        checked = await julia.eval(f'include(raw"{source.as_posix()}")')
        assert not checked.error, checked.error


@pytest.mark.skipif(
    not _julia_available() or not _gl_ready(JUTULDARCY_ENV),
    reason="Julia and a GLMakie-instantiated jutuldarcy env are required",
)
async def test_a_figures_controls_are_listed_and_set(plot_display) -> None:
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        loaded = await julia.eval("using Makker")
        assert not loaded.error, loaded.error
        source = Path(__file__).with_name("figure_controls.jl")
        checked = await julia.eval(f'include(raw"{source.as_posix()}")')
        assert not checked.error, checked.error


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
async def test_dropped_routes_close_their_pages(plot_display, tmp_path) -> None:
    open_page = (
        "global page = WGLMakie.Bonito.Session(); "
        'Makker.MakkerWebViews.view(page, Makker.MakkerPlots.shown_figure("{}")); nothing'
    )
    page_closed = "@assert WGLMakie.Bonito.isclosed(page)"
    code = "fig = WGLMakie.Figure(); WGLMakie.lines!(WGLMakie.Axis(fig[1, 1]), 1:3); fig"
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        session = _session(julia, tmp_path, "web-drop")
        tool = make_plot_julia_tool(session, surface="web")
        assert "served a live interactive plot" in await _plot(tool, code, "a")
        assert not (await julia.eval(open_page.format("a"))).error
        # A re-plot of the same slot replaces its figure.
        assert "served a live interactive plot" in await _plot(tool, code, "a")
        assert not (await julia.eval(page_closed)).error
        # Eviction past the cap, then closing the remaining plot.
        assert not (await julia.eval("Makker.MakkerWebPlots.LIVE_CAP[] = 1")).error
        assert not (await julia.eval(open_page.format("a"))).error
        assert "served a live interactive plot" in await _plot(tool, code, "b")
        assert not (await julia.eval(page_closed)).error
        assert not (await julia.eval(open_page.format("b"))).error
        close = jl.close_web_plots_call("b", session.web_plot_secret or "")
        assert not (await julia.eval(close)).error
        result = await julia.eval(page_closed + "; @assert isempty(Makker.MakkerPlots.WEB_FIGURES)")
        assert not result.error, result.error
        session.finalize()


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
async def test_web_plot_code_saves_its_own_file(plot_display, tmp_path) -> None:
    """Plot code that saves its figure writes the file, though WGLMakie is active and
    no browser is there to draw it; so does a later save from plain Julia, and a
    film recorded there."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    code = (
        "fig = WGLMakie.Figure(); WGLMakie.lines!(WGLMakie.Axis(fig[1, 1]), 1:3); "
        'WGLMakie.save("saved.png", fig); fig'
    )
    async with JuliaKernel(_plot_kernel_config(plot_display, cwd=workspace)) as julia:
        session = _session(julia, tmp_path, "web-save")
        tool = make_plot_julia_tool(session, surface="web")
        try:
            assert "served a live interactive plot" in await _plot(tool, code, "a")
            later = await julia.eval('WGLMakie.save("later.svg", fig)')
            assert not later.error, later.error
            film = await julia.eval(
                'WGLMakie.record(i -> nothing, fig, "film.mp4", 1:3); '
                "print(WGLMakie.Makie.current_backend())"
            )
            assert not film.error and film.stdout == "WGLMakie", film
        finally:
            session.finalize()
    png = (workspace / "saved.png").read_bytes()
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 1000
    assert "<svg" in (workspace / "later.svg").read_text(encoding="utf-8")
    assert (workspace / "film.mp4").stat().st_size > 1000


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV) or not _gl_ready(JUTULDARCY_ENV),
    reason="Julia and a Makie-instantiated jutuldarcy env are required",
)
async def test_a_plot_is_not_also_a_still_picture(plot_display, tmp_path, stills: Path) -> None:
    """The session's Julia saves a still of a figure that plain code displays. A
    plot tool's code displays its figure too, and that is the plot alone, in the
    browser and natively."""

    def saved() -> int:
        return len(list(stills.glob("*.png")))

    web_code = (
        "fig = WGLMakie.Figure(); WGLMakie.lines!(WGLMakie.Axis(fig[1, 1]), 1:3); display(fig); fig"
    )
    native_code = "fig2 = Figure(); lines!(Axis(fig2[1, 1]), 1:3); display(fig2); nothing"
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        session = _session(julia, tmp_path, "stills")
        try:
            web = make_plot_julia_tool(session, surface="web")
            assert "served a live interactive plot" in await _plot(web, web_code, "a")
            assert saved() == 0
            # The same from plain Julia is a still, and it leaves the live
            # figure the screens it had.
            again = await julia.eval(
                "n = length(fig.scene.current_screens); display(fig); "
                "print(length(fig.scene.current_screens) - n, WGLMakie.Makie.current_backend())"
            )
            assert not again.error and again.stdout == "0WGLMakie", again
            assert saved() == 1

            native = make_plot_julia_tool(session)
            assert "saved plot to" in await _plot(native, native_code, "b")
            # Nor is the figure in GLMakie's window, after the plot or a later call.
            assert not (await julia.eval("1 + 1")).error and saved() == 1
        finally:
            session.finalize()


@pytest.mark.skipif(
    not _julia_available() or not _gl_ready(JUTULDARCY_ENV),
    reason="Julia and a Makie-instantiated jutuldarcy env are required",
)
async def test_a_viewer_a_call_ends_with_is_one_still(plot_display, stills: Path) -> None:
    """A plotter's output object that carries its figure, as JutulDarcy's reservoir
    viewer does, is saved as that figure: once, and by CairoMakie, which leaves no
    screen on it. The viewer can show itself as a picture as well, but only through
    the active backend."""

    def saved() -> int:
        return len(list(stills.glob("*.png")))

    setup = (
        "using JutulDarcy, Jutul, GLMakie; GLMakie.activate!(visible = false)\n"
        "g = CartesianMesh((3, 3, 2), (30.0, 30.0, 6.0))\n"
        "sys = ImmiscibleSystem((LiquidPhase(), VaporPhase()))\n"
        "model = setup_reservoir_model(reservoir_domain(g), sys); nothing"
    )
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        ready = await julia.eval(setup)
        assert not ready.error, ready
        ended = await julia.eval("viewer = plot_reservoir(model)")
        assert not ended.error and saved() == 1, ended
        screens = await julia.eval("print(length(viewer.fig.scene.current_screens))")
        assert screens.stdout == "0", screens
        shown = await julia.eval("again = plot_reservoir(model); display(again); again")
        assert not shown.error and saved() == 2, shown


@pytest.mark.skipif(
    not _julia_available() or not _gl_ready(JUTULDARCY_ENV),
    reason="Julia and a Makie-instantiated jutuldarcy env are required",
)
async def test_a_subagents_julia_opens_no_window(plot_display, stills: Path) -> None:
    """GLMakie makes itself the backend as it is loaded, and would show a figure in a
    window. A 3D one it has begun to draw cannot be saved as a picture either."""
    code = (
        "using GLMakie; fig = Figure(); surface!(Axis3(fig[1, 1]), 1:4, 1:4, rand(4, 4))\n"
        "display(fig); print(Makie.current_backend(), length(GLMakie.ALL_SCREENS))"
    )
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        ready = await julia.eval(NO_WINDOWS)
        assert not ready.error, ready
        shown = await julia.eval(code)
        assert not shown.error and shown.stdout == "CairoMakie0", shown
        assert len(list(stills.glob("*.png"))) == 1


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
async def test_the_plot_server_renders_a_figure_only_for_its_secret(plot_display, tmp_path) -> None:
    """The plot server's port is open to anything on this computer, other users'
    programs included. Only a request naming the session's secret gets a page, and
    without a page there is no widget WebSocket to join."""
    import httpx

    code = "fig = WGLMakie.Figure(); WGLMakie.lines!(WGLMakie.Axis(fig[1, 1]), 1:3); fig"
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        session = _session(julia, tmp_path, "web-secret")
        tool = make_plot_julia_tool(session, surface="web")
        try:
            assert "served a live interactive plot" in await _plot(tool, code, "a")
            server = f"http://127.0.0.1:{session.web_plot_port}"
            secret = session.web_plot_secret
            assert secret and len(secret) >= 24
            async with httpx.AsyncClient(timeout=60) as client:
                assert (await client.get(f"{server}/viz/a")).status_code == 404
                assert (await client.get(f"{server}/not-{secret}/viz/a")).status_code == 404
                page = await client.get(f"{server}{jl.viz_route('a', secret)}")
            assert page.status_code == 200 and "<html" in page.text.lower()
        finally:
            session.finalize()


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
async def test_a_live_figure_opens_while_julia_computes(plot_display, tmp_path) -> None:
    """The plot server answers beside the session's code, which a page needs both to
    open and to follow what the user does in it (tests/test_live_figures.py)."""
    import httpx

    code = """
    fig = WGLMakie.Figure(); WGLMakie.lines!(WGLMakie.Axis(fig[1, 1]), 1:3)
    hovers = WGLMakie.DataInspector(fig).hover_channel
    fig
    """
    compute = "start = time(); while time() - start < {}; sum(sin, 1:10^6); end"
    slow = compute.format(60)
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        session = _session(julia, tmp_path, "web-busy")
        tool = make_plot_julia_tool(session, surface="web")
        try:
            assert "served a live interactive plot" in await _plot(tool, code, "a")
            if (await julia.eval("Makker.MakkerLive.THREAD[] == 0")).output == "true":
                pytest.skip("this Julia cannot give live figures a thread of their own")
            route = jl.viz_route("a", session.web_plot_secret or "")
            # Plot code may compute first what it draws.
            for computes in (julia.eval(slow), _plot(tool, f"{slow}\n{code}", "b")):
                computing = asyncio.create_task(computes)
                await asyncio.sleep(1)
                async with httpx.AsyncClient(timeout=50) as client:
                    page = await client.get(f"http://127.0.0.1:{session.web_plot_port}{route}")
                assert page.status_code == 200 and "<html" in page.text.lower()
                assert not computing.done()
                computing.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await computing
                assert julia.cancel_preserved_state
            # A hover, as the page reports one, is taken up while Julia computes too.
            hover = f"put!(hovers, nothing); {compute.format(1)}; isready(hovers)"
            assert (await julia.eval(hover)).output == "false"
        finally:
            session.finalize()


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
async def test_another_agent_drives_julia_through_the_mcp_server(plot_display, tmp_path) -> None:
    """What another agent does through ``makker mcp serve``, against real Julia: state
    persists between calls, a call that outlasts the wait keeps running and is
    interrupted with the state intact, and a plot links to a live figure that only
    its key opens."""
    import re

    import httpx
    import mcp_types as types
    from mcp import Client

    from makker.interfaces.mcp.runtime import Launch, McpRuntime
    from makker.interfaces.mcp.server import build_server
    from makker.session_host import SessionHost

    async def call(client: Client, tool: str, **arguments: object) -> str:
        result = await client.call_tool(tool, arguments)
        return "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))

    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:

        async def start_host() -> SessionHost:
            return SessionHost(session=_session(julia, tmp_path, "mcp"), agent=None)

        runtime = McpRuntime(Launch(workspace=tmp_path, wait=3), start_host=start_host)
        async with Client(build_server(runtime)) as client:
            await call(client, "run_julia", code="x = 41")
            assert "42" in await call(client, "run_julia", code="x + 1")

            assert "Still running" in await call(client, "run_julia", code="sleep(600)")
            stopped = await call(client, "julia_interrupt")
            assert "Interrupted call-" in stopped and "intact" in stopped
            assert "42" in await call(client, "run_julia", code="x + 1")

            code = "fig = WGLMakie.Figure(); WGLMakie.lines!(WGLMakie.Axis(fig[1, 1]), 1:3); fig"
            plotted = await call(client, "plot_julia", code=code)
            while "Still running" in plotted:  # the first plot loads the plotting stack
                plotted = await call(client, "julia_wait")
            link = re.search(r"Live figure: (\S+)", plotted)
            assert link, plotted
            origin, key = re.match(r"(http://127\.0\.0\.1:\d+)(/[^/]+)/", link[1]).groups()
            async with httpx.AsyncClient(timeout=60) as http:
                page = await http.get(link[1])
                figure = await http.get(origin + re.search(r'src="([^"]+)"', page.text)[1])
                keyless = await http.get(link[1].replace(key, "", 1))
            assert page.status_code == 200
            assert figure.status_code == 200 and "<html" in figure.text.lower()
            assert keyless.status_code == 404


# Every Makie return shape that `_as_figure` must resolve, built from plain Makie so
# the test stays stable across simulator-package changes. `nonfig` is the negative
# case: a non-figure value must NOT capture the (now stale) current figure.
_FIGURE_SHAPES = {
    "returns_figure": "fig = Figure(); lines!(Axis(fig[1, 1]), 1:3); fig",
    "returns_figureaxisplot": "lines(1:3)",
    "returns_tuple": "fig = Figure(); ax = Axis(fig[1, 1]); (fig, ax, lines!(ax, 1:3))",
    "draws_then_nothing": "fig = Figure(); lines!(Axis(fig[1, 1]), 1:3); display(fig); nothing",
    # Run as at the prompt: a macro of a package the code loads itself is there.
    "loads_its_macro": (
        "using Printf\n"
        'fig = Figure(); lines!(Axis(fig[1, 1], title = @sprintf("%.1f", 1)), 1:3); fig'
    ),
    # A plotter that returns its figure inside a wrapper, the shape JutulDarcy's
    # plot_reservoir has (Jutul's PlotExplorerOutput), mimicked with a NamedTuple so
    # the case needs no simulator package. It leaves an *empty* figure current, so
    # resolving it by the current_figure fallback instead of by the `fig` field
    # captures nothing and the tool errors -- the wrapper has to be unwrapped.
    "returns_wrapper": (
        "f = Figure(); lines!(Axis(f[1, 1]), 1:3); current_figure!(Figure()); "
        "(fig = f, lscene = nothing)"
    ),
}


@pytest.mark.skipif(
    not _julia_available() or not _gl_ready(JUTULDARCY_ENV),
    reason="Julia and a GLMakie-instantiated jutuldarcy env are required",
)
async def test_plot_julia_captures_figure_shapes(tmp_path: Path, plot_display) -> None:
    """plot_julia captures every Makie return shape, and errors (not captures a stale
    figure) when the code draws nothing new. Guards our capture logic, not anyone's
    plotters."""
    config = _plot_kernel_config(plot_display)
    async with JuliaKernel(config) as julia:
        session = _session(julia, tmp_path, "capture-shapes")
        tool = make_plot_julia_tool(session)

        failures: list[str] = []
        for slot, code in _FIGURE_SHAPES.items():
            result = await _plot(tool, code, slot)
            png = session.output_dir / "artifacts" / f"{slot}.png"
            if "saved plot to" not in result:
                failures.append(f"{slot}: tool error: {result}")
            elif not (png.exists() and png.stat().st_size > 500):
                failures.append(f"{slot}: no/blank PNG")

        # A non-figure return must error and write nothing, even though a previous
        # plot (and warm-up) left a current figure behind.
        result = await _plot(tool, "1 + 1", "nonfig")
        if not result.startswith("ERROR"):
            failures.append(f"nonfig: expected an error, got: {result}")
        if (session.output_dir / "artifacts" / "nonfig.png").exists():
            failures.append("nonfig: wrote a PNG for a non-figure value")

        session.finalize()
        assert not failures, "capture-shape failures:\n" + "\n".join(failures)


@pytest.mark.skipif(
    not _julia_available() or not _gl_ready(JUTULDARCY_ENV),
    reason="Julia and a GLMakie-instantiated jutuldarcy env are required",
)
async def test_plot_julia_view_returns_image_blocks(tmp_path: Path, plot_display) -> None:
    """view=True returns text + image content blocks the model can see."""
    config = _plot_kernel_config(plot_display)
    async with JuliaKernel(config) as julia:
        session = _session(julia, tmp_path, "view-image")
        tool = make_plot_julia_tool(session)
        code = (
            "fig = Figure(size = (320, 240))\n"
            "lines!(Axis(fig[1, 1]), 1:4, [1.0, 4.0, 9.0, 16.0])\n"
            "fig"
        )
        msg = await tool.ainvoke(
            {
                "type": "tool_call",
                "name": "plot_julia",
                "id": "call_view",
                "args": {"code": code, "view": True},
            }
        )
        content = getattr(msg, "content", msg)
        assert isinstance(content, list)
        types = [b.get("type") for b in content]
        assert "text" in types and "image" in types
        image = next(b for b in content if b["type"] == "image")
        assert image["mime_type"] == "image/png"
        assert len(image["base64"]) > 100
        session.finalize()


# Canary over JutulDarcy's own native plotters: confirms the end-to-end wiring works
# today. These embed JutulDarcy's setup/plotter API (note the setup_reservoir_model
# return convention and the GraphMakie extension), so they may need updating when
# upstream changes; that is expected for a canary.
_NATIVE_PLOTTERS = {
    "reservoir_domain": "plot_reservoir(domain)",
    "reservoir_model": "plot_reservoir(model)",
    "reservoir_state": "plot_reservoir(model, state)",
    "reservoir_fixed": "plot_reservoir(model, state; gui=false)",
    "reservoir_simple": "plot_reservoir(model, state; fancy=false)",
    "cell_data": "plot_cell_data(physical_representation(domain), domain[:porosity])",
    "variable_graph": (
        "using GraphMakie, NetworkLayout, LayeredLayouts\n"
        "plot_variable_graph(reservoir_model(model))"
    ),
    "model_graph": ("using GraphMakie, NetworkLayout, LayeredLayouts\nplot_model_graph(model)"),
}


@pytest.mark.skipif(
    not _julia_available() or not _wgl_ready(JUTULDARCY_ENV),
    reason="Julia and a WGLMakie-instantiated jutuldarcy env are required",
)
async def test_reservoir_phase_selection(tmp_path: Path, plot_display) -> None:
    """Keep the selected phase and timestep controls in GUI and static views."""
    views = [
        'plot_reservoir(model, states; key="Saturations row 2", step=3)',
        "plot_reservoir(model, states; gui=false, key=:Saturations, row=2, step=3)",
    ]
    async with JuliaKernel(_plot_kernel_config(plot_display)) as julia:
        setup = await julia.eval(
            "using Jutul, JutulDarcy\n"
            "g = CartesianMesh((3, 3, 2), (30.0, 30.0, 6.0))\n"
            "domain = reservoir_domain(g; permeability=1e-13, porosity=0.2)\n"
            "sys = ImmiscibleSystem((AqueousPhase(), LiquidPhase()); "
            "reference_densities=[1000.0, 800.0])\n"
            "model = setup_reservoir_model(domain, sys)\n"
            "states = [Dict(:Pressure => collect(range(1e7, 1.1e7; length=18)) .+ i*1e5, "
            ":Saturations => repeat([0.1*i, 1-0.1*i], 1, 18)) for i in 1:3]\n"
        )
        assert not setup.error, setup.error
        session = _session(julia, tmp_path, "phase-selection")
        try:
            tool = make_plot_julia_tool(session, surface="web")
            for i, code in enumerate(views):
                slot = f"phase-{i}"
                result = await _plot(tool, code, slot)
                assert "served a live interactive plot" in result, result
                png = session.output_dir / "artifacts" / f"{slot}.png"
                assert png.exists() and png.stat().st_size > 1000
                if i == 1:
                    check = "@assert !any(x -> x isa Makie.Menu || x isa Makie.Slider, fig.content)"
                else:
                    check = (
                        "slider = only(filter(x -> x isa Makie.Slider, fig.content))\n"
                        "@assert slider.range[] == 1:3\n"
                        "@assert slider.value[] == 3\n"
                        "Makie.set_close_to!(slider, 2)\n"
                        "@assert any(x -> x isa Makie.Label && "
                        'occursin("Dynamic data step: 2/3", string(x.text[])), fig.content)\n'
                    )
                    check += (
                        "@assert any(x -> x isa Makie.Menu && "
                        'x.selection[] == "Saturations row 2", fig.content)\n'
                    )
                    # The viewer's own controls, found by the text beside them and
                    # by the plot's slot. A canary over the viewer's labels.
                    check += (
                        f'set_figure_control!("{slot}", "Dynamic data step", 1)\n'
                        "@assert slider.value[] == 1\n"
                        f'set_figure_control!("{slot}", "Dynamic", "Pressure")\n'
                        "@assert any(x -> x isa Makie.Menu && "
                        'startswith(x.selection[], "Pressure"), fig.content)\n'
                        f'set_figure_view!("{slot}"; azimuth = 200, elevation = 60)\n'
                    )
                verified = await julia.eval(
                    f'let fig = Makker.MakkerPlots.shown_figure("{slot}"), Makie = WGLMakie.Makie\n'
                    f"{check}\nend"
                )
                assert not verified.error, f"{slot}: {verified.error}"
        finally:
            session.finalize()


@pytest.mark.skipif(
    not _julia_available() or not _gl_ready(JUTULDARCY_ENV),
    reason="Julia and a GLMakie-instantiated jutuldarcy env are required",
)
@pytest.mark.parametrize("surface", ["native", "web"])
async def test_native_plotters_render_to_png(tmp_path: Path, plot_display, surface: str) -> None:
    """Native plotters work through both the GL capture and WGL + Cairo poster paths."""
    config = _plot_kernel_config(plot_display)
    async with JuliaKernel(config) as julia:
        session = _session(julia, tmp_path, "native-plotters")
        # setup_reservoir_model returns the model directly (a tuple only with
        # extra_out=true), and takes a system, not an :immiscible shortcut.
        setup = await julia.eval(
            "using JutulDarcy, Jutul\n"
            "g = CartesianMesh((3, 3, 2), (30.0, 30.0, 6.0))\n"
            "domain = reservoir_domain(g; permeability = 1e-13, porosity = 0.2)\n"
            "Inj = setup_well(domain, (1, 1, 1); name = :Inj)\n"
            "Prod = setup_well(domain, (3, 3, 1); name = :Prod)\n"
            "sys = ImmiscibleSystem((LiquidPhase(), VaporPhase()); "
            "reference_densities = [1000.0, 100.0])\n"
            "model = setup_reservoir_model(domain, sys; wells = [Inj, Prod])\n"
            "state0 = setup_reservoir_state(model; Pressure=1e7, Saturations=[1.0, 0.0])\n"
            "state = state0[:Reservoir]\n"
            '"setup ok"'
        )
        assert not setup.error, f"model setup failed: {setup.error}"

        # Run every plotter, collecting failures so one broken plotter doesn't mask
        # which of the others render (the report then names exactly what failed).
        tool = make_plot_julia_tool(session, surface="web" if surface == "web" else "terminal")
        expected = "served a live interactive plot" if surface == "web" else "saved plot to"
        failures: list[str] = []
        for slot, code in _NATIVE_PLOTTERS.items():
            result = await _plot(tool, code, slot)
            png = session.output_dir / "artifacts" / f"{slot}.png"
            if expected not in result:
                failures.append(f"{slot}: tool error: {result}")
            elif not png.exists():
                failures.append(f"{slot}: no PNG written")
            elif png.stat().st_size <= 1000:
                failures.append(f"{slot}: PNG looks blank ({png.stat().st_size} bytes)")
            elif surface == "web":
                # A Cairo poster does not exercise browser serialization. Render each
                # plotter into two pages; the second takes the figure over.
                checked = await julia.eval(
                    "let B = WGLMakie.Bonito, V = Makker.MakkerWebViews\n"
                    f'    fig = Makker.MakkerPlots.shown_figure("{slot}")\n'
                    "    pages = [B.Session(B.NoConnection(); asset_server = B.NoServer())\n"
                    "             for _ in 1:2]\n"
                    "    for page in pages\n"
                    "        app = B.App(s -> B.DOM.div(V.view(s, fig; resize_to = :parent)))\n"
                    "        show(IOBuffer(), B.session_dom(page, app))\n"
                    "    end\n"
                    "    @assert B.isclosed(pages[1])\n"
                    "    foreach(close, pages)\n"
                    "end"
                )
                if checked.error:
                    failures.append(f"{slot}: web serialization: {checked.error}")
        session.finalize()
        assert not failures, "native plotters failed:\n" + "\n".join(failures)
