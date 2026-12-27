"""What `plot_julia` does on the web surface: build a figure with WGLMakie active,
give it a size, and serve it live from the session's Bonito server.

A served figure is kept, with its Observables, so the widgets in it (a timestep
slider, a field selector) run their Julia callbacks. Without a server it is exported
as a page that stands alone, where only the camera works. Its still picture, the
poster, is drawn by GLMakie or by CairoMakie: see `gl_draws`.

What the Python side (`agent/plot_julia.py`) reads back is printed, a line for each:
see `MakkerPlots.report`.
"""
module MakkerWebPlots

import CairoMakie
import GLMakie
import WGLMakie
const Makie = WGLMakie.Makie
const Bonito = WGLMakie.Bonito
using ..MakkerPlots: WEB_FIGURES, gl_screens, own_figure!, report, run_in_main, start_web_capture,
    stop_web_capture, web_figure
using ..MakkerWebViews: MakkerWebViews

# ---- The session's server ----------------------------------------------------

const SERVER = Ref{Union{Nothing, Bonito.Server}}(nothing)
const SECRET = Ref("")
# The routes of `WEB_FIGURES`, the one served last at the end.
const ORDER = String[]
# Live figures the session keeps at most. A safety net, not a working limit: the
# browser releases the views it can no longer show long before this (its own cap is
# the WebGL context budget), so it only stops a session that plots unseen in a loop.
const LIVE_CAP = Ref(24)

"""
    start_server(port; proxy_url, secret)

Start the session's Bonito server, unless it runs, and report the port it is bound to
and the secret its figures' routes carry.

Both are read back from the server, not echoed: one that runs keeps its own, and one
whose port was taken meanwhile is bound to a later one. `proxy_url` is what every URL
that Bonito hands the browser begins with, so that they go through Makker's own server
(`interfaces/server/live.py`) and work where only its port is forwarded.
"""
function start_server(port::Integer; proxy_url::AbstractString, secret::AbstractString)
    if SERVER[] === nothing
        SERVER[] = Bonito.Server("127.0.0.1", port; proxy_url)
        SECRET[] = secret
    end
    report("port", SERVER[].port)
    report("secret", SECRET[])
    return nothing
end

report_routes() = report("live_routes", join(ORDER, " "))

"""Take the figure at `route` off the live ones and close its browser page."""
function forget!(route)
    filter!(!=(route), ORDER)
    MakkerWebViews.drop!(WEB_FIGURES, route)
    return nothing
end

function release!(route)
    forget!(route)
    try
        Bonito.delete_route!(SERVER[], route)
    catch
    end
    return nothing
end

"""
    close_plots([route])

Release the live figure at `route`, or every one, so that Julia can free what it holds.
A page that is open in the browser keeps showing its last frame.
"""
function close_plots(route = nothing)
    SERVER[] === nothing && return nothing
    foreach(release!, route === nothing ? copy(ORDER) : [route])
    return report_routes()
end

# ---- A figure's size ---------------------------------------------------------

pixels(fig) = Tuple(round.(Int, Makie.widths(fig.scene.viewport[])))

"""Resize `fig`, also when a view of it has gone (a closed popout, a released frame):
Makie then throws as it pushes the new layout to that page, after the figure has taken
its new size."""
function resize_figure!(fig, size)
    try
        Makie.resize!(fig, size...)
    catch
    end
    return nothing
end

# How far a figure's shape may move towards its panel's, how small it may get, and how
# large. The first bounds distortion, which a figure tolerates well. The second bounds
# compression, which it does not: a layout's text is set in pixels and does not shrink
# with the canvas, so a figure narrower than it was built for has its labels cut at the
# edge, and Makie's layout does not report that (it measures blocks, not glyphs).
# Measured with the reservoir explorer, authored 1600 wide: cut at 1196, whole at 1611.
const FIT_ASPECT_FRACTION = 2 / 3
const FIT_SQUASH_FLOOR = 1.0
const FIT_MAX_SCALE = 3.0

"""
    fit_target(authored, panel)

The size that fits a figure built at `authored` pixels to a `panel`: the panel's shape,
though not past `FIT_ASPECT_FRACTION` of the figure's own (a tall figure in a wide panel
gets bands, it is not stretched flat); at full size in the panel; and then larger, up to
`FIT_MAX_SCALE`, until no side is below `FIT_SQUASH_FLOOR` of what it was. The browser
scales what is too large back down. For a panel near the figure's shape and no smaller,
the common case, that is the panel's own size.
"""
function fit_target((w0, h0), (panel_w, panel_h))
    aspect = clamp(
        panel_w / panel_h, w0 / h0 * FIT_ASPECT_FRACTION, w0 / h0 / FIT_ASPECT_FRACTION
    )
    w = min(panel_w, round(Int, panel_h * aspect))
    h = round(Int, w / aspect)
    scale = clamp(max(w0 * FIT_SQUASH_FLOOR / w, h0 * FIT_SQUASH_FLOOR / h), 1.0, FIT_MAX_SCALE)
    return round(Int, w * scale), round(Int, h * scale)
end

"""How far the layout's blocks reach past the right and the top edge of the canvas."""
function overflow(fig)
    reach = (0.0, 0.0)
    for block in fig.content
        box = try
            block.layoutobservables.computedbbox[]
        catch
            continue
        end
        reach = max.(reach, Tuple(maximum(box)))
    end
    return max.(reach .- pixels(fig), 0.0)
end

"""
    grow_to_content!(fig, authored)

Give a figure that was resized a canvas its layout fits in. Blocks of a fixed width
(labels, buttons) can add up to more than a compressed figure has; Makie places them
past the edge and the canvas cuts them. The browser scales the larger canvas back
down, which costs a little scale and never a control.

A layout that is a few pixels short gets what it lacks. One whose controls sit in
columns of a fractional width moves them out as fast as it grows, so the second pass
goes to the size the figure was authored at, where its layout is known to work. Half as
much again is the ceiling, where a layout that is really broken stops costing scale.
"""
function grow_to_content!(fig, authored)
    for pass in 1:3
        now, over = pixels(fig), overflow(fig)
        all(iszero, over) && return nothing
        wanted = pass == 1 ? now .+ 4 .* over : ifelse.(over .> 0, max.(now, authored), now)
        next = max.(now, ceil.(Int, min.(wanted, 1.5 .* authored)))
        next == now && return nothing
        resize_figure!(fig, next)
    end
    return nothing
end

"""Give a new figure the `size` asked for, or `fit` it to the panel of that size."""
function set_size!(fig, size, fit)
    if size !== nothing
        resize_figure!(fig, size)
    elseif fit !== nothing
        authored = pixels(fig)
        target = fit_target(authored, fit)
        target == authored || resize_figure!(fig, target)
        grow_to_content!(fig, authored)
    end
    return nothing
end

"""
    refit(route, size, authored = size)

Resize the live figure at `route`, whose panel changed: its state (camera, widgets) is
kept, and every page that shows it follows. Reports the size it got, or nothing where no
figure is served. `authored` is the size its code built it at, for `grow_to_content!`.
"""
function refit(route, size, authored = size)
    fig = get(WEB_FIGURES, route, nothing)
    fig === nothing && return nothing
    pixels(fig) == size || resize_figure!(fig, size)
    grow_to_content!(fig, authored)
    return report("size", join(pixels(fig), "x"))
end

# ---- Building and serving ----------------------------------------------------

"""
    captured(build)

The figure `build` makes with WGLMakie active, whether it returns it or displays it. The
scoped display keeps native plotters from opening a browser tab of their own.
"""
function captured(build)
    capture = start_web_capture()
    try
        value = build()
        return Base.invokelatest(web_figure, capture, value)
    finally
        stop_web_capture(capture)
    end
end

"""Run `code`, then `use(figure)` once it has its size and WGLMakie is the backend that
later views render with. The code may define methods and load packages, so what follows
it runs in the world it left."""
function with_figure(use, code; size, fit)
    own_figure!()
    fig = captured(() -> run_in_main(code))
    Base.invokelatest() do
        report("authored", join(pixels(fig), "x"))
        set_size!(fig, size, fit)
        report("size", join(pixels(fig), "x"))
        WGLMakie.activate!(resize_to = :parent)
        use(fig)
    end
    return nothing
end

# The page a figure is in. Fixed to the viewport, not sized in percentages: a
# percentage height resolves against the body's, which nothing sets in the served page,
# so it collapses to the content's and `resize_to = :parent` then follows only the
# width. `inset:0` also leaves out the body's margin, a band of 8 pixels where widgets
# land once the canvas and the figure differ in size.
page(view) = Bonito.DOM.div(
    view; style = "position:fixed; inset:0; margin:0; padding:0; overflow:hidden;"
)

export_page(fig, html) = Bonito.export_static(
    html, Bonito.App(() -> page(WGLMakie.WithConfig(fig; resize_to = :parent)))
)

# What may be drawn by GLMakie first and still be shown live by WGLMakie. A surface or a
# volume belongs to the first backend that draws it, and its live view then stays empty.
const GL_FIRST = Union{
    Makie.Mesh, Makie.MeshScatter, Makie.Voxels, Makie.Lines, Makie.LineSegments,
    Makie.Scatter, Makie.Text, Makie.Heatmap, Makie.Image,
}

"""
    gl_draws(fig)

Whether GLMakie draws the figure's poster. It draws a 3D scene as the live view does,
nearest first, in a tenth of a second. CairoMakie paints one triangle after another, so
what lies behind can cover what is in front, and a mesh of 36,000 cells takes seconds. It
draws the rest: charts, whose text it draws best, what is not in `GL_FIRST`, and every
figure where GLMakie cannot open a screen.
"""
function gl_draws(fig)
    any(block -> block isa Union{Makie.LScene, Makie.Axis3}, fig.content) || return false
    return gl_screens() && all(plot -> plot isa GL_FIRST, Makie.collect_atomic_plots(fig.scene))
end

"""
    save_poster(fig, png; html = nothing)

Save the figure's picture. Where neither GLMakie nor CairoMakie can draw it, the figure is
exported to `html` instead, so that its record is not a dead link.
"""
function save_poster(fig, png; html = nothing)
    gl_draws(fig) && save_with_gl(fig, png) && return nothing
    try
        CairoMakie.activate!()
        CairoMakie.save(png, fig)
    catch
        WGLMakie.activate!(resize_to = :parent)
        html === nothing || export_page(fig, html)
    finally
        WGLMakie.activate!(resize_to = :parent)
    end
    drop_cairo_screens!(fig.scene)
    return nothing
end

"""Save the figure's picture with GLMakie, off screen, in the size CairoMakie gives it.
Whether that worked. The figure's GLMakie screen is closed again: it would be sent every
later change of the live figure."""
function save_with_gl(fig, png)
    try
        Makie.save(png, fig; backend = GLMakie, visible = false, px_per_unit = 2)
        return true
    catch
        return false
    finally
        screen = Makie.getscreen(fig.scene, GLMakie)
        screen === nothing || close(screen)
    end
end

"""Take the screens off a figure that saving it with CairoMakie put on its scene and
every scene below. Nothing else does, and each later change of the live figure (the
explorer adds and deletes a mesh for every cell clicked) would be sent to them too."""
function drop_cairo_screens!(scene)
    filter!(screen -> !(screen isa CairoMakie.Screen), scene.current_screens)
    foreach(drop_cairo_screens!, scene.children)
    return nothing
end

"""
    live(code; route, png, html, size = nothing, fit = nothing, poster = true)

Serve the figure `code` makes on `route`, and save its poster. A figure that the route
already serves is replaced. `poster = false` leaves the record out, for a second view of
a plot that has one.
"""
function live(code; route, png, html, size = nothing, fit = nothing, poster = true)
    with_figure(code; size, fit) do fig
        # Laid out once, here: each view of it then keeps the user's zoom.
        Makie.update_state_before_display!(fig)
        forget!(route)
        WEB_FIGURES[route] = fig
        push!(ORDER, route)
        while length(ORDER) > LIVE_CAP[]
            release!(first(ORDER))
        end
        # The resizing is bound to the view: a later plot can change WGLMakie's
        # settings before this one is opened, or reloaded.
        Bonito.route!(SERVER[], route => Bonito.App(
            session -> page(MakkerWebViews.view(session, WEB_FIGURES[route]; resize_to = :parent))
        ))
        report_routes()
        poster && save_poster(fig, png; html)
    end
end

"""
    static(code; png, html, size = nothing, fit = nothing)

Export the figure `code` makes as a page that stands alone, and save its poster: what is
left when the session's server cannot start.
"""
function static(code; png, html, size = nothing, fit = nothing)
    with_figure(code; size, fit) do fig
        export_page(fig, html)
        save_poster(fig, png)
    end
end

# ---- The user's view ---------------------------------------------------------

# A view the browser has never painted has no pixels to send, so it answers with
# nothing. That is so for every plot but one when several are drawn at once, since only
# the one the canvas ends up showing is painted; one shown once stays readable.
const NOT_ON_SCREEN =
    "this plot has not been drawn in the canvas, so it has no view to snapshot. Ask " *
    "the user to select its tab there once, then try again."

"""
    snapshot(png; route = nothing)

Save the live figure at `route`, or the one served last if there is one, as the user has
it now. The camera runs in the browser, so the picture has to come from there.

Reports `refused`, and why, for a figure that gives none: that is an ordinary situation
with an instruction for the model, which an error would bury in a backtrace.
"""
function snapshot(png; route = nothing)
    if route === nothing
        isempty(ORDER) && return nothing
        route = last(ORDER)
    end
    haskey(WEB_FIGURES, route) || return report("refused",
        "no live plot for slot '$(basename(route))' (it may have been closed or " *
        "released); re-plot it with plot_julia and try again.")
    screens = WEB_FIGURES[route].scene.current_screens
    i = findfirst(s -> s isa WGLMakie.Screen && isopen(s), screens)
    i === nothing && return report("refused", NOT_ON_SCREEN)
    # A connection that is dead but not closed would hold the tool for the backend's own
    # much longer timeout.
    pending = @async Makie.colorbuffer(screens[i])
    timedwait(() -> istaskdone(pending), 20.0) === :ok || return report("refused",
        "the browser view did not respond to the snapshot request; is its tab still open?")
    picture = try
        fetch(pending)
    catch
        nothing
    end
    (picture === nothing || isempty(picture)) && return report("refused", NOT_ON_SCREEN)
    WGLMakie.PNGFiles.save(png, picture)
    return nothing
end

# ---- Two methods of Makie's that break a click in the browser ------------------

"""Evaluate `method` in `owner` in place of the one that `call` finds, and report under
`name` whether it took: "inert" when the call still lands in the package's own `file`,
whose signature has then moved. Nothing else would say so but a mouse button that does
nothing."""
function replace_method!(name, owner::Module, method::Expr, call, file)
    outcome = try
        Core.eval(owner, method)
        found = Base.invokelatest(which, call...)
        occursin(file, String(found.file)) ? "inert" : "ok"
    catch err
        "error: " * replace(sprint(showerror, err), '\n' => ' ')
    end
    return report(name, outcome)
end

"""
    repair_picking!()

Make a click in the browser reach a figure that picks on it (selecting a cell), before
the session's first web figure.
"""
function repair_picking!()
    # `Makie.getscreen` takes the first screen of the active backend; it asks whether
    # the screen is open and returns it either way. A figure gathers one for each
    # browser view it has had, so that one can be long closed, with no page to ask what
    # is under the pointer, and the click falls through to the camera. This prefers an
    # open one, the newest (a reload can briefly leave two), and removes none: a screen
    # that is still connecting reads as closed too, and pruning took the live view down.
    replace_method!("open_screen", Makie, quote
        function getscreen(scene::Scene, backend = current_backend())
            matches = filter(s -> parentmodule(typeof(s)) === backend, scene.current_screens)
            isempty(matches) && return nothing
            newest = findlast(isopen, matches)
            return newest === nothing ? last(matches) : matches[newest]
        end
    end, (Makie.getscreen, Tuple{Makie.Scene, Module}), "display.jl")
    # WGLMakie's `pick` indexes a buffer that is empty when the screen has no page, and
    # throws. Jutul's 3D explorer picks in a mouse handler, inside the Observables'
    # notification, so every listener behind it is then skipped: the whole left button,
    # with rotation, sliders and menus. `Makie.pick` answers `(nothing, 0)` for a scene
    # without a screen; this gives the same answer for an empty buffer.
    replace_method!("pick", WGLMakie, quote
        function Makie.pick(::Scene, screen::Screen, xy)
            plot_matrix = pick_native(screen, Rect2i(xy..., 1, 1))
            isempty(plot_matrix) && return (nothing, 0)
            return plot_matrix[1, 1]
        end
    end, (Makie.pick, Tuple{Makie.Scene, WGLMakie.Screen, Makie.Vec{2, Float64}}), "picking.jl")
    return nothing
end

end # module
