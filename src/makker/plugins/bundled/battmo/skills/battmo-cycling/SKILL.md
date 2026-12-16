---
name: battmo-cycling
description: Choose and customize BattMo cell parameters and cycling protocols.
---

# Cell parameters and cycling

Cell parameters describe the physical cell; the cycling protocol describes
how it is driven. Load a reference set before customizing it:

```julia
cell_parameters = load_cell_parameters(; from_default_set="chen_2020")
cycling_protocol = load_cycling_protocol(; from_default_set="cc_discharge")
```

Inspect the installed loaders and `examples/beginner_tutorials/` for available
sets, parameter names, and protocol options. Modify the inputs before building
`Simulation(model, cell_parameters, cycling_protocol)`.

Both loaders also accept `from_file_path` for a JSON file and
`from_bpx_file_path` for a BPX parameter set (see `examples/example_bpx.jl`;
`write_bpx` exports one). Loaded inputs are dictionary-like: inspect
`keys(input)`, `input.all`, or `search_parameter(input, "rate")` before
editing an unfamiliar parameter. For example, the CC-discharge protocol uses
`cycling_protocol["DRate"]`. C-rates are relative to the capacity BattMo
computes (`compute_cell_theoretical_capacity`), not the cell's
`NominalCapacity`. Use `deepcopy` for independent variants so nested edits do
not mutate another case.

The cell-parameter and cycling tutorials explain nested parameters and CC/CV
protocols. Use the model-selection tutorial when changing physics, and the
grid/time-resolution and solver-settings tutorials for numerical controls.
These settings have their own loaders; do not put all options in the protocol.

## Protocols and step sequences

`"Protocol"` is one of `"CC"`, `"CCCV"`, `"Function"`,
`"InputCurrentSeries"`, `"Rest"` or `"Sequence"`. A sequence runs its steps in
order, each a dictionary with its own protocol's keys:

```julia
cc = Dict("Protocol" => "CC", "InitialControl" => "discharging", "DRate" => 1.0,
    "TotalNumberOfCycles" => 0, "LowerVoltageLimit" => 3.0, "UpperVoltageLimit" => 4.2)
rest = Dict("Protocol" => "Rest", "Duration" => 3600.0)  # seconds
cycling_protocol = CyclingProtocol(Dict("Protocol" => "Sequence",
    "InitialStateOfCharge" => 1.0, "Steps" => [cc, rest]))
```

The step of each output point, aligned with `sol.time_series`, is
`[s[:Control][:Controller].step_index for s in sol.jutul_output.states]`.
A step usually ends inside a report step; `expand_substates=true` keeps the
point where it ends, which already carries the next step's index.
`examples/example_sequence_control.jl` adds a CCCV step. The schema in
`src/input/schemas/lithium_ion/CyclingProtocol.json` lists the protocol keys,
such as a step's optional `Duration` limit, a CV phase's `CVCurrentCutoff`, or
`EndAfterConstantVoltage` for a CCCV step that only charges.

For a short 3D check, keep the example geometry and shorten
`Simulation(...; time_steps=...)`. Coarsening a pouch grid below its tab
dimensions can make the geometry invalid.

## OCP hysteresis

From BattMo 0.3, `model_settings["OCPHysteresis"] = "OneState"` gives
hysteresis to an electrode whose `ActiveMaterial` has
`OpenCircuitPotentialLithiation`, `OpenCircuitPotentialDelithiation`,
`HysteresisDecayRateLithiation` and `HysteresisDecayRateDelithiation` (in the
forms of `OpenCircuitPotential`, which stays required). The protocol's
`InitialHysteresisStateNegativeElectrode` and
`InitialHysteresisStatePositiveElectrode` set where it starts (-1 lithiation
branch, 1 delithiation branch, 0 by default), and
`sol.states["NegativeElectrode"]["ActiveMaterial"]["HysteresisState"]`
(time by position, `NaN` outside the electrode) follows it. It needs full
solid diffusion. BPX files with hysteresis convert to it; see
`docs/src/manuals/user_guide/ocp_hysteresis.md`.
