"""Native and web figure capture for Makker's plotting tools.

A submodule of the Makker package (precompiled with it); the plot tool drives
it as `Makker.MakkerPlots.draw(code; ...)` after `using Makker`. Before
each native plot it activates GLMakie (visible for an interactive window, offscreen
otherwise; CairoMakie where GLMakie cannot open a screen), evaluates the user's code, and hands the result to capture.

capture resolves a Makie Figure from whatever the plotter produced: a returned
Figure or FigureAxisPlot, a controller with a `fig` property, a (fig, ax, plot)
tuple, or, for plotters that open a window or call display and return an
axis/screen/nothing, the figure Makie just drew (current_figure). It then saves
that figure with GLMakie. The web path (`MakkerWebPlots`) instead uses a scoped display to capture
ordinary display(fig) calls while WGLMakie is active, without drawing a GL window
or changing the plotter's transparency attributes. A file saved while WGLMakie is
active is written by CairoMakie, and so are the frames of a film recorded then.
"""

module MakkerPlots

import CairoMakie
import GLMakie
import WGLMakie
using ..MakkerLive: MakkerLive
const Makie = GLMakie.Makie  # Shared API; native capture activates GLMakie.

export capture, recapture, close_windows

# Interactive windows keyed by a caller-chosen string (the plot's slot). The same
# key refreshes that window in place; a new key opens a new window. Recapturing a
# key re-saves its Figure, so a window the user rotated yields their current view.
const SCREENS = Dict{String, Any}()   # key -> GLMakie screen
const FIGURES = Dict{String, Any}()   # key -> Figure
const LAST_KEY = Ref{String}("")      # most recently shown key (recapture default)

# The figures served live to the browser, by route (`MakkerWebPlots`).
const WEB_FIGURES = Dict{String, Makie.Figure}()

"""Print what the Python side of a plot tool reads back (`plot_julia_src.reported`)."""
report(name, value) = println("__MAKKER_PLOT__ ", name, "=", value)

"""Say that this eval shows its own figure, so that the session's Julia does not also
save a still picture of what the code displays (`figures.jl`)."""
function own_figure!()
    isdefined(Main, :MakkerFigures) && (Main.MakkerFigures.QUIET[] = true)
    return nothing
end

"""Run `code` in Main a statement at a time, as at the prompt, and give its last value:
its definitions stay, and a macro from a package it loads itself is defined by the time
it is expanded. Live figures go on beside the statements that use none."""
run_in_main(code::AbstractString) = MakkerLive.run(Meta.parseall(code))

"""Whether GLMakie can open a screen here. Before 0.13.17 it takes the process
down when there is no monitor (a Mac whose display sleeps, a box with none),
with a signal no `try` catches."""
gl_screens() = pkgversion(GLMakie) >= v"0.13.17" || !isempty(GLMakie.GLFW.GetMonitors())

"""Activate the backend a native plot is drawn with: GLMakie, or CairoMakie where
GLMakie cannot open a screen. Whether a live window can be opened."""
function activate_native!(; visible::Bool)
    gl_screens() || (CairoMakie.activate!(); return false)
    GLMakie.activate!(; visible)
    return visible
end

"""Return true if fig has no content blocks (axes, scenes, labels)."""
is_empty_figure(fig::Makie.Figure) = isempty(fig.content)

"""Current Makie figure, or nothing (never throws). Snapshot this before running a
plot expression to tell a freshly drawn figure from a stale one."""
function _current_fig()
    f = try
        Makie.current_figure()
    catch
        nothing
    end
    return f isa Makie.Figure ? f : nothing
end

"""The Figure a value is or carries, or nothing."""
function _given_figure(x)
    x isa Makie.Figure && return x
    x isa Makie.FigureAxisPlot && return x.figure
    # JutulDarcy's fancy reservoir plotter returns a controller with a `fig`.
    if hasproperty(x, :fig)
        fig = getproperty(x, :fig)
        fig isa Makie.Figure && return fig
    end
    if x isa Tuple && length(x) >= 1 && x[1] isa Makie.Figure   # plot_cell_data / plot_mesh
        return x[1]
    end
    return nothing
end

"""The figure a plot tool shows under `slot`, or nothing: a live web view's (kept
by route, which ends in the slot; `plot_julia_src.viz_route`), else a window's."""
function shown_figure(slot::AbstractString)
    for (route, fig) in WEB_FIGURES
        endswith(route, "/viz/" * slot) && return fig
    end
    return get(FIGURES, String(slot), nothing)
end

"""Resolve a Makie Figure from the value a plot expression evaluated to.

A returned Figure, FigureAxisPlot, object with a `fig::Figure` property, or
(fig, ax, plot) tuple is used directly.
Otherwise we fall back to the figure Makie just drew (current_figure), which is how
plotters that open a window or call display surface theirs. prev is current_figure()
from before the expression ran: if the current figure is unchanged from prev,
nothing new was drawn (a non-figure return value, or a plotter that logged and drew
nothing), so we return nothing and the caller reports an honest error rather than
saving a stale, unrelated figure under this slot."""
function _as_figure(x, prev = nothing; displayed = nothing)
    given = _given_figure(x)
    given === nothing || return given
    displayed isa Makie.Figure && return displayed
    cf = _current_fig()
    (cf === nothing || cf === prev) && return nothing
    return cf
end

# Use Julia's display stack to capture ordinary display(fig) calls made by native
# plotters. This owns its dispatch type; it does not replace any Makie method.
# Explicit display(GLMakie.Screen(), fig) remains an explicit backend request.
mutable struct WebPlotDisplay <: AbstractDisplay
    figure::Union{Nothing, Makie.Figure}
    previous_figure::Union{Nothing, Makie.Figure}
    previous_inline::Union{Makie.Automatic, Bool}
end

Base.displayable(::WebPlotDisplay, ::MIME"text/html") = true

function Base.display(d::WebPlotDisplay, figlike::Makie.FigureLike)
    figure = Makie.get_figure(figlike)
    figure isa Makie.Figure && (d.figure = figure)
    scene = Makie.get_scene(figlike)
    # Makie's inline display creates and attaches a WGL screen before consulting
    # the display stack. We capture the figure without rendering, so that screen
    # has no Bonito session. Detach it immediately from every child: otherwise a
    # plot added after display(fig) tries inserting into an uninitialized screen.
    # Connected or connecting screens have a session and must stay attached.
    for screen in copy(scene.current_screens)
        if screen isa WGLMakie.Screen && screen.session === nothing
            _detach_screen!(scene, screen)
        end
    end
    return nothing
end

"""Take screen off scene and every scene below it (push_screen! put it on all of them)."""
function _detach_screen!(scene, screen)
    stack = [scene]
    while !isempty(stack)
        child = pop!(stack)
        filter!(s -> s !== screen, child.current_screens)
        append!(stack, child.children)
    end
    return nothing
end

# Writing a file while WGLMakie is the active backend, as it is for every web plot:
# `save("x.png", fig)` in plot code, or later in plain Julia. WGLMakie has no renderer
# of its own; it asks a browser to draw the scene and send the pixels back, and a file
# save has no browser, so it fails reading an empty PNG. CairoMakie, which already
# renders the web poster, writes the file instead, in every format it supports. This
# adds a method for WGLMakie screens and replaces none: other screens keep their own.
# Cairo's save leaves its screen on the scene tree, where the live figure's later plot
# changes would be replayed into it, so it comes off again.
function _save_with_cairo(screen::WGLMakie.Screen, io::IO, mime, scene, figure)
    config = Dict{Symbol, Any}()
    # `save(...; px_per_unit = 3)` reaches the WGLMakie screen; carry it over.
    ppu = screen.config.px_per_unit
    ppu === nothing || (config[:px_per_unit] = ppu)
    cairo = CairoMakie.Screen(
        scene, Makie.merge_screen_config(CairoMakie.ScreenConfig, config), io, mime
    )
    try
        return Makie.backend_show(cairo, io, mime, scene, figure)
    finally
        _detach_screen!(scene, cairo)
    end
end

# One method per format: a Union would be ambiguous with Makie's PNG method for any screen.
for M in (MIME"image/png", MIME"image/svg+xml", MIME"application/pdf", MIME"application/postscript")
    @eval function Makie.backend_show(
            screen::WGLMakie.Screen, io::IO, mime::$M, scene::Makie.Scene, figure = nothing
        )
        return _save_with_cairo(screen, io, mime, scene, figure)
    end
end

# A film has no browser either: `record` opens a video stream on the active backend
# and asks its screen for every frame. CairoMakie draws them instead. These are
# methods for the kinds of figure, beside Makie's own for all of them; where Makie
# no longer has that one, there is no fallback and `record` is Makie's alone.
if Makie.FigureLike isa Union && hasmethod(Makie.VideoStream, Tuple{Makie.FigureLike})
    for T in Base.uniontypes(Makie.FigureLike)
        @eval function Makie.VideoStream(fig::$T; backend = Makie.current_backend(), options...)
            backend === WGLMakie && (backend = CairoMakie)
            return invoke(Makie.VideoStream, Tuple{Makie.FigureLike}, fig; backend, options...)
        end
    end
end

"""Start capturing display calls while constructing a figure with WGLMakie active.
Pair with stop_web_capture in a finally block. Keep user code at top level so its
Julia definitions remain available to later tool calls."""
function start_web_capture()
    d = WebPlotDisplay(nothing, _current_fig(), Makie.ALWAYS_INLINE_PLOTS[])
    WGLMakie.activate!(resize_to = :parent)
    Makie.inline!(true)
    pushdisplay(d)
    return d
end

function stop_web_capture(d::WebPlotDisplay)
    try
        popdisplay(d)
    finally
        Makie.inline!(d.previous_inline)
    end
    return nothing
end

function web_figure(d::WebPlotDisplay, value)
    fig = _as_figure(value, d.previous_figure; displayed = d.figure)
    fig === nothing && error(
        "plot_julia: the code did not produce a Makie figure. Return a Figure, " *
        "or call a plotter that builds one.",
    )
    return fig
end

function _ensure_parent_dir(path::AbstractString)
    d = dirname(path)
    (!isempty(d) && !isdir(d)) && mkpath(d)
end

function _save_kwargs(size, dpi)
    kwargs = Pair{Symbol, Any}[]
    if size !== nothing && size isa Tuple && length(size) == 2
        push!(kwargs, :size => (Int(size[1]), Int(size[2])))
    end
    dpi !== nothing && push!(kwargs, :dpi => Int(dpi))
    return kwargs
end

"""Save a Makie Figure to path. `Makie.save` dispatches on the active backend and
picks the format from the extension; the tool only ever passes `.png` (GLMakie).

`update` is Makie's own keyword, forwarded so a caller can turn it off. It defaults
to true there, and resets every axis to its automatic limits before saving, which
is right for a figure being drawn for the first time and wrong for one already on
screen: it discards whatever the user zoomed to."""
function save_figure(
        fig::Makie.Figure; path::AbstractString, size = nothing, dpi = nothing,
        update::Bool = true,
    )
    _ensure_parent_dir(path)
    Makie.save(path, fig; update = update, _save_kwargs(size, dpi)...)
    return path
end

"""
    draw(code; path, size = nothing, dpi = nothing, window = nothing)

Run `code` with the native backend active, and save the figure it makes to `path`. With
`window`, a key (the plot's slot), the figure is also shown in a live window, which the
key can refresh, recapture or close later; reports `no_screen` where none can be opened.
"""
function draw(
        code; path::AbstractString, size = nothing, dpi = nothing,
        window::Union{Nothing, AbstractString} = nothing,
    )
    own_figure!()
    open_window = activate_native!(visible = window !== nothing)
    window === nothing || open_window || report("no_screen", true)
    prev_figure = _current_fig()
    value = run_in_main(code)
    # The code may define methods and load packages: go on in the world it left.
    return Base.invokelatest(
        capture, value; path, size, dpi, open_window, window_key = something(window, ""), prev_figure
    )
end

"""Resolve a Makie Figure from value and save it to path. When open_window is set
(an interactive session) the figure is also shown in a live window keyed by
window_key; the file is written either way. prev_figure is current_figure() from
before the plot code ran, used to reject a stale fallback (see _as_figure)."""
function capture(
    value;
    path::AbstractString,
    size = nothing,
    dpi = nothing,
    open_window::Bool = false,
    window_key = "",
    prev_figure = nothing,
)
    fig = _as_figure(value, prev_figure)
    fig === nothing && error(
        "plot_julia: the code did not produce a Makie figure. Return a Figure, or " *
        "call a native plotter that builds one (it may also call display()). If you " *
        "called a plotter and the output above shows a 'No plottable …' notice, it " *
        "drew nothing for this model; use a plotter that fits, or build the figure " *
        "inline with Figure()/Axis().",
    )
    is_empty_figure(fig) &&
        error("plot_julia: the Figure is empty (no axes or scene); nothing was drawn.")
    if open_window
        try  # best-effort live window; a failed display must not abort the save
            _show_window(fig, String(window_key))
        catch
        end
    end
    return save_figure(fig; path = path, size = size, dpi = dpi)
end

"""Show fig in the window for key: refresh it if still open, else open a fresh
GLMakie Screen. A distinct key is a distinct window; plain display(fig) would
reuse GLMakie's single main screen. invokelatest bridges the world-age gap to
methods added by native plotters loaded after this module."""
function _show_window(fig, key::AbstractString)
    FIGURES[key] = fig   # register first so recapture/close always find it
    LAST_KEY[] = key
    # A native plotter (e.g. plot_reservoir) may open its own window, binding the
    # scene to a screen. GLMakie forbids one scene in two screens, so adopt it.
    own = Base.invokelatest(Makie.getscreen, fig.scene)
    if own !== nothing
        SCREENS[key] = own
        return nothing
    end
    existing = get(SCREENS, key, nothing)
    if existing !== nothing && Base.invokelatest(isopen, existing)
        Base.invokelatest(display, existing, fig)        # refresh in place
    else
        screen = Base.invokelatest(GLMakie.Screen)
        Base.invokelatest(display, screen, fig)          # new window
        SCREENS[key] = screen
    end
    return nothing
end

"""Flush the live window for key so a following save captures the user's current
view, not a stale frame.

A user's rotate (cam3d) or recolor (a Menu) sits in GLFW's queue while the worker
is blocked between evals, and those controllers only apply on the render tick
after their event, so a single save renders the previous state. Two colorbuffer
cycles fix that: the first drains the queued events into the controllers, the
second renders their applied state. No-op when key has no open screen.

Nothing here may update the figure's state. `update_state_before_display!` reads
like the way to flush it, but what it does is reset every axis to its automatic
limits, which throws away the zoom this is being called to preserve. Rotation
survived it because a 3D camera is not held in the axis limits."""
function _refresh_live_view(key::AbstractString, fig)
    scr = get(SCREENS, key, nothing)
    scr === nothing && return nothing
    try
        Base.invokelatest(isopen, scr) || return nothing
    catch
        return nothing
    end
    for _ in 1:2
        try
            Base.invokelatest(Makie.colorbuffer, scr)
        catch
        end
    end
    return nothing
end

"""Re-save an open interactive window at its current camera/zoom/timestep. key
selects the window (a plot's slot); empty means the most recently opened or
refreshed one. Errors if there is no such open window.

Saves the window exactly as it stands. Passing a size would resize it, since Makie
resizes the scene to match and never puts it back, and letting the save update the
figure would reset the axes; either one edits the view this is meant to record."""
function recapture(; key::AbstractString = "", path)
    k = isempty(key) ? LAST_KEY[] : String(key)
    fig = get(FIGURES, k, nothing)
    fig isa Makie.Figure || error(
        "recapture: no interactive window" * (isempty(k) ? "" : " '$k'") *
        " is open. Open one first with plot_julia (give it a slot to recapture it later).",
    )
    GLMakie.activate!(visible = false)
    _refresh_live_view(k, fig)   # render queued interactions before saving
    return save_figure(fig; path = path, update = false)
end

"""Close the interactive window for key, or all of them when key is empty."""
function close_windows(key::AbstractString = "")
    if isempty(key)
        try
            Base.invokelatest(GLMakie.closeall)
        catch
        end
        empty!(SCREENS)
        empty!(FIGURES)
        LAST_KEY[] = ""
    else
        scr = get(SCREENS, String(key), nothing)
        scr === nothing || (try
            Base.invokelatest(close, scr)
        catch
        end)
        delete!(SCREENS, String(key))
        delete!(FIGURES, String(key))
    end
    return nothing
end

end # module
