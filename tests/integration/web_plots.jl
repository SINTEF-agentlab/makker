# The web surface's plots without a browser: the figure's size, the live routes, the
# poster, and the user's view. Called after `using Makker`.
using Test
import WGLMakie, CairoMakie

const P = Makker.MakkerWebPlots
const M = WGLMakie.Makie
const B = WGLMakie.Bonito
const FIGURES = Makker.MakkerPlots.WEB_FIGURES

"What `f` printed, by the name each line was reported under."
function reports(f)
    path, io = mktemp()
    redirect_stdout(f, io)
    close(io)
    return Dict(match(r"^__MAKKER_PLOT__ (\w+)=(.*)$", l).captures for l in eachline(path)
        if startswith(l, "__MAKKER_PLOT__"))
end

figure(; kw...) = (fig = M.Figure(; kw...); M.lines!(M.Axis(fig[1, 1]), 1:3); fig)
screens(scene) = [scene.current_screens; reduce(vcat, screens.(scene.children); init = [])]

@testset "a figure fits its panel" begin
    # A panel at least as large, shaped much like it: the panel's own size, no bands.
    @test P.fit_target((1000, 800), (1200, 900)) == (1200, 900)
    # Never below the size its code chose; the browser scales the result down.
    @test P.fit_target((1000, 900), (1200, 800)) == (1350, 900)
    @test P.fit_target((1600, 800), (700, 901)) == (1600, 1200)
    # A tall figure in a flat panel is widened by half, not stretched flat.
    @test P.fit_target((800, 1000), (1600, 900)) == (1200, 1000)
    @test P.fit_target((4000, 3000), (500, 400)) == (1500, 1200)

    fig = figure(size = (600, 400))
    P.set_size!(fig, nothing, (900, 700))
    @test P.pixels(fig) == (900, 700)
    P.set_size!(fig, (640, 480), (900, 700))  # a size asked for wins
    @test P.pixels(fig) == (640, 480)
end

@testset "a layout too wide for its canvas gets a larger one" begin
    fixed(n) = (fig = M.Figure(size = (600, 200));
        foreach(i -> M.Button(fig[1, i], width = 100), 1:n); fig)
    fig = fixed(7)
    @test P.overflow(fig)[1] > 0
    P.grow_to_content!(fig, (800, 200))
    @test all(iszero, P.overflow(fig)) && P.pixels(fig)[1] <= 1200
    # One that fits at no size stops at half as much again as its authored one.
    fig = fixed(20)
    P.grow_to_content!(fig, (600, 200))
    @test P.pixels(fig) == (900, 200)
end

@testset "live figures" begin
    server = reports() do
        P.start_server(8000 + rand(1:900); proxy_url = "/live/s/", secret = "key")
    end
    again = reports(() -> P.start_server(1; proxy_url = "/other/", secret = "other"))
    @test again == server  # the server that runs, its port and its secret
    @test server["secret"] == "key" && server["port"] == string(P.SERVER[].port)

    mktempdir() do dir
        code = "fig = WGLMakie.Figure(size = (600, 400)); WGLMakie.lines!(WGLMakie.Axis(fig[1, 1]), 1:3); fig"
        files(name) = (png = joinpath(dir, "$name.png"), html = joinpath(dir, "$name.html"))
        serve(name; kw...) = reports(() -> P.live(code; route = "/key/viz/$name", files(name)..., kw...))
        routes() = [r for r in first.(P.SERVER[].routes.table) if startswith(string(r), "/key/")]

        told = serve("a"; fit = (900, 700))
        @test told == Dict("authored" => "600x400", "size" => "900x700", "live_routes" => "/key/viz/a")
        @test isfile(files("a").png) && !isfile(files("a").html)
        fig = FIGURES["/key/viz/a"]
        # The poster's screen would be sent every later change of the live figure.
        @test !any(s -> s isa CairoMakie.Screen, screens(fig.scene))
        @test M.current_backend() === WGLMakie

        # The same slot again replaces its figure, and is then the last one served.
        @test serve("b"; poster = false)["live_routes"] == "/key/viz/a /key/viz/b"
        @test !isfile(files("b").png)
        @test serve("a")["live_routes"] == "/key/viz/b /key/viz/a"
        @test FIGURES["/key/viz/a"] !== fig && length(routes()) == 2

        # Beyond the cap the oldest goes.
        cap, P.LIVE_CAP[] = P.LIVE_CAP[], 2
        @test serve("c")["live_routes"] == "/key/viz/a /key/viz/c"
        P.LIVE_CAP[] = cap
        @test Set(keys(FIGURES)) == Set(routes()) == Set(["/key/viz/a", "/key/viz/c"])

        # A panel that changed: in place, and told the size it really got.
        @test reports(() -> P.refit("/key/viz/c", (800, 500))) == Dict("size" => "800x500")
        @test isempty(reports(() -> P.refit("/key/viz/gone", (800, 500))))
        # Makie can throw for a view that is gone, once the figure has its new size.
        M.on(_ -> error("no page"), FIGURES["/key/viz/c"].scene.viewport)
        @test reports(() -> P.refit("/key/viz/c", (700, 500))) == Dict("size" => "700x500")

        # What cannot be pictured says why. No browser has drawn these.
        refused(; kw...) = reports(() -> P.snapshot(joinpath(dir, "view.png"); kw...))["refused"]
        @test occursin("select its tab there once", refused())
        @test occursin("no live plot for slot 'b'", refused(route = "/key/viz/b"))

        @test reports(() -> P.close_plots("/key/viz/a"))["live_routes"] == "/key/viz/c"
        @test reports(() -> P.close_plots())["live_routes"] == ""
        @test isempty(FIGURES) && isempty(routes())
        @test isempty(reports(() -> P.snapshot(joinpath(dir, "view.png"))))
        @test !isfile(joinpath(dir, "view.png"))

        # Without a server: a page that stands alone, and the same poster.
        told = reports(() -> P.static(code; files("alone")..., size = (640, 480)))
        @test told == Dict("authored" => "600x400", "size" => "640x480")
        @test isfile(files("alone").png) && filesize(files("alone").html) > 10_000

        # A figure CairoMakie cannot draw has the page as its record.
        bad = (png = joinpath(dir, "missing", "\0", "x.png"), html = joinpath(dir, "bad.html"))
        P.save_poster(figure(), bad.png; bad.html)
        @test isfile(bad.html) && M.current_backend() === WGLMakie
    end
end

@testset "GLMakie draws the poster of a 3D figure" begin
    # A blue box, and behind it a red one that is painted later.
    function boxes(more! = identity)
        fig = M.Figure(size = (300, 300))
        scene = M.LScene(fig[1, 1]; show_axis = false)
        for (corner, color) in ((2, :blue), (0, :red))
            M.mesh!(scene, M.Rect3f(M.Point3f(corner), M.Vec3f(1)); color, shading = M.NoShading)
        end
        more!(scene)
        return fig
    end
    middle(png) = (img = WGLMakie.PNGFiles.load(png); img[size(img) .÷ 2...])
    mktempdir() do dir
        fig, png = boxes(), joinpath(dir, "boxes.png")
        @test P.gl_draws(fig)
        P.save_poster(fig, png)
        @test size(WGLMakie.PNGFiles.load(png)) == (600, 600)  # as large as CairoMakie's
        @test M.blue(middle(png)) > M.red(middle(png))  # the nearest, as in the live view
        @test isempty(screens(fig.scene)) && M.current_backend() === WGLMakie
    end
    # What GLMakie draws first would stay empty in the live view, and what is flat.
    @test !P.gl_draws(boxes(s -> M.surface!(s, 0:1, 0:1, rand(2, 2))))
    @test !P.gl_draws(boxes(s -> M.volume!(s, rand(3, 3, 3))))
    @test !P.gl_draws(figure())
end

@testset "a click reaches a figure that picks on it" begin
    # Canaries over Makie's and WGLMakie's own methods: "inert" once one has moved, and
    # then a mouse button silently does nothing in the browser. When a method no longer
    # needs replacing upstream, drop it here.
    @test reports(P.repair_picking!) == Dict("open_screen" => "ok", "pick" => "ok")
    fig = figure()
    closed, connecting = WGLMakie.Screen(fig.scene), WGLMakie.Screen(fig.scene)
    append!(empty!(fig.scene.current_screens), [closed, connecting])
    @test M.getscreen(fig.scene, WGLMakie) === connecting  # none is open: the newest
    @test M.getscreen(fig.scene, CairoMakie) === nothing
    @test M.pick(fig.scene, closed, M.Vec(1.0, 1.0)) == (nothing, 0)
end
