module Makker

# Makker's Julia runtime, the same for every plugin: figure capture (plots.jl,
# web_plots.jl), a figure's controls (controls.jl), ensemble helpers (ensemble.jl), and a
# generic-Makie warm-up. A plugin's solve/plot warm-up lives in its own warm
# package. See docs/architecture.md ("Plugins are data").

using PrecompileTools: @compile_workload, @setup_workload

# Every Makie backend a session can hold at once, so the workload below bakes in the
# world it will run in. Loading a backend invalidates code specialised against the
# ones already loaded, so a backend that arrives after the bake discards it. GLMakie
# last: a backend activates itself on load, and a native session wants it current.
import CairoMakie
import WGLMakie
import GLMakie

include("ensemble.jl")   # submodule MakkerEnsemble (Distributed addprocs + pmap)
include("live.jl")       # submodule MakkerLive (live figures beside running code)
include("plots.jl")      # submodule MakkerPlots (native and web figure capture)
include("controls.jl")   # submodule MakkerControls (a figure's sliders, menus, camera)
include("web_views.jl")  # submodule MakkerWebViews (live browser views)
include("web_plots.jl")  # submodule MakkerWebPlots (web figures: size, server, poster)

using .MakkerEnsemble: run_ensemble, warm_addprocs
export run_ensemble, warm_addprocs
using .MakkerControls: figure_controls, set_figure_control!, set_figure_view!
export figure_controls, set_figure_control!, set_figure_view!

# A tiny 2D figure exercising the lines!/scatter! + save path, which warms the Makie
# core. There is no GLMakie save here: opening a GL screen can take the process down
# with a signal no `try` catches (GLMakie before 0.13.17 with no monitor attached), and
# nothing loads in place of this package when it does not build. The warm packages
# bake GL saves of their plugin's figures; when they fail, sessions load without them.
function _warm_draw(Backend)
    fig = Backend.Figure(size = (96, 96))
    ax = Backend.Axis(fig[1, 1])
    Backend.lines!(ax, 1:3, [1.0, 2.0, 1.5])
    Backend.scatter!(ax, 1:3, [1.0, 2.0, 1.5])
    return fig
end

# The shapes a saved PNG is made of: a labelled 2D axis with a legend (rate curves)
# and a 3D axis with a surface and a colorbar. CairoMakie renders the web posters that
# GLMakie does not (`MakkerWebPlots.gl_draws`), and its own workload -- which used to
# cover these draw paths -- is off on Windows, where it does not fit
# (makker.sysimage_build.WINDOWS_ENV_PREFERENCES). So bake what we save rather than the
# general case.
function _warm_poster(Backend)
    fig = Backend.Figure(size = (96, 96))
    ax = Backend.Axis(fig[1, 1], title = "t", xlabel = "x", ylabel = "y")
    Backend.lines!(ax, 1:3, [1.0, 2.0, 1.5], label = "a")
    Backend.scatter!(ax, 1:3, [1.0, 2.0, 1.5], label = "b")
    Backend.axislegend(ax)
    ax3 = Backend.Axis3(fig[2, 1])
    plot = Backend.surface!(ax3, 1:4, 1:4, [Float64(i + j) for i in 1:4, j in 1:4])
    Backend.Colorbar(fig[2, 2], plot)
    return fig
end

"""
    warm_figure(build)

Draw the native figure `build` makes and save it, for a plugin's warm package:
with GLMakie, as the terminal's picture is, then with CairoMakie, as a web
poster may be. Neither save is warm from the other.

Both `activate!` calls around them are load-bearing, not tidiness. The first: the
Cairo save leaves CairoMakie current, and the interactive plotters refuse to build
under a non-interactive backend, so the next figure would throw. The last: a warm-up
also runs in a live kernel from the smoke test, and must not leave a backend behind
that the session's own plotting cannot use.
"""
function warm_figure(build)
    GLMakie.activate!(visible = false)
    fig = MakkerPlots._given_figure(build())
    mktempdir() do dir
        GLMakie.save(joinpath(dir, "native.png"), fig)
        CairoMakie.activate!()
        CairoMakie.save(joinpath(dir, "poster.png"), fig)
    end
    GLMakie.activate!(visible = false)
    return nothing
end

"""
    warm_web_figure(build)

`warm_figure` for the web surface: WGLMakie is active while `build` runs, where a
package can choose other buffers and attributes, so a native figure does not warm it.
"""
function warm_web_figure(build)
    fig = MakkerWebPlots.captured(build)
    MakkerWebPlots.set_size!(fig, nothing, (1000, 700))
    mktempdir() do dir
        png = joinpath(dir, "poster.png")
        MakkerWebPlots.save_poster(fig, png)
        isfile(png) || error("The poster could not be drawn.")
    end
    return nothing
end

# Compile the live web view path: a first view, then a second that takes the figure
# over and rebuilds WGLMakie's render data. An offline page serializes at once, with no
# browser round trip. Best-effort: a failure here only costs first-view compile time.
function _warm_web()
    MakkerWebViews.supported() || return nothing
    Bonito = WGLMakie.Bonito
    WGLMakie.activate!()
    fig = _warm_poster(WGLMakie)
    MakkerWebPlots.set_size!(fig, nothing, (120, 90))
    WGLMakie.Makie.update_state_before_display!(fig)
    pages = [Bonito.Session(Bonito.NoConnection(); asset_server = Bonito.NoServer()) for _ in 1:2]
    try
        for page in pages
            app = Bonito.App(s -> MakkerWebPlots.page(MakkerWebViews.view(s, fig)))
            show(IOBuffer(), Bonito.session_dom(page, app))
        end
    catch
    finally
        foreach(close, pages)
    end
    return nothing
end

@setup_workload begin
    @compile_workload begin
        MakkerLive.uses_figures(Meta.parseall("x = map(sin, 1:3); f(x) = x"))
        MakkerLive.uses_figures(run_ensemble)
        foreach(empty!, (MakkerLive.CAN_DRAW, MakkerLive.PLOTTERS))  # for this session's packages
        MakkerLive.run_statements(:(1 + 1; nothing))
        _warm_web()
        CairoMakie.activate!()
        mktempdir() do dir
            CairoMakie.save(joinpath(dir, "warm-cairo.png"), _warm_draw(CairoMakie))
            MakkerWebPlots.save_poster(_warm_poster(CairoMakie), joinpath(dir, "warm-poster.png"))
        end
    end
end

end # module
