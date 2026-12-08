"""A figure's controls, for code where a hand would use the mouse.

A viewer's sliders, menus, toggles and buttons are Makie blocks in the figure's
layout, each with an observable behind it. `figure_controls` lists them with the
text beside each one, `set_figure_control!` sets one, and `set_figure_view!`
turns a 3D camera. A live view or a window follows, since it shows that figure.

The figure is the value a plotter returned (a Figure, or what carries one), or
the slot of a plot that a plot tool shows. A submodule of the Makker package,
which exports the three names.
"""
module MakkerControls

import GLMakie
const Makie = GLMakie.Makie
using ..MakkerPlots: MakkerPlots

export figure_controls, set_figure_control!, set_figure_view!

const V3 = Makie.Vec3{Float64}

function figure(x)
    fig = x isa AbstractString ? MakkerPlots.shown_figure(x) : MakkerPlots._given_figure(x)
    fig === nothing || return fig
    throw(ArgumentError(x isa AbstractString ?
        "no plot is shown under the slot $(repr(x)). Give the figure itself: what " *
        "the plot code ended with, or `current_figure()`." :
        "$(typeof(x)) is not a figure. Give a Makie figure, what a plotter returned, " *
        "or the slot of a plot that is shown."))
end

# One method of each for every kind of control: its name, what it holds now,
# what it can hold, and how it is set.
kind(::Any) = nothing
kind(::Makie.Slider) = :slider
kind(::Makie.IntervalSlider) = :range
kind(::Makie.Menu) = :menu
kind(::Makie.Toggle) = :toggle
kind(::Makie.Button) = :button
kind(::Makie.Textbox) = :textbox

value(b::Makie.Slider) = b.value[]
value(b::Makie.IntervalSlider) = b.interval[]
value(b::Makie.Menu) = get(options(b), b.i_selected[], nothing)
value(b::Makie.Toggle) = b.active[]
value(::Makie.Button) = nothing
value(b::Makie.Textbox) = b.stored_string[]

options(b::Makie.Menu) = String[Makie.optionlabel(o) for o in b.options[]]

choices(::Any) = ""
choices(b::Union{Makie.Slider, Makie.IntervalSlider}) = "in " * span(b.range[])
choices(b::Makie.Menu) = "of " * join(repr.(options(b)), ", ")

span(r::AbstractRange) = step(r) == 1 ? "$(first(r)):$(last(r))" : "$(first(r)):$(step(r)):$(last(r))"
span(r) = "$(first(r)) to $(last(r)) ($(length(r)) values)"

set!(b::Makie.Slider, v::Real) = Makie.set_close_to!(b, v)
set!(b::Makie.IntervalSlider, v::Union{Tuple{Real, Real}, AbstractVector{<:Real}}) =
    Makie.set_close_to!(b, v[1], v[2])
set!(b::Makie.Toggle, v::Bool) = (b.active[] = v)
set!(b::Makie.Button, ::Nothing) = (b.clicks[] += 1)
set!(b::Makie.Textbox, v::AbstractString) = Makie.set!(b, String(v))
set!(b::Makie.Menu, v::Integer) = (checkbounds(b.options[], v); b.i_selected[] = v)
function set!(b::Makie.Menu, v::AbstractString)
    names = options(b)
    hits = findall(n -> lowercase(n) == lowercase(v), names)
    isempty(hits) && (hits = findall(n -> occursin(lowercase(v), lowercase(n)), names))
    length(hits) == 1 || throw(ArgumentError(
        (isempty(hits) ? "no option" : "more than one option") *
        " matches $(repr(v)); the options are " * join(repr.(names), ", ")))
    b.i_selected[] = only(hits)
end

const TAKES = Dict(
    :slider => "a number", :range => "a (low, high) pair", :menu => "an option's name or number",
    :toggle => "true or false", :checkbox => "true or false", :textbox => "a string",
    :button => "no value: it is pressed",
)

if isdefined(Makie, :Checkbox)  # a newer block: an older Makie has none
    kind(::Makie.Checkbox) = :checkbox
    value(b::Makie.Checkbox) = b.checked[]
    set!(b::Makie.Checkbox, v::Bool) = (b.checked[] = v)
end

struct Control
    kind::Symbol
    label::String
    block::Any
end

place(block) = block.layoutobservables.gridcontent[]

"""The text beside a control, which carries none of its own: a label in its row
of the grid, the nearest one, else a label in the row above it."""
function label_of(block, labels)
    spot = place(block)
    (spot === nothing || spot.parent === nothing) && return ""
    rows, cols = spot.span.rows, spot.span.cols
    shared(a, b) = !isempty(intersect(a, b))
    near = [
        (l, place(l).span) for l in labels if
        place(l) !== nothing && place(l).parent === spot.parent
    ]
    beside = filter(((_, s),) -> shared(s.rows, rows), near)
    gap((_, s)) = min(abs(first(s.cols) - last(cols)), abs(first(cols) - last(s.cols)))
    isempty(beside) || return string(argmin(gap, beside)[1].text[])
    above = filter(((_, s),) -> last(s.rows) == first(rows) - 1 && shared(s.cols, cols), near)
    return isempty(above) ? "" : string(first(above)[1].text[])
end

function controls(fig::Makie.Figure)
    labels = [b for b in fig.content if b isa Makie.Label && !isempty(strip(string(b.text[])))]
    found = Control[]
    for block in fig.content
        if block isa Makie.SliderGrid  # its sliders are its own, with their labels
            for (label, slider) in zip(block.labels, block.sliders)
                push!(found, Control(:slider, string(label.text[]), slider))
            end
        elseif block isa Makie.Button
            push!(found, Control(:button, string(block.label[]), block))
        elseif kind(block) !== nothing
            push!(found, Control(kind(block), label_of(block, labels), block))
        end
    end
    return found
end

function line(n::Integer, c::Control)
    now = value(c.block)
    words = [lpad(n, 3), rpad(c.kind, 8), repr(c.label)]
    now === nothing || push!(words, "= " * repr(now))
    isempty(choices(c.block)) || push!(words, choices(c.block))
    return join(words, "  ")
end

"The 3D views of a figure: scenes with a 3D camera, and 3D axes."
views(fig::Makie.Figure) = [
    b for b in fig.content if
    b isa Makie.Axis3 || (b isa Makie.LScene && Makie.cameracontrols(b.scene) isa Makie.Camera3D)
]

"""Which way along z a camera holds up: +1, or -1 in a scene that has depth
downwards. Makie turns a camera about z, and keeps in `upvector` the camera's own
up, which leans with the view, so only its sign along z is the scene's."""
upright(cam) = cam.upvector[][3] < 0 ? -1.0 : 1.0

"Where a 3D camera stands, seen from the point it looks at: angles in degrees."
function standing(cam)
    at = V3(cam.lookat[])
    d = V3(cam.eyeposition[]) - at
    distance = sqrt(sum(abs2, d))
    azimuth = mod(rad2deg(atan(d[2], d[1])), 360)
    elevation = rad2deg(asin(clamp(upright(cam) * d[3] / distance, -1, 1)))
    return (; azimuth, elevation, distance, at)
end

short(x) = round(x; sigdigits = 4)

function line(n::Integer, ax::Makie.Axis3)
    return "$(lpad(n, 3))  3D axis  azimuth $(short(rad2deg(ax.azimuth[])))°, " *
           "elevation $(short(rad2deg(ax.elevation[])))°"
end

function line(n::Integer, block::Makie.LScene)
    s = standing(Makie.cameracontrols(block.scene))
    return "$(lpad(n, 3))  3D scene  azimuth $(short(s.azimuth))°, elevation $(short(s.elevation))°, " *
           "distance $(short(s.distance)), looks at ($(join(short.(s.at), ", ")))"
end

function turn!(ax::Makie.Axis3; azimuth, elevation, zoom, lookat)
    zoom === nothing && lookat === nothing || throw(ArgumentError(
        "a 3D axis is turned by azimuth and elevation; its limits set what it shows"))
    azimuth === nothing || (ax.azimuth[] = deg2rad(azimuth))
    elevation === nothing || (ax.elevation[] = deg2rad(elevation))
    return
end

function turn!(block::Makie.LScene; azimuth, elevation, zoom, lookat)
    cam = Makie.cameracontrols(block.scene)
    up, now = upright(cam), standing(cam)
    az = deg2rad(something(azimuth, now.azimuth))
    # Straight above or below, the camera has no way left to tell which side is up.
    el = deg2rad(clamp(something(elevation, now.elevation), -89.9, 89.9))
    at = lookat === nothing ? now.at : V3(lookat...)
    out = V3(cos(el) * cos(az), cos(el) * sin(az), up * sin(el))
    eye = at + now.distance / something(zoom, 1) * out
    Makie.update_cam!(block.scene, cam, eye, at, V3(0, 0, up))
    return
end

"""
    figure_controls(fig)

Print the controls of a figure, numbered: each one's kind, the text beside it,
its value, and what it can be set to. Then the figure's 3D views with where
their cameras stand. `fig` is a figure, what a plotter returned, or the slot of
a plot that is shown.
"""
function figure_controls(fig)
    f = figure(fig)
    found, seen = controls(f), views(f)
    println(isempty(found) ? "The figure has no controls." : "Controls:")
    foreach(((n, c),) -> println(line(n, c)), enumerate(found))
    isempty(seen) || println("3D views:")
    foreach(((n, v),) -> println(line(n, v)), enumerate(seen))
    return
end

"The control `which` names: its number in the list, or the text beside it."
function pick(found, which::Integer, value)
    checkbounds(Bool, found, which) && return which
    throw(ArgumentError("the figure has $(length(found)) controls; there is no number $which"))
end

function pick(found, which::AbstractString, value)
    name = lowercase(strip(which))
    hits = findall(c -> lowercase(strip(c.label)) == name, found)
    isempty(hits) && (hits = findall(c -> occursin(name, lowercase(c.label)), found))
    # A menu and the slider under it can share a label: the value says which is meant.
    fitting = filter(n -> applicable(set!, found[n].block, value), hits)
    length(fitting) == 1 && return only(fitting)
    length(hits) == 1 && return only(hits)
    throw(ArgumentError(isempty(hits) ?
        "no control has $(repr(which)) beside it; `figure_controls` lists them" :
        "$(repr(which)) fits the controls numbered $(join(hits, ", ")); give the number"))
end

"""
    set_figure_control!(fig, which, value)
    set_figure_control!(fig, which)          # press a button

Set one control of a figure, as a hand on it would: a slider to a number (the
nearest it can hold), a range slider to a `(low, high)` pair, a menu to an
option by name or number, a toggle or checkbox to `true` or `false`, a text box
to a string. `which` is the text beside the control, or a part of it, or its
number in `figure_controls`.

Prints the control as it then stands and returns the figure, so a call that
ends with this one also gives a picture of the result.
"""
function set_figure_control!(fig, which::Union{AbstractString, Integer}, value = nothing)
    f = figure(fig)
    found = controls(f)
    n = pick(found, which, value)
    c = found[n]
    applicable(set!, c.block, value) || throw(ArgumentError(
        "the $(c.kind) $(repr(c.label)) takes $(TAKES[c.kind]), not $(repr(value))"))
    set!(c.block, value)
    println(line(n, controls(f)[n]))  # listed again: the text beside it can follow the value
    return f
end

"""
    set_figure_view!(fig; azimuth, elevation, zoom, lookat, scene = 1)

Turn the camera of a figure's 3D view. `azimuth` is the side the camera stands
on, in degrees in the x-y plane: 0 on the +x side, 90 on the +y side.
`elevation` is its height in degrees above that plane, towards the side the
view holds up; 90 looks straight down. `zoom` divides its distance (2 is twice
as close), and `lookat` is the point it looks at, in the scene's coordinates.
What is left out stays as it is. `scene` chooses among several 3D views.

A 3D axis takes the two angles only. Prints where the camera then stands and
returns the figure.
"""
function set_figure_view!(fig; azimuth = nothing, elevation = nothing, zoom = nothing,
        lookat = nothing, scene::Integer = 1)
    f = figure(fig)
    seen = views(f)
    checkbounds(Bool, seen, scene) || throw(ArgumentError(
        isempty(seen) ? "the figure has no 3D view" : "the figure has $(length(seen)) 3D views"))
    turn!(seen[scene]; azimuth, elevation, zoom, lookat)
    println(line(scene, seen[scene]))
    return f
end

end # module
