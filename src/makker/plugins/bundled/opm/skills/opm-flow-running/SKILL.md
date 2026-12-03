---
name: opm-flow-running
description: Run an Eclipse-format deck in OPM Flow, in serial or with MPI, follow the run and tell whether it finished.
---

# Running OPM Flow

Flow takes one deck and runs it to the end. The prompt's OPM Flow section says
where the `flow` executable is on this machine.

## Start a run

Give every run its own output folder, so two runs of one deck never write over
each other:

```
<flow> CASE.DATA --output-dir=out/case
mpirun -np 4 <flow> CASE.DATA --output-dir=out/case
```

A run takes from seconds to hours. Start it as a job (`start_job`, with `cores`
set to the `-np` value) unless the case is known to be small, and read its log
while it runs. Without job tools, pass the shell tool a `timeout` that fits.

Flow resolves `INCLUDE` paths from the deck's folder, so run a deck where it
lives and do not copy the `.DATA` file alone.

Useful options (`<flow> --help` lists all of them with defaults):

- `--output-dir=DIR`: where the result files go.
- `--enable-dry-run=true`: read and check the deck without simulating. Cheap way
  to find input errors.
- `--parsing-strictness=low`: carry on past keywords Flow does not support.
  Read what it skipped in the `.PRT` file before trusting the result.
- `--solver-max-time-step-in-days=X`: cap the time step.
- `--threads-per-process=N`: threads for each MPI process (2 when not given).
- `--enable-opm-rst-file=true`: write what a later restart from this run needs.


## Several runs

For a sweep or an ensemble, start one job per case, each with its own output
folder and its `cores`. Jobs run together as far as the cores go and the rest
wait, so the whole set can be started at once. To vary a deck, write a copy of
the `.DATA` file next to the original (same folder, so the includes still
resolve) with the changed keyword, or vary a command-line option.

## Did it finish?

- The exit code is 0 and the log ends with `End of simulation` and a timing
  report (`Simulation time:`, `Overall Newton Iterations:`).
- `CASE.PRT` in the output folder is the full report; `CASE.DBG` has more
  detail. Search them for `Error` and `Problem` when a run stops early.
- A deck error stops Flow in the first seconds with the file and line of the
  keyword.
- Time steps that are cut again and again ("Timestep chopped") mean
  convergence trouble: look at the step and the wells named just before.

## What it writes

| File | Holds |
| --- | --- |
| `CASE.SMSPEC`, `CASE.UNSMRY` | summary vectors over time (rates, pressures, totals) |
| `CASE.UNRST` | cell values at each report step (PRESSURE, SWAT, SGAS, RS) |
| `CASE.INIT` | static cell values (PORO, PERMX, PORV, TRANX) |
| `CASE.EGRID` | the grid |
| `CASE.PRT`, `CASE.DBG` | the report and the debug log |

Which summary vectors exist is set by the deck's `SUMMARY` section. A vector
that is missing has to be added there (for example `FOPT`, `WBHP` with a well
list, or `ALL`) and the case run again.
