---
name: opm-flow-running
description: Run an Eclipse-format deck in OPM Flow, in serial or with MPI, and tell whether the run finished.
---

# Running OPM Flow

Flow takes one deck and runs it to the end. The prompt's OPM Flow section says
where the `flow` executable is on this machine.

```
<flow> CASE.DATA --output-dir=out/case
mpirun -np 4 <flow> CASE.DATA --output-dir=out/case
```

- Give every run its own output folder, so two runs never write over each
  other.
- Run a deck where it lives: Flow reads `INCLUDE` files from the deck's folder,
  so a `.DATA` file copied alone does not run.
- A run takes from seconds to hours. Start it as a job (`start_job`, with
  `cores` set to the `-np` value) unless the case is known to be small. Without
  job tools, give the shell call a `timeout` that fits.
- `<flow> --help` lists every option with its default.

## Did it finish?

The exit code is 0, and `CASE.PRT` in the output folder, the full report,
ends without an error. When a run stops early, search `CASE.PRT` for `Error`.
A deck error stops Flow in the first seconds and names the file and line of
the keyword.

## What it writes

`CASE.SMSPEC` and `CASE.UNSMRY` hold the summary vectors over time (rates,
pressures, totals), `CASE.UNRST` the cell values at each report step,
`CASE.INIT` the static cell values and `CASE.EGRID` the grid. The deck's
`SUMMARY` section decides which vectors exist: one that is missing has to be
added there and the case run again.
