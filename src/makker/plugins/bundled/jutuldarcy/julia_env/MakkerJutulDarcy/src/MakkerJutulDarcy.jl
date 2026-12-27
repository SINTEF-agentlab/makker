module MakkerJutulDarcy

# Per-simulator warm-up package for JutulDarcy. Loads the solver, then the Makie
# backends under @recompile_invalidations (which caches the solver code they would
# otherwise invalidate), and bakes the simulate_reservoir + plot_reservoir paths.
# This makes the first solve and the first plot take seconds instead of ~30s. See
# docs/adding-a-simulator.md (the warm package bakes a backend-aware solve).

using JutulDarcy, Jutul
using PrecompileTools: @recompile_invalidations, @setup_workload, @compile_workload

# Every Makie backend a session holds at once, loaded before the workload so that it
# bakes in the world a session actually runs in. Loading a backend invalidates code
# specialised against the ones already there, and that reaches past plotting into the
# solver, so a backend arriving after the bake throws away part of the solve as well
# as the plots. GLMakie builds native figures and writes the terminal's PNG
# captures and the poster of a 3D web figure. WGLMakie builds and serves web figures;
# CairoMakie writes the other posters.
#
# GLMakie last, and it alone with `using`: a backend activates itself on load, so the
# last one loaded is current, and the interactive plotters refuse to build under a
# non-interactive backend.
#
# The shared package is loaded here too, and this is the only place it is loaded from,
# because a pkgimage is only valid for the world it was baked in: whichever package a
# session loads first fixes the order, and an order that differs from this one drops
# the parts of the bake that were inferred through a method the other package brings.
# Depending on it here makes the session's order the baked order by construction.
@recompile_invalidations begin
    import Makker
    import CairoMakie
    import WGLMakie
    using GLMakie
end

# A tiny two-well waterflood run through `simulate_reservoir`, the high-level path
# the agent uses. The solver is compiled for the phases and the mesh type of a model,
# so the workload runs the ones sessions use most: water and oil, on both meshes a
# script makes, `reservoir_mesh` and `CartesianMesh`. JutulDarcy itself bakes a
# liquid and vapour pair, a black-oil deck (SPE1) and a compositional model. A
# thermal model is left out: it is rarer, and adds a third to the time this takes.
# Returns the model and the result so the plot warm-up below can bake the plotters
# on the types a real session hands them.
function _warm_solve(mesh = reservoir_mesh)
    Darcy, bar, kg, meter, day = si_units(:darcy, :bar, :kilogram, :meter, :day)
    g = mesh((3, 3, 2), (300.0, 300.0, 20.0))
    domain = reservoir_domain(g, permeability = 0.3 * Darcy, porosity = 0.2)
    Prod = setup_vertical_well(domain, 1, 1, name = :Producer)
    Inj = setup_well(domain, [(3, 3, 1)], name = :Injector)
    sys = ImmiscibleSystem((AqueousPhase(), LiquidPhase()),
        reference_densities = [1000.0, 800.0] .* kg / meter^3)
    model, parameters = setup_reservoir_model(domain, sys, wells = [Inj, Prod], extra_out = true)
    state0 = setup_reservoir_state(model, Pressure = 150 * bar, Saturations = [0.0, 1.0])
    dt = repeat([30.0] * day, 3)
    inj_rate = 0.2 * sum(pore_volume(model, parameters)) / sum(dt)
    controls = Dict(
        :Injector => InjectorControl(TotalRateTarget(inj_rate), [1.0, 0.0], density = 1000.0),
        :Producer => ProducerControl(BottomHolePressureTarget(50 * bar)),
    )
    forces = setup_reservoir_forces(model, control = controls)
    result = simulate_reservoir(state0, model, dt,
        parameters = parameters, forces = forces, info_level = -1)
    return model, result
end

# A water and oil deck. Its fluid tables and its mesh, which has an inactive cell as
# a field's has, give the solver other types than a model made in code.
const _WARM_DECK = """
RUNSPEC
DIMENS
3 3 2 /
OIL
WATER
METRIC
WELLDIMS
2 2 1 2 /
START
1 'JAN' 2020 /
GRID
DX
18*100 /
DY
18*100 /
DZ
18*10 /
TOPS
9*2000 /
PERMX
18*300 /
PERMY
18*300 /
PERMZ
18*30 /
PORO
18*0.2 /
ACTNUM
4*1 0 13*1 /
PROPS
DENSITY
850 1000 1 /
PVTW
200 1.0 4E-5 0.5 0 /
PVCDO
200 1.0 1E-4 2.0 0 /
ROCK
200 0 /
SWOF
0.2 0 0.8 0
0.5 0.1 0.2 0
0.8 0.5 0 0 /
SOLUTION
EQUIL
2000 200 2500 0 /
SCHEDULE
WELSPECS
'INJ' 'G' 1 1 2000 'WATER' /
'PROD' 'G' 3 3 2000 'OIL' /
/
COMPDAT
'INJ' 1 1 1 2 'OPEN' 1* 1* 0.2 /
'PROD' 3 3 1 2 'OPEN' 1* 1* 0.2 /
/
WCONINJE
'INJ' 'WATER' 'OPEN' 'RATE' 20 1* 400 /
/
WCONPROD
'PROD' 'OPEN' 'BHP' 5* 150 /
/
TSTEP
2*30 /
END
"""

function _warm_deck()
    mktempdir() do dir
        path = joinpath(dir, "WARM.DATA")
        write(path, _WARM_DECK)
        simulate_reservoir(setup_case_from_data_file(path), info_level = -1)
    end
    return nothing
end

# CO2 injected into brine.
function _warm_co2()
    Darcy, bar, day = si_units(:darcy, :bar, :day)
    domain = reservoir_domain(reservoir_mesh((3, 3, 2), (300.0, 300.0, 20.0)),
        permeability = 0.3 * Darcy, porosity = 0.2, temperature = 330.0)
    Inj = setup_well(domain, [(1, 1, 2)], name = :Injector)
    model = setup_reservoir_model(domain, :co2brine, wells = [Inj], extra_out = false)
    state0 = setup_reservoir_state(model,
        Pressure = 150 * bar, OverallMoleFractions = [1.0, 0.0])
    controls = Dict(
        :Injector => InjectorControl(TotalRateTarget(10.0 / day), [0.0, 1.0], density = 1.98))
    simulate_reservoir(state0, model, [30.0, 30.0] * day,
        forces = setup_reservoir_forces(model, control = controls), info_level = -1)
    return nothing
end

# Jutul compiles its ILU preconditioner again for each number of blocks: one for every
# 1,000 cells, up to the session's threads. That takes 5 s of a first solve with 7
# blocks, and 11 s with 17. So bake it for as many blocks as there are threads, which
# all larger models have, with two and with three equations in a cell. This can go once
# Jutul's `ParallelILUFactorCSR` no longer has the number in its type.
function _warm_ilu(blocks = parse(Int, get(ENV, "MAKKER_COMPUTE_THREADS", "1")))
    1 < blocks <= 32 || return nothing
    n = 2 * blocks
    for equations in (2, 3)
        cell = one(Jutul.SMatrix{equations, equations, Float64})
        matrix = Jutul.StaticCSR.static_sparsity_sparse(
            1:n, 1:n, fill(cell, n), nthreads = blocks, minbatch = 1)
        factor = Jutul.ilu0_csr(matrix, mod1.(1:n, blocks))
        Jutul.ilu0_csr!(factor, matrix)
        x = ones(n * equations)
        Jutul.ilu_apply!(similar(x), factor, x)
    end
    return nothing
end

# The plotters behind plot_julia, on the types `_warm_solve` produces. They need a
# GL context, so they are baked separately from the solve; a context-less precompile
# (headless, no xvfb) skips them but still bakes _warm_solve.
#
# Bake the plotters the skills teach, since those are the calls whose first-call
# compilation the user waits through. For JutulDarcy that is `plot_reservoir` in both
# the mesh-only and the coloured-state form, and `plot_cell_data` for the
# chrome-free static figure.
function _warm_plot(model, result)
    # Warm web construction before GL rendering so headless precompilation can
    # still cache it when there is no OpenGL context.
    Makker.warm_web_figure(() -> plot_reservoir(model))
    Makker.warm_web_figure(() -> plot_reservoir(model, result.states[end]))
    Makker.warm_web_figure(() -> plot_reservoir(model, result.states[end]; gui = false))
    Makker.warm_figure(() -> plot_reservoir(model))
    Makker.warm_figure(() -> plot_reservoir(model, result.states[end]))
    Makker.warm_figure() do
        dom = reservoir_domain(CartesianMesh((2, 2, 1), (1.0, 1.0, 1.0)),
            permeability = 1e-13, porosity = 0.2)
        fig, ax, plt = plot_cell_data(physical_representation(dom), dom[:porosity])
        return fig
    end
    return nothing
end

# The whole warm-up, strictly. Every warm package defines this; the simulator smoke
# test calls it directly so a workload that has quietly stopped baking anything
# fails a test instead of just being slow.
function _warm()
    _warm_solve(CartesianMesh)
    _warm_deck()
    _warm_co2()
    model, result = _warm_solve()
    _warm_plot(model, result)
    _warm_ilu()
    return nothing
end

@setup_workload begin
    @compile_workload begin
        # A context-less precompile (headless, no xvfb) throws in the plot half.
        # Whatever ran before the throw is still baked, so the solve survives.
        try
            _warm()
        catch
        end
    end
end

end # module
