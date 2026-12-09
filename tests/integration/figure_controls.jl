# Run in a kernel that has loaded Makker (`using Makker`).
using Test
import GLMakie

const M = GLMakie.Makie
const C = Makker.MakkerControls

"What `f` prints."
printed(f) = mktemp() do path, io
    redirect_stdout(f, io)
    flush(io)
    read(path, String)
end

@testset "a figure's controls" begin
    fig = M.Figure()
    panel = fig[1, 1] = M.GridLayout()
    title = M.Label(panel[1, 1:2], "Step: 1/9")  # above its slider, and following it
    step = M.Slider(panel[2, 1:2], range = 1:9)
    M.on(v -> title.text[] = "Step: $v/9", step.value)
    field = M.Menu(panel[3, 1], options = ["Pressure", "Saturation", "Temperature"])
    M.Label(panel[3, 2], "Field")
    band = M.IntervalSlider(panel[4, 1:2], range = 0:0.1:1)  # under the menu, with no text of its own
    lines = M.Toggle(panel[5, 1])
    M.Label(panel[5, 2], "Mesh lines")
    wells = M.Checkbox(panel[6, 1])
    M.Label(panel[6, 2], "Wells")
    next = M.Button(panel[7, 1], label = "Next")
    M.on(_ -> M.set_close_to!(step, step.value[] + 1), next.clicks)
    case = M.Textbox(panel[8, 1], placeholder = "name")
    M.Label(panel[8, 2], "Case")
    grid = M.SliderGrid(fig[2, 1], (label = "Rate", range = 0:10:100), (label = "Depth", range = 1:5))

    @testset "listed with the text beside each" begin
        list = printed(() -> figure_controls(fig))
        for row in [
                "1  slider    \"Step: 1/9\"  = 1  in 1:9",
                "2  menu      \"Field\"  = \"Pressure\"  of \"Pressure\", \"Saturation\", \"Temperature\"",
                "3  range     \"Field\"  = (0.0, 1.0)  in 0.0:0.1:1.0",
                "4  toggle    \"Mesh lines\"  = false",
                "5  checkbox  \"Wells\"  = false",
                "6  button    \"Next\"\n",
                "7  textbox   \"Case\"",
                "8  slider    \"Rate\"  = 0  in 0:10:100",
                "9  slider    \"Depth\"  = 1  in 1:5",
            ]
            @test occursin(row, list)
        end
        @test !occursin("3D views", list)
        @test occursin("no controls", printed(() -> figure_controls(M.Figure())))
    end

    @testset "set by the text, a part of it, or the number" begin
        said = printed(() -> @test set_figure_control!(fig, "step", 7) === fig)
        @test step.value[] == 7
        @test occursin("\"Step: 7/9\"  = 7", said)  # as it stands after
        set_figure_control!(fig, 1, 2)
        @test step.value[] == 2
        set_figure_control!(fig, "Next")
        @test step.value[] == 3
        set_figure_control!(fig, "Rate", 42)
        @test grid.sliders[1].value[] == 40  # the nearest it can hold
        set_figure_control!(fig, "mesh lines", true)
        @test lines.active[]
        set_figure_control!(fig, "Wells", true)
        @test wells.checked[]
        set_figure_control!(fig, "Case", "base")
        @test case.stored_string[] == "base"
    end

    @testset "a shared label goes to the control that takes the value" begin
        set_figure_control!(fig, "Field", "satur")
        @test field.selection[] == "Saturation"
        set_figure_control!(fig, "Field", 3)
        @test field.selection[] == "Temperature"
        set_figure_control!(fig, "Field", (0.2, 0.6))
        @test collect(band.interval[]) ≈ [0.2, 0.6]
    end

    @testset "what cannot be done says why" begin
        @test_throws "no control has \"Colour\" beside it" set_figure_control!(fig, "Colour", 1)
        @test_throws "takes true or false, not 3" set_figure_control!(fig, "Mesh lines", 3)
        @test_throws "give the number" set_figure_control!(fig, "e", true)
        @test_throws "no option matches \"Viscosity\"" set_figure_control!(fig, "Field", "Viscosity")
        @test_throws "there is no number 12" set_figure_control!(fig, 12, 1)
        @test_throws "is not a figure" figure_controls(3)
    end

    @testset "the figure by what carries it, or by the slot it is shown under" begin
        @test occursin("\"Next\"", printed(() -> figure_controls((; fig, extra = 1))))
        Makker.MakkerPlots.FIGURES["in-a-window"] = fig
        set_figure_control!("in-a-window", "Depth", 4)
        @test grid.sliders[2].value[] == 4
        delete!(Makker.MakkerPlots.FIGURES, "in-a-window")
        had = isdefined(Main, :__MAKKER_WEB_FIGS__) ? copy(Main.__MAKKER_WEB_FIGS__) : nothing
        @eval Main __MAKKER_WEB_FIGS__ = Dict{String, Any}("/secret/viz/on-a-page" => $fig)
        try
            set_figure_control!("on-a-page", "Depth", 5)
            @test grid.sliders[2].value[] == 5
            @test_throws "no plot is shown under the slot \"page\"" figure_controls("page")
        finally
            had === nothing ? empty!(Main.__MAKKER_WEB_FIGS__) : (@eval Main __MAKKER_WEB_FIGS__ = $had)
        end
    end
end

@testset "a figure's 3D views" begin
    fig = M.Figure()
    scene = M.LScene(fig[1, 1])
    M.mesh!(scene, M.Rect3f(M.Vec3f(0), M.Vec3f(10, 10, 2)))
    ax = M.Axis3(fig[1, 2])
    cam = M.cameracontrols(scene.scene)
    M.update_cam!(scene.scene, cam, M.Vec3f(20, 0, 1), M.Vec3f(5, 5, 1), M.Vec3f(0, 0, 1))
    far = C.standing(cam).distance

    list = printed(() -> figure_controls(fig))
    @test occursin("3D views:", list) && occursin("1  3D scene  azimuth", list)
    @test occursin("2  3D axis  azimuth", list)

    said = printed(() -> @test set_figure_view!(fig; azimuth = 90, elevation = 30) === fig)
    now = C.standing(cam)
    @test now.azimuth ≈ 90 atol = 1.0e-3
    @test now.elevation ≈ 30 atol = 1.0e-3
    @test now.distance ≈ far rtol = 1.0e-5       # what is left out stays
    @test collect(now.at) ≈ [5, 5, 1]
    @test cam.eyeposition[][2] > 5 && cam.eyeposition[][3] > 1  # on the +y side, above
    @test occursin("azimuth 90.0°, elevation 30.0°", said)

    set_figure_view!(fig; zoom = 2, lookat = (1, 2, 3))
    @test C.standing(cam).distance ≈ far / 2 rtol = 1.0e-5
    @test collect(cam.lookat[]) ≈ [1, 2, 3]

    # Straight down stops just short, and the camera keeps the side it holds up.
    set_figure_view!(fig; elevation = 90)
    @test C.standing(cam).elevation ≈ 89.9 atol = 1.0e-3
    @test collect(cam.upvector[]) ≈ [0, 0, 1]

    # Drawing leaves the camera's own up in `upvector`, which leans with the view.
    # From high above it is nearly level, and the angles are still read about z.
    M.update_cam!(scene.scene, cam, cam.eyeposition[], cam.lookat[], M.Vec3f(0, -1, 0.002))
    @test C.standing(cam).elevation ≈ 89.9 atol = 1.0e-3
    set_figure_view!(fig; elevation = 60)
    @test cam.eyeposition[][3] > cam.lookat[][3]

    # A scene that holds depth downwards: above is towards smaller z.
    M.update_cam!(scene.scene, cam, cam.eyeposition[], cam.lookat[], M.Vec3f(0, 0, -1))
    set_figure_view!(fig; elevation = 45)
    @test cam.eyeposition[][3] < cam.lookat[][3]
    @test collect(cam.upvector[]) ≈ [0, 0, -1]

    set_figure_view!(fig; azimuth = 45, elevation = 20, scene = 2)
    @test ax.azimuth[] ≈ deg2rad(45) && ax.elevation[] ≈ deg2rad(20)
    @test_throws "turned by azimuth and elevation" set_figure_view!(fig; zoom = 2, scene = 2)
    @test_throws "has 2 3D views" set_figure_view!(fig; azimuth = 0, scene = 3)
    @test_throws "has no 3D view" set_figure_view!(M.Figure(); azimuth = 0)
end
