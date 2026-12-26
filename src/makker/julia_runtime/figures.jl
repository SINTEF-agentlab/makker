# Figures from the session's Julia REPL. The kernel includes this file at its
# start (standard library only: the project may hold no plotting package).
#
# As in a notebook, what the code displays and what a call ends with is saved
# as a PNG into the folder the environment variable MAKKER_FIGURES names, when
# it can be written as one. Makker shows what lands there. A Makie figure is
# drawn by CairoMakie whatever backend is active: that opens no window and
# leaves a figure in a live view with the backend that shows it.

module MakkerFigures

const FOLDER = get(ENV, "MAKKER_FIGURES", "")
const PNG = MIME("image/png")
const MAKIE = Base.PkgId(Base.UUID("ee78f7c6-11fb-53f2-987a-cfe4a2b5a57a"), "Makie")
const CAIRO = Base.PkgId(Base.UUID("13f3f980-e62b-5c42-98c6-ff1f3baf88f0"), "CairoMakie")

# Set by code that shows its own figures (the plot tools), for the eval it is in.
const QUIET = Ref(false)
# What this eval has saved already, so that a figure it displays and then ends
# with is one picture.
const SHOWN = Any[]
# Figures the eval displayed before anything was drawn in them.
const EMPTY = Any[]
# The figure a GLMakie window showed when the last eval ended.
const WINDOW = Ref{Any}(nothing)
const COUNT = Ref(0)

loaded(id) = get(Base.loaded_modules, id, nothing)
from(screen, backend::Symbol) = nameof(parentmodule(typeof(screen))) === backend

"CairoMakie, loaded if the project has it. The backend that was active stays so."
function cairo(makie)
    found = loaded(CAIRO)
    found === nothing || return found
    backend, inline = makie.current_backend(), makie.ALWAYS_INLINE_PLOTS[]
    try
        return Base.require(CAIRO)
    catch
        return nothing
    finally
        makie.set_active_backend!(backend)  # a backend makes itself the active one on load
        makie.inline!(inline)
    end
end

"Take `screen` off `scene` and every scene below it."
function detach!(scene, screen)
    filter!(s -> s !== screen, scene.current_screens)
    foreach(child -> detach!(child, screen), scene.children)
end

"Draw a Makie figure to `path` with CairoMakie."
function draw(makie, backend, fig, path; update)
    scene = makie.get_scene(fig)
    before = copy(scene.current_screens)
    try
        Base.invokelatest(makie.save, path, fig; backend, update)
    finally
        # The screen the save put on the figure would be sent every later change of it.
        for screen in copy(scene.current_screens)
            any(s -> s === screen, before) || detach!(scene, screen)
        end
    end
end

"""Makie makes a screen for WGLMakie before it asks the display stack. It has no
page to draw in, and the next change of the figure would fail on it."""
function drop_pageless!(scene)
    for screen in copy(scene.current_screens)
        from(screen, :WGLMakie) && screen.session === nothing && detach!(scene, screen)
    end
end

"The title of a Makie figure: that of its first titled axis."
function title(fig)
    for block in fig.content
        hasproperty(block, :title) || continue
        words = block.title[]
        words isa AbstractString && !isempty(strip(words)) && return join(split(words), " ")
    end
    return ""
end

"""The Makie figure a plotter's output object carries in its `fig` field, or `x`.
Such an object can show itself as a picture, but only through the active backend."""
function carried(makie, @nospecialize(x))
    x isa makie.FigureLike && return x
    fig = try
        hasproperty(x, :fig) ? getproperty(x, :fig) : nothing
    catch
        nothing
    end
    return fig isa makie.FigureLike ? fig : x
end

"""Save `x` as a picture when it can be one; whether it was. A figure the eval
has saved already is not saved again, unless the code displays it again."""
function still(@nospecialize(x); displayed::Bool = false)
    makie = loaded(MAKIE)
    makie === nothing || (x = carried(makie, x))
    (makie === nothing || !(x isa makie.FigureLike)) && (makie = nothing)
    subject = makie === nothing ? x : makie.get_scene(x)
    !displayed && any(s -> s === subject, SHOWN) && return true
    makie !== nothing && displayed && drop_pageless!(subject)
    fig = makie === nothing ? nothing : makie.get_figure(x)
    if fig !== nothing && isempty(fig.content)
        # Nothing drawn yet. Displayed, it is looked at again when the eval ends.
        displayed && push!(EMPTY, x)
        return displayed
    end
    backend = makie === nothing ? nothing : cairo(makie)
    backend === nothing && !showable(PNG, x) && return false
    name = string(round(Int, 1000 * time()), "-", lpad(COUNT[] += 1, 5, '0'))
    part = joinpath(mkpath(joinpath(FOLDER, "part")), name * ".png")
    try
        if backend === nothing
            open(io -> show(io, PNG, x), part, "w")
        else
            # A figure on a screen keeps the view it has there; a new one is laid out.
            draw(makie, backend, x, part; update = displayed || isempty(subject.current_screens))
        end
        words = fig === nothing ? "" : title(fig)
        isempty(words) || write(joinpath(FOLDER, name * ".txt"), words)
        mv(part, joinpath(FOLDER, name * ".png"))  # whole, or not there
    catch e
        rm(part; force = true)
        e isa InterruptException && rethrow()
        println(stderr, "The figure could not be saved as a picture: ", sprint(showerror, e))
        return false
    end
    push!(SHOWN, subject)
    return true
end

struct Stills <: AbstractDisplay end
const STILLS = Stills()

# Makie shows a figure through the display stack when a display takes a format
# its backend writes: a picture, and for WGLMakie, which draws in a browser
# only, a page. Without one it opens a window, a file viewer or a browser tab.
Base.displayable(::Stills, ::MIME"image/png") = !QUIET[]
function Base.displayable(::Stills, ::MIME"text/html")
    makie = loaded(MAKIE)
    (QUIET[] || makie === nothing) && return false
    backend = makie.current_backend()
    return backend isa Module && nameof(backend) === :WGLMakie
end

function Base.display(d::Stills, @nospecialize(x))
    # What is no picture is for the next display in the stack.
    !QUIET[] && still(x; displayed = true) || throw(MethodError(display, (d, x)))
    return nothing
end

"The current Makie figure when a GLMakie screen shows it, with what tells the two apart."
function windowed()
    makie = loaded(MAKIE)
    fig = makie === nothing ? nothing : makie.current_figure()
    fig === nothing && return nothing
    for screen in makie.get_scene(fig).current_screens
        from(screen, :GLMakie) && return (fig, (objectid(fig), objectid(screen)))
    end
    return nothing
end

function after_eval(@nospecialize(value))
    quiet, QUIET[] = QUIET[], false
    # First in the stack again, above a display a package pushed as it loaded.
    displays = Base.Multimedia.displays
    if isempty(displays) || displays[end] !== STILLS
        filter!(d -> d !== STILLS, displays)
        pushdisplay(STILLS)
    end
    window = windowed()
    try
        quiet && return
        foreach(still, EMPTY)
        value === nothing || still(value)
        # GLMakie shows a figure in its window without asking the display stack.
        window !== nothing && window[2] != WINDOW[] && still(window[1])
    finally
        WINDOW[] = window === nothing ? nothing : window[2]
        empty!(SHOWN)
        empty!(EMPTY)
    end
    return
end

"""Open no window for a figure, for a session whose figures are pictures only. GLMakie
makes itself the backend as it is loaded, now or later: CairoMakie takes over."""
function no_windows()
    function take_over(id)
        id.name == "GLMakie" || return
        loaded(id).activate!(; inline = true, visible = false)
        backend = cairo(loaded(MAKIE))
        backend === nothing || Base.invokelatest(backend.activate!)
        return
    end
    push!(Base.package_callbacks, take_over)
    foreach(take_over, collect(keys(Base.loaded_modules)))
    return
end

if !isempty(FOLDER) && isdefined(Main, :AFTER_EVAL)
    pushdisplay(STILLS)
    push!(Main.AFTER_EVAL, after_eval)
end

end # module
