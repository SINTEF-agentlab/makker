"""Browser views of live web figures: a new connection takes the figure over.

WGLMakie 0.13 closes a figure's scene and deletes its cached render data when any of
its views closes (MakieOrg/Makie.jl#2957), and a later view gets each plot's first
render plus only the glyphs an earlier browser had not seen. Bonito closes a reloaded
page's old session about 30 s later, so a reloaded plot froze. The web UI keeps one
frame per live figure, so a new view closes the earlier ones now and drops the cached
render data, then renders from the figure's current values. For phones it also adds
touch (`touch.js`), which Makie has none of (MakieOrg/Makie.jl#1429), and textures
their graphics can read (`float_textures.js`). A hidden view lets go of its graphics
memory (`rest.js`).
"""
module MakkerWebViews

import WGLMakie
const Makie = WGLMakie.Makie
const Bonito = WGLMakie.Bonito
using WGLMakie.Bonito: @js_str, Observable, on
using ..MakkerControls: MakkerControls
using ..MakkerLive: MakkerLive

function page_script(name)
    path = joinpath(@__DIR__, name)
    include_dependency(path)
    return Bonito.JSCode([Bonito.JSString(read(path, String))])
end
const TOUCH = page_script("touch.js")
const FLOAT_TEXTURES = page_script("float_textures.js")
const REST = page_script("rest.js")

# The WGLMakie internals used here are unchanged from 0.13.13 through 0.13.17.
supported() = v"0.13.13" <= Base.pkgversion(WGLMakie) < v"0.14"

"""
    serve(port; proxy_url)

Start the session's Bonito server. What it handles, and so every callback and redraw
of its figures, runs on the figures' thread when they can have one (`MakkerLive`).
"""
function serve(port::Integer; proxy_url)
    # Before 5.3 Bonito takes no handler.
    if hasfield(Bonito.Server, :handler) && MakkerLive.start!()
        handler = context -> MakkerLive.call(() -> Bonito.HTTPServer.delegate(context))
        return Bonito.Server("127.0.0.1", port; proxy_url, handler)
    end
    return Bonito.Server("127.0.0.1", port; proxy_url)
end

# The browser session showing each figure (keyed by its scene, since a Figure is
# immutable), so dropping its route can close it.
const SESSIONS = WeakKeyDict{Makie.Scene, Bonito.Session}()

"""
    view(session, fig; screen_config...)

Render `fig` into a browser `session`, taking it over from any earlier view.
"""
function view(session::Bonito.Session, fig::Makie.Figure; screen_config...)
    # Before WGLMakie's own scripts, so before the first texture.
    Bonito.evaljs(session, js"($(FLOAT_TEXTURES))()")
    add_touch!(session, fig)
    supported() || return WGLMakie.WithConfig(fig; screen_config...)
    scene = fig.scene
    for screen in copy(scene.current_screens)
        screen isa WGLMakie.Screen || continue
        old = screen.session
        close(screen)
        # Without a scene, the old polling loop's own close leaves the figure alone.
        empty!(screen)
        # A stale screen on a child scene would make later plot inserts throw.
        detach!(scene, screen)
        # Its delayed close would otherwise close the scene under the new view.
        isnothing(old) || close(Bonito.root_session(old))
    end
    Makie.for_each_atomic_plot(scene) do plot
        WGLMakie.delete_wgl_robj!(nothing, plot)
        if haskey(plot.attributes, :glyph_data)
            delete!(plot.attributes, :glyph_data; recursive = true)
        end
    end
    # Not WithConfig, which resets axis limits on every view: the figure is laid out
    # once when it is served, so a reload keeps the user's zoom.
    config = Makie.merge_screen_config(WGLMakie.ScreenConfig, Dict{Symbol, Any}(screen_config))
    SESSIONS[scene] = session
    Bonito.evaljs(session, js"$(scene).then($(REST))")
    show_labels(scene)
    return WGLMakie.render_with_init(WGLMakie.Screen(scene, config), session, scene, fig)
end

"""Let the browser `session` that shows `fig` work it by touch."""
function add_touch!(session::Bonito.Session, fig::Makie.Figure)
    areas = Observable(touch_areas(fig))
    asked = Observable(0.0)
    function read_again(_)
        now = touch_areas(fig)
        now == areas[] || (areas[] = now)
        return
    end
    # At each touch (a window changes size, code adds an axis), and as a menu opens.
    on(read_again, session, asked)
    for block in fig.content
        block isa Makie.Menu && on(read_again, session, block.is_open)
    end
    # The script waits for the scene, which WGLMakie puts on the page later.
    Bonito.evaljs(
        session, js"""$(fig.scene).then(scene => ($(TOUCH))(scene.screen.canvas, $(areas), $(asked)))"""
    )
    return nothing
end

"""
    touch_areas(fig)

What a finger meets in `fig`, for `touch.js`: `[kind, left, top, right, bottom, button]`
each, in shares of the figure from its top left corner. `button` is the mouse button
that a finger dragged there stands for.
"""
function touch_areas(fig::Makie.Figure)
    width, height = Makie.widths(fig.scene.viewport[])
    areas = Vector{Any}[]
    function add!(kind, box, button = LEFT)
        (left, low), (right, high) = extrema(box)
        push!(areas, Any[kind, left / width, 1 - high / height, right / width, 1 - low / height, button])
        return
    end
    for block in fig.content
        if block isa Makie.AbstractAxis  # 2D or 3D
            add!("axis", block.scene.viewport[], drag_button(block))
        elseif MakkerControls.kind(block) !== nothing
            add!("control", block.layoutobservables.computedbbox[])
        elseif block isa Makie.SliderGrid
            for slider in block.sliders
                add!("control", slider.layoutobservables.computedbbox[])
            end
        end
        if block isa Makie.Menu && block.is_open[]
            foreach(list -> add!("menu", list.viewport[]), block.blockscene.children)
        end
    end
    return areas
end

# As a browser's MouseEvent.buttons counts them.
const LEFT = 1
const BUTTONS = Dict(Makie.Mouse.left => LEFT, Makie.Mouse.right => 2, Makie.Mouse.middle => 4)

"""The mouse button for one finger dragged on an axis. A 2D axis pans, as a map does
under a finger, where the mouse's left button would zoom to a rectangle."""
drag_button(::Any) = LEFT
function drag_button(ax::Makie.Axis)
    active, _ = get(Makie.interactions(ax), :dragpan, (false, nothing))
    return active ? get(BUTTONS, ax.panbutton[], LEFT) : LEFT
end

# The hover inspectors that `show_labels` serves already.
const INSPECTORS = WeakKeyDict{Any, Nothing}()

"""
    show_labels(scene)

Have a figure's hover labels drawn on the figures' thread too. A `DataInspector` draws
them in a task that takes each hover from a channel. The code that made it started that
task, so it runs on the session's thread, and only once the code there waits.
"""
function show_labels(scene)
    inspector = scene.data_inspector
    (MakkerLive.THREAD[] == 0 || isnothing(inspector) || haskey(INSPECTORS, inspector)) && return
    hasproperty(inspector, :hover_channel) || return
    INSPECTORS[inspector] = nothing
    @async for _ in inspector.hover_channel
        isopen(scene) && Makie.on_hover(inspector)
    end
    return
end

"""
    drop!(figures, route)

Remove `route` from the live-figure table and close its figure's browser page, unless
another route still serves the figure. WGLMakie then stops the view's updates and
frees its render data now, rather than after the browser leaves and Bonito's grace
period ends.
"""
function drop!(figures::AbstractDict, route)
    fig = pop!(figures, route, nothing)
    (fig isa Makie.Figure && !any(other -> other === fig, values(figures))) || return nothing
    session = pop!(SESSIONS, fig.scene, nothing)
    isnothing(session) || close(session)
    return nothing
end

function detach!(scene, screen)
    filter!(s -> s !== screen, scene.current_screens)
    foreach(child -> detach!(child, screen), scene.children)
    return nothing
end

end # module
