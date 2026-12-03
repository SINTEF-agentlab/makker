---
name: judi-basics
description: Build a velocity model, place sources and receivers, and simulate seismic shots with JUDI in the Julia REPL.
---

# JUDI basics

```julia
using JUDI

n = (101, 101); d = (10f0, 10f0); o = (0f0, 0f0)   # cells, cell size [m], origin [m]
v = fill(1.5f0, n); v[:, 51:end] .= 2.5f0           # velocity [km/s]; second index is depth
m = (1f0 ./ v) .^ 2                                 # squared slowness [s^2/km^2]
model = Model(n, d, o, m)

timeD = 800f0; dtD = 2f0                            # record length and sampling [ms]
xrec = range(0f0, 1000f0; length = 101)
recGeometry = Geometry(xrec, 0f0, fill(20f0, 101); dt = dtD, t = timeD, nsrc = 1)
srcGeometry = Geometry(500f0, 0f0, 20f0; dt = dtD, t = timeD)

wavelet = ricker_wavelet(timeD, dtD, 0.015f0)       # peak frequency in kHz: 15 Hz
q = judiVector(srcGeometry, wavelet)
F = judiModeling(model, srcGeometry, recGeometry)
d_obs = F * q                                       # simulate
rec = d_obs.data[1]                                 # time samples x receivers, Float32
```

- Everything is `Float32`. Lengths are in metres, times in milliseconds,
  velocities in km/s (1.5, not 1500) and frequencies in kHz.
- `Geometry(x, y, z; ...)` takes the y coordinate even in 2D; give `0f0`.
- A shot record is `d_obs.data[i]` for source `i`, a matrix of time samples by
  receivers. Plot it with time downwards and a symmetric colour range.
- The first shot compiles its solver and takes several seconds; the next ones
  on the same model take a fraction of that.
- On a machine without OpenMP, JUDI warns that it falls back to C without
  OpenMP. It still runs.
- To use a field from a reservoir simulation, map it to velocity on a regular
  grid of the same `n` and `d`, then build the `Model` from that.
