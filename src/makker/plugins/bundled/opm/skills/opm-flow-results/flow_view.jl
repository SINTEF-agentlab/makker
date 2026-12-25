# OPM Flow's result files as JutulDarcy's viewers take them. The skill
# `opm-flow-results` says how to use this file. It needs GeoEnergyIO, Jutul and
# JutulDarcy, and reads Flow's files alone: no deck, no Python.

using GeoEnergyIO, Jutul, JutulDarcy

"""
    flow_results(case; steps = missing)

Read the grid, the static cell values, the cell values of the report steps and
the wells of a Flow run. `case` is the path of its output files without an
extension (`out/spe1/SPE1CASE1`). Values stay in the deck's units, as Flow
wrote them. `steps` picks report steps by position; all of them without it.

Returns a named tuple: `domain` (the grid with the INIT file's cell values),
`states` (one `Dict` of cell vectors per report step), `wells` (by name, on the
cells they are connected to at the last step read), `days` and `dates` of the
steps, and `skipped`, which says what the files hold that was not read.
"""
function flow_results(case::AbstractString; steps = missing)
    # A file of the run names it too, but `CASE_PERM0.5` has no extension to cut.
    isfile(case * ".EGRID") || (case = first(splitext(case)))
    skipped = String[]
    egrid = read_egrid(case * ".EGRID")
    mesh = mesh_from_grid_section(egrid)
    n = number_of_cells(mesh)
    cellwise(d) = Dict{Symbol, Any}(
        Symbol(k) => vec(v) for (k, v) in pairs(d)
        if v isa AbstractArray{<:Real} && length(v) == n
    )
    domain = reservoir_domain(mesh)
    for k in (:porosity, :permeability, :net_to_gross)
        haskey(domain, k) && delete!(domain.data, k)  # defaults, not this run's values
    end
    if isfile(case * ".INIT")
        for (k, v) in cellwise(read_init(case * ".INIT"))
            domain[k] = v
        end
    else
        push!(skipped, "static cell values: there is no INIT file")
    end
    read, blocks = read_restart(case; steps, extra_out = true)
    if haskey(blocks[end], "LGR")
        push!(skipped, "local grid refinements: only the global grid is read")
    end
    wells = try
        # On a domain of its own: placing a well reads a permeability, any will do.
        flow_wells(blocks[end], reservoir_domain(mesh), egrid)
    catch err
        push!(skipped, "wells: " * sprint(showerror, err))
        Dict{Symbol, Any}()
    end
    days = [get(s, "days", NaN) for s in read]
    dates = [get(s, "date", missing) for s in read]
    return (; domain, states = cellwise.(read), wells, days, dates, skipped)
end

"The wells one report step of a restart file lists, on the cells they are connected to."
function flow_wells(block, domain, egrid)
    wells = Dict{Symbol, Any}()
    haskey(block, "IWEL") || return wells
    head = block["INTEHEAD"]
    nwells, ncwmax, niwelz, nzwelz, niconz = head[17], head[18], head[25], head[28], head[33]
    iwel = reshape(block["IWEL"], niwelz, nwells)
    zwel = reshape(block["ZWEL"], nzwelz, nwells)
    icon = reshape(block["ICON"], niconz, ncwmax, nwells)
    mesh = physical_representation(domain)
    nx, ny, nz = egrid["cartDims"]
    active = zeros(Int, nx * ny * nz)  # the cell of each place in the box, 0 where there is none
    active[mesh.cell_map] = 1:number_of_cells(mesh)
    for w in 1:nwells
        cells = Int[]
        for c in 1:iwel[5, w]
            i, j, k = icon[2, c, w], icon[3, c, w], icon[4, c, w]
            (1 <= i <= nx && 1 <= j <= ny && 1 <= k <= nz) || continue
            cell = active[i + nx * (j - 1) + nx * ny * (k - 1)]
            cell > 0 && !(cell in cells) && push!(cells, cell)
        end
        isempty(cells) && continue
        name = Symbol(strip(zwel[1, w]))
        wells[name] = setup_well(domain, cells; name = name, simple_well = true)
    end
    return wells
end

"""
    flow_view(case; key = missing, step = :last, kwarg...)

JutulDarcy's reservoir viewer on a Flow run: the cell values of every report
step, the static ones, and the wells. `key` is the field it opens on
(`:PRESSURE`, `:SWAT`, `:PORO`) and `step` the report step. `gui = false` gives
a still picture instead of the viewer. Other keywords go to `plot_reservoir`.
"""
function flow_view(case::AbstractString; key = missing, step = :last, kwarg...)
    r = flow_results(case)
    for line in r.skipped
        println("Not shown: ", line)
    end
    return plot_reservoir(r.domain, r.states;
        wells = r.wells,
        key = key,
        step = step == :last ? length(r.states) : step,
        convert_units = false,
        kwarg...
    )
end
