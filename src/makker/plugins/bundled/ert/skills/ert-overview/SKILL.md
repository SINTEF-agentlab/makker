---
name: ert-overview
description: What ERT is, its command line and the config keywords for an ensemble of Eclipse-format runs. Read before writing or editing a `.ert` config.
---

# ERT

ERT reads one config file and runs an ensemble of realizations of it. It is a
program: use its command line, and read `ert --help` and `ert <command> -h`
for what this installed version offers, since the docs and the version can
differ.

## Commands (headless)

```
ert test_run  CASE.ert                       # one realization, no update: check the setup
ert ensemble_experiment CASE.ert             # all realizations, no update
ert es_mda CASE.ert --weights 8,4,2,1        # ES-MDA, one iteration per weight
ert es_mda CASE.ert --single-update          # one update (the old ensemble smoother)
ert convert_observations CASE.ert            # rewrite HISTORY_OBSERVATION as SUMMARY_OBSERVATION
```

`--target-ensemble` names the iterations (default `iter-%d`),
`--prior-ensemble-id` continues from an existing ensemble, `--experiment-name`
names the experiment, and `--disable-monitoring` suppresses the live monitor
(use it in a job). There is no `ensemble_smoother` command in the version the
docs describe. Always run `test_run` first.

## Config keywords

One keyword per line, `--` starts a comment, `<IENS>` is the realization number
and `<ITER>` the iteration. `DEFINE <KEY> value` makes `<KEY>` usable later.

| Keyword | Meaning |
|---|---|
| `NUM_REALIZATIONS n` | ensemble size (an update needs at least 2) |
| `RUNPATH`, `ENSPATH` | where each realization runs (default `simulations/realization-<IENS>/iter-<ITER>`) and where ERT stores results (default `storage`; not for people to read) |
| `DATA_FILE x.DATA` | the deck, templated into every runpath under the `ECLBASE` name |
| `ECLBASE NAME-<IENS>` | the case name of the outputs; all upper or all lower case |
| `DATA_KW <NAME> value` | replaces `<NAME>` in the deck |
| `QUEUE_SYSTEM LOCAL` | also `SLURM`, `LSF`, `TORQUE` |
| `QUEUE_OPTION LOCAL MAX_RUNNING n` | how many realizations run at once (`MAX_RUNNING` alone: the same, general form) |
| `NUM_CPU n` | cores for each realization (ignored for `LOCAL`); else ERT reads `PARALLEL` from the deck |
| `MIN_REALIZATIONS n` or `n%` | how many must succeed for the iteration to count (default: all) |
| `MAX_RUNTIME s`, `MAX_SUBMIT n` | time limit per realization, tries per realization |
| `GRID x.EGRID` | needed for `FIELD` parameters |
| `GEN_KW group template out prior` | scalar parameters from a prior file, written into `out` from `template` |
| `FIELD ID PARAMETER out INIT_FILES:... FORWARD_INIT:True` | a grid parameter; `ID` at most 8 characters |
| `SUMMARY FOPR WWCT:*` | summary vectors to load from the run (`.SMSPEC`, `.UNSMRY`) |
| `OBS_CONFIG file` | the observations |
| `FORWARD_MODEL FLOW` | the OPM Flow step (see `ert-flow-history-match`); in ERT 28 without arguments |
| `INSTALL_JOB NAME file` | register your own step, then `FORWARD_MODEL NAME(<ARG>=...)` |
| `RANDOM_SEED n` | reproducible draws |

Priors, one line per parameter in the prior file: `NAME UNIFORM min max`,
`NORMAL mean std`, `LOGNORMAL log_mean log_std`,
`TRUNCATED_NORMAL mean std min max`, `LOGUNIF min max`, `CONST value`,
`TRIANGULAR min mode max`, `PERT min mode max`. A parameter `A` in a
`GEN_KW` prior is `<A>` in the template. For the template to do anything, the
deck must `INCLUDE` the file that the template produces.

## Observations

```
SUMMARY_OBSERVATION FOPR_2015_06
{
   VALUE = 1200;
   ERROR = 60;
   DATE  = 2015-06-01;
   KEY   = FOPR;
};
```

`KEY` is a summary vector (`WOPR:WELL`), `DATE` is `YYYY-MM-DD` (or `DAYS`,
`RESTART`), `ERROR` an absolute error unless `ERROR_MODE = REL` or `RELMIN`
(then `ERROR_MIN`). A zero error is rejected. `HISTORY_OBSERVATION` is no
longer supported. Every observed vector must also be in `SUMMARY`.

## Checked on this machine

ERT 28.0.4 from `pip install ert` on Python 3.12 (the docs describe 29, so
read `ert --help` and `ert <command> -h` for the installed one). `ert lint`
also exists, and `ert api` serves the data over HTTP (not needed here).
`lint` wrongly reports that no forward model step such as `FLOW` is
installed; a `test_run` works. `ert` exits 0 on success. The Python route to
the misfit and the updated parameters is in `ert-flow-history-match`, step 7.
