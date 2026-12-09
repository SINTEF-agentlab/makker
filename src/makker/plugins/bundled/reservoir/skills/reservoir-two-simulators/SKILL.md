---
name: reservoir-two-simulators
description: "Run one deck in JutulDarcy and in OPM Flow, compare the results, and find why they differ."
---

# One deck in two simulators

## Run both

- **Flow**: in an output folder of its own, as a job unless the case is small
  (the `opm-flow-running` skill).
- **JutulDarcy**: `case = setup_case_from_data_file(deck)`, then
  `simulate_reservoir(case)` (the `jutuldarcy-overview` skill). Keep what the
  deck reader prints: it names each keyword it does not support.

Flow as a job and JutulDarcy in the REPL can run at the same time.

## Compare

Start with the field: rates, totals and average pressure (`FOPR`, `FWPR`,
`FGPR`, `FOPT`, `FPR`). Then each well's rates and bottom-hole pressure.
JutulDarcy's `plot_summary` takes Flow's summary and JutulDarcy's result in one
call and brings them to one unit system and one time axis (the
`opm-flow-results` skill). By hand, convert first: Flow reports in the deck's
units, JutulDarcy in SI. Give a difference as numbers: the largest relative
difference of each curve and the day it falls on.

## When they differ

Check in this order:

1. **A keyword one of them skipped.** JutulDarcy's deck reader names each
   keyword it ignores, and Flow lists those it does not support in the `.PRT`
   file. Take the keyword out, run again, and see whether the two then agree.
2. **Units or conditions.** A constant factor between two curves is a unit
   left unconverted. A rate at reservoir conditions and one at surface
   conditions differ too.
3. **Time steps.** Curves of one shape that part where things change fast:
   cap the time step in both and see whether the difference shrinks.
4. **The initial state.** Compare pressure and saturations at the first report
   step, before any well has acted.
5. **The wells.** Which control each well is on, step by step.
