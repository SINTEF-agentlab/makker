---
name: ert-overview
description: ERT's command line and the config keywords for an ensemble of Eclipse-format runs. Read before writing or editing a `.ert` config.
---

# ERT

ERT reads one config file and runs an ensemble of realizations of it. These
are the commands and keywords of ERT 28. Its docs can describe another
version, so check `ert <command> -h` and the message of a config error against
the one installed.

## Commands

```
ert test_run CASE.ert                    # one realization, no update: check the setup
ert ensemble_experiment CASE.ert         # all realizations, no update
ert es_mda CASE.ert --weights 4,2,1      # ES-MDA, one update per weight
ert es_mda CASE.ert --single-update      # one update: the ensemble smoother
ert convert_observations CASE.ert        # rewrite HISTORY_OBSERVATION as SUMMARY_OBSERVATION
```

`--experiment-name` names the run in ERT's storage, `--disable-monitoring`
leaves out the live status (use it in a job), and `--prior-ensemble-id`
continues from an ensemble that is already there.

## Config keywords

One keyword per line, and `--` starts a comment. `<IENS>` is the realization
number, `<ITER>` the iteration and `<CONFIG_PATH>` the config file's folder.
`DEFINE <KEY> value` makes a `<KEY>` of your own.

| Keyword | Meaning |
|---|---|
| `NUM_REALIZATIONS n` | ensemble size |
| `MIN_REALIZATIONS 80%` | how many must succeed to go on (default: all) |
| `RUNPATH`, `ENSPATH` | where the realizations run, and ERT's storage |
| `DATA_FILE x.DATA` | the deck; each realization gets a copy with every `<KEY>` filled in |
| `ECLBASE CASE-<IENS>` | the case name of that copy and its results |
| `QUEUE_SYSTEM LOCAL` | run on this machine; also `SLURM`, `LSF`, `TORQUE` |
| `MAX_RUNNING n` | how many realizations run at once |
| `NUM_CPU n` | MPI processes for each realization's Flow; else what `PARALLEL` in the deck says |
| `MAX_RUNTIME s` | stop a realization after this many seconds |
| `GEN_KW group template out prior` | scalar parameters: each `<NAME>` in `template` is filled in and written to `out` |
| `FIELD`, `GRID x.EGRID` | a parameter with a value per cell, and the grid it is on |
| `SUMMARY FOPR WWCT:*` | the summary vectors to keep; those observed are kept anyway |
| `OBS_CONFIG file` | the observations |
| `SETENV NAME value` | an environment variable for the steps |
| `FORWARD_MODEL FLOW` | run the deck in OPM Flow |
| `INSTALL_JOB NAME file` | a step of your own, then `FORWARD_MODEL NAME(<ARG>=...)` |
| `RANDOM_SEED n` | the same draws every time |

## Priors

One line per parameter in the prior file of `GEN_KW`: `NAME UNIFORM min max`,
`LOGUNIF min max`, `NORMAL mean std`, `LOGNORMAL log_mean log_std`,
`TRUNCATED_NORMAL mean std min max`, `TRIANGULAR min mode max`,
`PERT min mode max` or `CONST value`.

A `FIELD` reads one prior file per realization. The update can push any value
below zero, so permeability has to be updated as its logarithm:

```
GRID  model/CASE.EGRID
FIELD PERMX PARAMETER permx.grdecl INIT_FILES:fields/permx_<IENS>.grdecl INIT_TRANSFORM:LN OUTPUT_TRANSFORM:EXP
```

## Observations

```
SUMMARY_OBSERVATION WOPR_P1_2015_06
{
   VALUE = 1200;
   ERROR = 60;
   DATE  = 2015-06-01;
   KEY   = WOPR:P1;
};
```

`ERROR` is a standard deviation in the vector's unit and has to be above zero.
`DATE` has to be one the run reports: ERT leaves an observation on any other
date out of the update and gives no warning.
