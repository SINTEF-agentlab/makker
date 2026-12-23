---
name: ert-flow-history-match
description: Set up and run an ERT history match of an Eclipse-format deck with OPM Flow, step by step, and judge the result.
---

# History matching a deck with ERT and OPM Flow

The parameters, their priors, the observations with their errors and the
ensemble size decide the result. Take them from the user; where one is not
given, choose it and say what you chose and why. Never make up observed data.

## 1. One run first

Run the deck once in OPM Flow (the `opm-flow-running` skill) and time it: a
match takes about that time × realizations × (updates + 1), divided by how
many run at once. Every realization of every iteration also keeps its full
output, so check that the disk has room.

Flow can refuse a deck that Eclipse runs: a table with more records than there
are regions, a stray record, an option Flow does not have. Fix it in a copy of
the deck. `--parsing-strictness=low` turns unsupported keywords into warnings,
which can change the result, so say when you use it.

## 2. The study folder

```
study/
  CASE.ert
  bin/flowrun
  model/CASE.DATA                  and its include files
  parameters/priors.txt
  parameters/multipliers.tmpl
  observations/observations.txt
```

ERT copies only the `.DATA` file to where a realization runs, and fills in the
`<KEY>`s in it:

- An `INCLUDE` with a relative path is not found there. Write it as
  `'<CONFIG_PATH>/model/props.inc'`, or as an absolute path if Flow also has to
  run the deck without ERT.
- The deck has to be UTF-8; an older one is often Latin-1
  (`iconv -f latin1 -t utf-8`).

`bin/flowrun` is the script through which ERT starts Flow. Without it ERT takes
the first `flow` on the path, on one process only. Fill in the `flow` that the
prompt's OPM Flow section names, and make the script executable:

```bash
#!/usr/bin/env bash
# ERT calls `flowrun --version V DECK --np N [options]` and `flowrun --report-versions`.
flow=/path/to/flow
if [ "$1" = "--report-versions" ]; then echo default; exit; fi
deck=$3 np=$5
shift 5
if [ "$np" -gt 1 ]; then exec mpirun -np "$np" "$flow" "$deck" "$@"; fi
exec "$flow" "$deck" "$@"
```

## 3. Parameters

The deck reads each parameter from a file that ERT writes. For multipliers,
`multipliers.tmpl` can be

```
MULTIPLY
  PERMX <MULT_PERM> /
  PERMY <MULT_PERM> /
  PERMZ <MULT_PERM> /
  PORO  <MULT_PORO> /
/
```

with a line such as `MULT_PERM LOGUNIF 0.2 5` for each in `priors.txt`, and
`INCLUDE 'multipliers.inc' /` in the deck at the end of `GRID`, after the
arrays it changes and before `EDIT`. This path stays relative: ERT writes the
file beside the deck's copy.

## 4. Observations

Write one `SUMMARY_OBSERVATION` for each vector and date (`ert-overview`). When
the history is in the deck (`WCONHIST`), a run writes it beside the simulated
vectors, once `WOPRH`, `WWPRH`, `WGPRH` and `WBHPH` are in the deck's `SUMMARY`
section. Take the values and the dates from there: a `WCONHIST` record holds from
its own date to the next, so read from the schedule, its values belong to the
report date after it.

- **What is imposed is not a match.** `WCONHIST` and `WHISTCTL` say which rate
  each producer is held at: with `ORAT` that is the oil rate, and water, gas and
  pressure are left to match. With `RESV` all three rates are.
- **Look at the history first.** A value that stays exactly the same for years
  is a placeholder. Leave it out, and the times when a well is shut.
- **Errors**: a fraction of the value with a lower limit, so that none is zero.
- **Thin the dates.** ERT takes every observation as independent, so many close
  in time make the match look more certain than it is.

## 5. The config

```
NUM_REALIZATIONS 50
MIN_REALIZATIONS 80%
RUNPATH   simulations/realization-<IENS>/iter-<ITER>
ENSPATH   storage
DATA_FILE model/CASE.DATA
ECLBASE   CASE-<IENS>
QUEUE_SYSTEM LOCAL
MAX_RUNNING 8
NUM_CPU     1
MAX_RUNTIME 3600
RANDOM_SEED 1234
GEN_KW MULTS parameters/multipliers.tmpl multipliers.inc parameters/priors.txt
SUMMARY FOPR FWPR FGPR WBHP:*
OBS_CONFIG observations/observations.txt
SETENV FLOWRUN_PATH <CONFIG_PATH>/bin
FORWARD_MODEL FLOW(<OPTS>="--threads-per-process=1")
```

One thread per process, where Flow takes two by default, makes a run use
`MAX_RUNNING` × `NUM_CPU` cores. Set `MAX_RUNTIME` well above the time of the
single run: an extreme draw can keep Flow going without end. In ERT 28
`FLOW(<ECLBASE>)`, as its docs write it, does not parse, and `ert lint` says
wrongly that `FLOW` is not installed.

## 6. Test, then run

Start each command as a job from the study folder, with `cores` at
`MAX_RUNNING` × `NUM_CPU`:

```
ert test_run CASE.ert --disable-monitoring
ert es_mda CASE.ert --weights 4,2,1 --experiment-name match-1 --disable-monitoring
```

ERT prints almost nothing when all goes well, and its first start after it is
installed can take minutes. After the test run, look in the realization's
`RUNPATH`: the parameters in `multipliers.inc`, the line in the deck's copy that
includes them, and Flow's output in `FLOW.stdout.0`. A realization that
finished has a file `OK`, one that failed has `ERROR`. Three weights give four
ensembles: `iter-0`, the prior, and one after each update.

Give every run a new `--experiment-name`: ERT keeps them all in `storage/`, and
two can have the same name. The files under `simulations/` are written over.

## 7. Judge the result

Read it from ERT's storage in the Python REPL. This is not a documented
interface, so look at `dir(ensemble)` where a call fails.

```python
from ert.storage import open_storage

with open_storage("study/storage") as storage:
    experiment = storage.get_experiment_by_name("match-1")
    observed = experiment.observations["summary"]  # response_key, time, observations, std
    for ensemble in sorted(experiment.ensembles, key=lambda e: e.iteration):
        misfit = ensemble.load_all_misfit_data()["MISFIT:TOTAL"]
        parameter = ensemble.load_scalars()["MULTS:MULT_PERM"]
        print(ensemble.name, misfit.mean(), parameter.mean(), parameter.std())
        done = tuple(ensemble.get_realization_list_with_responses())
        curves = ensemble.load_responses("WBHP:PROD", done)  # realization, time, values
```

These are polars data frames. Plot the curves of the prior and of the last
ensemble with the observed points, for each kind of vector, and show how far
the parameters moved from the prior.

Check which observations each update used: ERT leaves some out without a word.
`update_log/` has a folder for each update, with the `status` of every
observation in `Report.csv`. `Active` was used, `nan` has no simulated value on
its date, `collapsed` has the same value in every realization, and `Deactivated,
outlier` is too far from the ensemble. Many outliers in the first update mean
that the prior does not reach the data.

A lower misfit alone is not a good match. Parameters pushed to the ends of
their prior, or a spread that all but disappears after the first updates, mean
that the ensemble is too small, the prior too narrow or the errors too small.
Say so. A period of the history kept out of the observations shows what the
match can predict.
