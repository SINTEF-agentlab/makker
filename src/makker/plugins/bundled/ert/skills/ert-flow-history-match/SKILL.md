---
name: ert-flow-history-match
description: Set up and run an ERT history match of an Eclipse-format deck with OPM Flow, step by step, and what to check at each step.
---

# History matching a deck with ERT and OPM Flow

Do the steps in order and stop to tell the user when a choice is theirs: the
parameters to update, their priors, the observations and their errors, and the
ensemble size.

## 1. Before ERT: does one run work?

Run the deck once in OPM Flow (the `opm-flow-running` skill) and time it. The
ensemble size and the number of iterations are bounded by that time and the
cores. Note the units in the deck and the report steps.

## 2. Make a study folder

Put the study on the scratch volume the user named, not in the home folder or
/tmp. Keep the deck and its `INCLUDE` files in one folder, and run ERT from the
study folder:

```
study/
  CASE.ert
  model/CASE.DATA   (+ the INCLUDE files, copied or symlinked)
  parameters/priors.txt
  parameters/multipliers.tmpl   -> produces multipliers.inc
  observations/observations.txt
```

## 2b. Make a field deck work under ERT and Flow

A deck written for Eclipse and run in a project folder needs changes before ERT
can run it in Flow. Found on a 13-well field deck; each of these stopped a run:

- **Flow rejects what Eclipse tolerates.** A table with one record more than the
  region count (`ROCK` with 13 records for 12 PVT regions, an unused 13th `RSVD`
  table) and stray records with no keyword above them are read by Eclipse and
  refused by Flow, as are options it does not implement (`EQLOPTS` `MOBILE` and
  `QUIESC`, `PRIORITY`). Run Flow alone on the deck first and read `flow.log`.
  Remove the surplus only where the region arrays prove it unused, comment
  out stray records, and keep the originals. `--parsing-strictness=low` turns the
  unsupported keywords into warnings, but a changed result is then possible:
  say so.
- **ERT copies only the `.DATA` file into each runpath**, so relative `INCLUDE`
  paths do not resolve there. Rewrite them as absolute paths (or link the
  files in a forward model step).
- **The deck must be UTF-8.** ERT refuses a Latin-1 file (Norwegian comments
  with "Ø" are common): `iconv -f latin1 -t utf-8`.
- **Parameters go in the `GRID` section**, after the property arrays and before
  `EDIT` if there is one: `MULTIPLY` of `PERMX` or `PORO` is invalid in `EDIT`.
- **Look at the control mode of the producers.** `WHISTCTL` overrides the
  mode in `WCONHIST`: with `RESV` the reservoir-volume rate is imposed and the
  oil, water and gas rates are all results to match; with `ORAT` only the oil rate
  is imposed, and the match uses water, gas and pressure.
- **Check the history before choosing observations.** A flat stretch of
  history (for example a bottom-hole pressure of exactly the same value for
  years) is a placeholder, not a measurement: leave that quantity out.

## 3. Parameters

Make each parameter something the deck reads from an include file. For a few
scalars (multipliers of permeability, porosity or transmissibility, relative
permeability endpoints, fault multipliers), use `GEN_KW`:

```
GEN_KW MULTS parameters/multipliers.tmpl multipliers.inc parameters/priors.txt
```

with `<MULTX_SAND>` and so on in the template, one `NAME DIST ...` line each in
`priors.txt`, and `INCLUDE 'multipliers.inc' /` in the `.DATA` file (ERT copies
the produced file into each runpath). For a grid property use `FIELD` with
`GRID`. Check one rendered realization to see that the numbers reached the
deck.

## 4. Observations

One `SUMMARY_OBSERVATION` block per vector and date (see `ert-overview`), with
the user's value and error. Every observed vector goes in `SUMMARY`. Ask where
the observed data is and what error to use; do not invent either.

When the history is in the deck (`WCONHIST`), a run of the deck writes it to
the summary beside the simulated vectors, in the same units: `WOPRH:<well>`,
`WWPRH`, `WGPRH`, `WBHPH`. Build the observation blocks from those: the date
from `Summary(case).dates` (ERT needs a date the run reports on, so take them
from the run), `VALUE` from the vector, `ERROR` as a fraction of it with an
absolute floor so that zero values are not given a zero error. Thin the dates
(every 10th report step was plenty): a hundred or so observations are enough to
start, and each adds to the work of the update. Leave out wells and times where
the history is not producing, and the constant stretches mentioned above.

## 5. The config

```
NUM_REALIZATIONS 50
RUNPATH  simulations/realization-<IENS>/iter-<ITER>
ENSPATH  storage
DATA_FILE model/CASE.DATA
ECLBASE   CASE-<IENS>
QUEUE_SYSTEM LOCAL
QUEUE_OPTION LOCAL MAX_RUNNING 10
NUM_CPU 1
MIN_REALIZATIONS 80%
GEN_KW MULTS parameters/multipliers.tmpl multipliers.inc parameters/priors.txt
SUMMARY FOPR FWPR WBHP:*
OBS_CONFIG observations/observations.txt
FORWARD_MODEL FLOW
```

Values are placeholders. This shape was run on SPE1 with ERT 28.0.4 and
OPM Flow (10 realizations, two `GEN_KW` multipliers, 16 `SUMMARY_OBSERVATION`
blocks): `test_run` and `es_mda --weights 4,2,1` both finished and the
misfit fell from about 3600 to 7. Write the step as plain `FORWARD_MODEL FLOW`:
ERT 28 rejects the positional form `FLOW(<ECLBASE>)` that its docs show, with
"Did not expect token: )". `ert lint` also says `FLOW` is not an installed
step, while the real run finds it, so trust `test_run`, not `lint`, on that.

### Flow options and several cores

Pass Flow's own options through `<OPTS>`, in the keyword form (this ran):

```
FORWARD_MODEL FLOW(<OPTS>="--parsing-strictness=low --threads-per-process=1")
```

With a plain `flow` on `$PATH`, ERT can only run one process: `NUM_CPU` above 1
stops with "MPI runs not supported without a flowrun wrapper", and giving Flow
OpenMP threads instead was about 5 times slower than MPI on the same cores
(a 13-well field deck, 16 cores). For MPI put a small `flowrun` script first on
`$PATH`. ERT calls it as `flowrun --version V DECK --np N <options>` and once as
`flowrun --report-versions`:

```bash
#!/usr/bin/env bash
set -euo pipefail
FLOW="${FLOW_EXE:-/path/to/flow}"
if [ "${1:-}" = "--report-versions" ]; then echo "default: $FLOW"; exit 0; fi
shift 2; data="$1"; shift
np=1; if [ "${1:-}" = "--np" ]; then np="$2"; shift 2; fi
cd "$(dirname "$data")"
exec mpirun -np "$np" "$FLOW" "$data" "$@"
```

and `NUM_CPU 16` (cores per realization) with `MAX_RUNNING` realizations at once,
so the machine sees `NUM_CPU * MAX_RUNNING` cores. Check the shared machine
first and say what it will use. A parallel run is not bit-identical to a serial
one (a few percent per well on the case above, under 0.5% for the field).

### Which `flow` runs

The `FLOW` forward model uses an executable named `flowrun` or `flow` found on
`$PATH` (`flowrun` first). It cannot be pointed at a path. On this machine the
`flow` the `opm` plugin reports may not be the first one on `$PATH`. Check
`command -v flow` inside the job's environment. If they differ, put the right
folder first on `PATH` in the job (or `SETENV PATH ...` in the config), or
write a step of your own (`INSTALL_JOB` + `EXECUTABLE`) that calls the full
path. Say which one a run used.

## 6. Test, then run

```
ert test_run CASE.ert --disable-monitoring
```

Look at the realization's `RUNPATH` folder: the rendered deck, `CASE-0.PRT`,
the ERT logs (stdout/stderr of each step). Fix the setup until it finishes and
the summary vectors load. Then the ensemble, as a job with a name and
`cores` equal to `MAX_RUNNING` times `NUM_CPU`:

```
ert es_mda CASE.ert --weights 8,4,2,1 --disable-monitoring
```

A run is many simulator runs and can take hours: start it as a job with
`keep` if the user wants it to continue after the session, and tell them how to
look at it (`makker jobs`, `makker jobs log <job>`).

With `--disable-monitoring` ERT prints almost nothing, even when it works.
Judge a run by its exit code and by the runpaths: a finished realization has
an `OK` file, `<ECLBASE>.PRT` and `FLOW.stdout.0`; a failed one lacks `OK` and
has an error in those. `es_mda --weights 4,2,1` makes four ensembles
(`iter-0` the prior, then one per weight). Running again over an existing
`simulations/` or `storage/` warns and reuses them: delete your own study's
two folders between experiments, after looking at what is in them.

## 7. Judge the result

Do not stop at "it ran". For each iteration compare the simulated summary
vectors of the ensemble with the observations (a spread of curves and the
observed points), and look at how the parameters moved from the prior. A
history match that fits by pushing parameters against their bounds, or whose
ensemble collapses to almost no spread after the first iteration, needs more
realizations, wider priors, larger errors or different weights. Say so. On the
SPE1 test, 10 realizations took the parameter spread from 0.97 to 0.014 in
three updates: a match that tight on so few members is overconfident.

Read the results back with ERT's storage, in the Python REPL (ERT 28.0.4; this
is not a documented interface, so check `dir(ensemble)` if a call fails after an
upgrade). Run it from the study folder:

```python
from ert.storage import open_storage
import polars as pl

storage = open_storage("storage")
experiment = next(iter(storage.experiments))
for e in sorted(experiment.ensembles, key=lambda e: e.iteration):
    params = e.load_scalars()         # polars: realization, 'GROUP:NAME', ...
    misfit = e.load_all_misfit_data() # polars: 'MISFIT:<obs>' columns and 'MISFIT:TOTAL'
    print(e.name, params["MULTS:MULT_PERM"].mean(), misfit["MISFIT:TOTAL"].mean())
```

`e.get_observations_and_responses` gives the observations beside each
realization's simulated values, for the plots of the ensemble against the data.
Do not read ERT's `storage/` folder by hand.
