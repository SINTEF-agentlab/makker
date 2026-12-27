"""The Julia calls the plotting tools make, and what they read back.

What the calls do is tested against Julia, in ``tests/integration`` (``web_plots.jl``,
``web_views.jl``, ``test_julia_plot_integration.py``).
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from makker.agent import plot_julia_src as jl
from makker.agent.plot_julia import note_live_routes
from makker.workspace import shared_julia_package_path

RUNTIME = shared_julia_package_path() / "src"


def test_a_call_passes_its_values_as_julia_literals() -> None:
    code = 'label = "$x costs \\$5"\nπ'
    assert jl.call(
        "M.f", code, path=Path("/a b/p.png"), size=[800, 600], dpi=None, poster=True
    ) == (
        'Makker.M.f("label = \\"\\$x costs \\\\\\$5\\"\\nπ"; '
        'path = "/a b/p.png", size = (800, 600), poster = true)'
    )
    assert jl.call_if_loaded("M.f").startswith("isdefined(Main, :Makker) && Makker.M.f(")


def test_every_call_is_to_a_function_the_package_has() -> None:
    # A misspelt name would only show in a session that plots.
    source = Path(jl.__file__).with_name("plot_julia.py").read_text(encoding="utf-8")
    source += Path(jl.__file__).read_text(encoding="utf-8")
    calls = set(re.findall(r'"(Makker\w+)\.([\w!]+)"', source))
    assert len(calls) >= 8
    files = {"MakkerPlots": "plots.jl", "MakkerWebPlots": "web_plots.jl"}
    for module, function in calls:
        text = (RUNTIME / files[module]).read_text(encoding="utf-8")
        assert re.search(rf"^(function )?{re.escape(function)}\(", text, re.M), function


def test_what_a_call_reports_is_read_past_what_the_code_printed() -> None:
    output = "size=1x1 __MAKKER_PLOT__ size=800x600\n__MAKKER_PLOT__ size=900x700\nlive_routes=x"
    assert jl.reported(output, "size") == "900x700"
    assert jl.reported(output, "live_routes") is None and jl.reported(None, "size") is None


def test_a_live_route_carries_the_secret_and_ends_in_the_slot() -> None:
    assert jl.viz_route("pres", "s3cret") == "/s3cret/viz/pres"
    # ``MakkerPlots.shown_figure`` finds a slot's figure among the routes, which
    # are spelled here. A route that ends otherwise reads there as no plot at all.
    plots = (RUNTIME / "plots.jl").read_text(encoding="utf-8")
    assert 'endswith(route, "/viz/" * slot)' in plots


def test_the_server_fits_a_figure_by_the_same_numbers() -> None:
    # ``interfaces/server/live.py`` has the fit rule in Python too.
    web_plots = (RUNTIME / "web_plots.jl").read_text(encoding="utf-8")
    assert jl.FIT_ASPECT_FRACTION == 2 / 3 and "FIT_ASPECT_FRACTION = 2 / 3" in web_plots
    for name in ("FIT_SQUASH_FLOOR", "FIT_MAX_SCALE"):
        assert f"const {name} = {getattr(jl, name)}" in web_plots


def test_the_session_keeps_the_reported_routes() -> None:
    session = SimpleNamespace(live_routes={"/viz/old"})
    note_live_routes(session, "ok\n__MAKKER_PLOT__ live_routes=/viz/a /viz/b--pop1\n")
    assert session.live_routes == {"/viz/a", "/viz/b--pop1"}
    note_live_routes(session, "__MAKKER_PLOT__ live_routes=\n")  # everything closed
    assert session.live_routes == set()
    session.live_routes = {"/viz/a"}
    note_live_routes(session, "an error before the routes changed")
    assert session.live_routes == {"/viz/a"}  # nothing reported, nothing changed
