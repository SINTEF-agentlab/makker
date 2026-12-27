"""The Julia calls behind the plotting tools, and what they print for Python to read.

The work itself is in the ``Makker`` Julia package (``julia_runtime/Makker``):
``plots.jl`` draws a native figure with GLMakie, for the terminal, and
``web_plots.jl`` one for the browser with WGLMakie.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# What the web surface loads before its first figure: the names plot code uses.
WEB_BACKENDS = "import CairoMakie, WGLMakie, Bonito; using WGLMakie"
# Some packages still expose plotters through GLMakie extensions, and code may name it.
IMPORT_GLMAKIE = "try; @eval import GLMakie; catch; end"

# The fit rule's numbers (``fit_target`` in ``web_plots.jl``, which says what they are
# for), here for the server's own copy of it (``interfaces/server/live.py``).
FIT_ASPECT_FRACTION = 2 / 3
FIT_SQUASH_FLOOR = 1.0
FIT_MAX_SCALE = 3.0


def call(function: str, *arguments: Any, **options: Any) -> str:
    """Julia that calls a function of the ``Makker`` package. An option that is
    ``None`` is left at its default."""
    given = ", ".join(_literal(value) for value in arguments)
    named = ", ".join(f"{k} = {_literal(v)}" for k, v in options.items() if v is not None)
    return f"Makker.{function}({given}; {named})"


def call_if_loaded(function: str, *arguments: Any, **options: Any) -> str:
    """The same, but nothing in a Julia that never plotted: loading the package takes
    seconds, and there is no figure to act on."""
    return f"isdefined(Main, :Makker) && {call(function, *arguments, **options)}"


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, tuple)):  # a figure's width and height
        return "(" + ", ".join(str(int(n)) for n in value) + ")"
    text = value.as_posix() if isinstance(value, Path) else value
    return json.dumps(text, ensure_ascii=False).replace("$", "\\$")


def reported(output: str | None, name: str) -> str | None:
    """What a call reported under ``name`` (``MakkerPlots.report``), if it did."""
    found = re.findall(rf"__MAKKER_PLOT__ {name}=(.*)", output or "")
    return found[-1].strip() if found else None


def plot_state_probe(web: bool) -> str:
    """Julia to report whether the memoized plotting setup still exists: the backend,
    and on the web surface the server. A kernel reset silently clears both while the
    plot tool keeps its memos, so without a probe every later plot in that session
    would go to a kernel that no longer has them."""
    backend = "Bonito" if web else "GLMakie"
    server = "Makker.MakkerWebPlots.SERVER[] !== nothing" if web else "true"
    return (
        f"let loaded = isdefined(Main, :Makker) && isdefined(Main, :{backend})\n"
        f'    println("__MAKKER_PLOT__ state=", loaded, ",", loaded && {server})\n'
        "end"
    )


def viz_route(plot_id: str, secret: str) -> str:
    """The Bonito route a live figure is served on, given its slot or plot id.

    One spelling shared by the sites that need it (serve, refit, recapture, close):
    they have no way to fail loudly on each other if it drifts, since a route that
    does not match simply reads as a plot that is not there.

    ``secret`` is the session's live-plot secret (``MakkerWebPlots.start_server``). The
    plot server's port is open to anything on this computer, and so is the ``/live/...``
    proxy to it, so the route is the capability: without the secret no figure page
    renders, and without a page there is no widget WebSocket to join (Bonito keys
    those by a random session id). That also lets a live view be shown where no
    cookie reaches, such as another application's frame or browser pane.
    """

    return f"/{secret}/viz/{plot_id}"


def close_web_plots_call(slot: str, secret: str) -> str:
    """Julia to release live web figures: one slot's, or all when empty."""
    routes = [viz_route(slot, secret)] if slot else []
    return call_if_loaded("MakkerWebPlots.close_plots", *routes)
