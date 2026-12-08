---
name: opm-flow-results
description: Read OPM Flow output (summary vectors, restart and init arrays), plot its curves, and show the reservoir in 3D with its wells.
---

# Reading OPM Flow results

`case` below is the path of the output files without an extension, for example
`out/spe1/SPE1CASE1`. Read numbers in the Python REPL with `resdata`, and draw
the reservoir in 3D in the Julia REPL, from the same files.

## Summary vectors

```python
from resdata.summary import Summary

s = Summary(case)  # reads CASE.SMSPEC and CASE.UNSMRY
list(s.keys("W*:PROD"))  # which vectors there are, by pattern
s.unit("FOPR")  # the deck's units: 'STB/DAY' or 'SM3/DAY'
days = s.days  # days from the start
fopr = s.numpy_vector("FOPR")
```

Well and group vectors are named `VECTOR:NAME` (`WBHP:PROD`). Rates are
positive for both production and injection.

## Cell values

```python
from resdata.resfile import ResdataFile

rst = ResdataFile(case + ".UNRST")
sgas = rst["SGAS"][-1].numpy_copy()  # last report step, one value per active cell
poro = ResdataFile(case + ".INIT")["PORO"][0].numpy_copy()
```

The arrays hold the active cells only. `resdata.grid.Grid(case + ".EGRID")`
places them: its `export_index(active_only=True)` gives each one's `i`, `j`
and `k`, with `k = 0` the top layer.

## The reservoir in 3D

`flow_view.jl`, in this skill's folder, opens JutulDarcy's reservoir viewer on
Flow's files: every report step, the static values of the INIT file, and the
wells. Include it once by its full path, then call it through `plot_julia`:

```julia
include("<this skill's folder>/flow_view.jl")
flow_view(case; key = :SWAT)  # the last report step; `step = n` for another
```

`gui = false` gives a still picture instead. `flow_results(case)` returns the
parts (`domain`, `states`, `wells`, `days`) for a view of your own with
`plot_reservoir`. Local grid refinements are not drawn.

## Summary curves, interactive

JutulDarcy's summary view reads Flow's summary, converts its units, and puts
several runs in one figure:

```julia
using GeoEnergyIO, JutulDarcy
s = read_summary(case; format = :structured)
plot_summary(s; plots = ["FOPR", "PROD:WBHP"])
plot_summary([s, other]; names = ["Flow", "Other"], plots = ["FOPR"])
```

`other` is a second Flow summary read the same way, or a JutulDarcy result of
the same deck. Well vectors are named `WELL:VECTOR` here.
