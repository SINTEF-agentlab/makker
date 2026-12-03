# Jobs

A job is work that outlives one tool call: a simulator started as a program, or
code in a REPL that runs longer than a call waits. Jobs are off by default for
now; `MAKKER_JOBS=1` turns them on.

## What the agent can do

| Tool | What it does |
|---|---|
| `start_job` | Starts a shell command in the background and returns at once |
| `wait_job` | Waits for a job, or for the first of several, up to a time it names |
| `list_jobs` | Running, waiting and ended jobs, each with the end of its output |
| `stop_job` | Ends a job and everything it started |

Starting a job asks for approval the way a shell command does. A job that ends
while the agent is doing something else is reported to it at the start of the
next turn.

A REPL call (`run_julia`, `run_python`) that runs past 120 seconds answers that
the code is still running and becomes a job: the code keeps running in the
session, `wait_job` returns its result and `stop_job` interrupts it.

## Several at once

Each job says how many cores it uses. Jobs start while their cores fit the
machine and wait in a queue when they do not, so an ensemble of runs can be
started in one go without overloading the machine.

A Julia ensemble (`run_ensemble`) is one REPL call, so it is one job: waiting
for it returns every result, and stopping it, or ending the session, ends its
worker processes too.

## When the session ends

A job ends with the session that started it, however the session ends. A job
started with `keep` runs on, for a run that takes hours; the approval card says
so. A time limit, when one is set, ends the job either way.

```sh
makker jobs                # running jobs and the latest ended ones
makker jobs log job-3      # the end of a job's output
makker jobs stop job-3
makker jobs clear          # delete the records of ended jobs
```

In the TUI, `/jobs` lists them and `/jobs stop <job>` ends one. A job's record
and output are in `.makker/jobs/<number>/` in the workspace.
