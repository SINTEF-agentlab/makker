---
name: opm-flow-results
description: Read OPM Flow output (summary vectors, restart and init arrays, the grid) in Python with resdata, and plot it.
---

# Reading OPM Flow results

Read results in the Python REPL with `resdata`. `case` below is the path of the
output files without an extension, for example `out/spe1/SPE1CASE1`.

## Summary vectors

```python
from resdata.summary import Summary

s = Summary(case)  # reads CASE.SMSPEC and CASE.UNSMRY
list(s.keys("W*:PROD"))  # which vectors there are, by pattern
s.unit("FOPR")  # 'STB/DAY' or 'SM3/DAY': the deck's units
days = s.days  # time of each value, in days from the start
fopr = s.numpy_vector("FOPR")
df = s.pandas_frame(column_keys=["FOPR", "WBHP:PROD"])  # indexed by date
```

Well and group vectors are named `VECTOR:NAME` (`WBHP:PROD`, `GOPR:FIELD`).
Rates are positive for both production and injection. A key the deck did not
ask for raises `KeyError`.

## Cell values

```python
from resdata.grid import Grid
from resdata.resfile import ResdataFile

grid = Grid(case + ".EGRID")
rst = ResdataFile(case + ".UNRST")
init = ResdataFile(case + ".INIT")

rst.report_steps, rst.dates  # which steps were written
sgas = rst["SGAS"][-1].numpy_copy()  # last step, one value per active cell
poro = init["PORO"][0].numpy_copy()
```

Arrays hold the active cells only, in the grid's active order. To place them in
the `(nx, ny, nz)` box, with `nan` where a cell is inactive:

```python
import numpy as np

nx, ny, nz, _ = grid.get_dims()
index = grid.export_index(active_only=True)  # columns i, j, k, active
cube = np.full((nx, ny, nz), np.nan)
cube[index.i, index.j, index.k] = sgas
```

`k = 0` is the top layer. `grid.get_xyz(active_index=a)` is a cell's centre and
`grid.cell_volume(active_index=a)` its volume, in the deck's length unit.

## Plots

Curves and layer maps with matplotlib:

```python
import matplotlib.pyplot as plt

fig, ax = plt.subplots()
ax.plot(s.days, s.numpy_vector("FOPR"))
ax.set_xlabel("days")
ax.set_ylabel(f"FOPR [{s.unit('FOPR')}]")
fig.savefig("fopr.png", dpi=150)

fig, ax = plt.subplots()
mesh = ax.pcolormesh(cube[:, :, 0].T)  # top layer, i along x
fig.colorbar(mesh, label="SGAS")
ax.set_aspect("equal")
fig.savefig("sgas_top.png", dpi=150)
```

For a picture of the 3D grid, use a 3D viewer's tool when the session has one.
When the same deck has been set up in a simulator with a 3D viewer of its own,
the Flow arrays can be shown on that grid as long as the cell order is checked
first (compare a static array such as porosity from both).

## Comparing with another simulator

Before putting two simulators' curves in one figure:

- Convert to one unit system. Flow reports in the deck's units; read them with
  `s.unit(key)`. 1 STB = 0.158987 m³, 1 Mscf = 28.3168 m³, 1 psi = 6894.76 Pa.
- Match the sign convention (Flow: rates positive) and whether a rate is at
  surface or reservoir conditions.
- Compare at the same times: interpolate one curve onto the other's time axis
  before taking a difference.
