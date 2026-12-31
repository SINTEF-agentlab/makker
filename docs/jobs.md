# Jobs

A job is work that outlives one tool call: a simulator started as a program, or
code in a REPL that runs longer than a call waits. `MAKKER_JOBS=0` turns them
off.

## What the agent can do

| Tool | What it does |
|---|---|
| `start_job` | Starts a shell command in the background. One that ends within two seconds is answered in full |
| `wait_job` | Waits for a job, or for every running one, up to a time it names |
| `list_jobs` | Running, waiting and ended jobs, each with its state, running time and output file |
| `stop_job` | Ends a job and everything it started |

Starting a job asks for approval the way a shell command does. A job that ends
while the agent is doing something else is reported to it at the start of the
next turn.

A job runs in the project's environments: `julia` on the project's Julia
environment and `python` on its Python environment, once each has been made.
`julia --project=<folder>` runs on another, such as a plugin's own
(`.makker/julia-envs/<name>`).

A REPL call (`run_julia`, `run_python`, `plot_julia`) that runs past 120 seconds
(`MAKKER_EVAL_WAIT`) answers that the code is still running and becomes a job:
the code keeps running in the session, `wait_job` returns its result and
`stop_job` interrupts it. A message you send for the agent's next step
ends its wait early in the same way, so that the agent can answer you. A
subagent's wait goes on: the message is for the agent that started it.

The wait also ends when the REPL has computed nothing and printed nothing for 30
seconds. The code then waits for something, such as a download or a lock, or is
stuck, and the agent is told so and decides which it is.

A call that takes long has two buttons in the web UI. **Run in background** ends the
agent's wait, and the code runs on as a job. **Stop** ends the call, and the agent goes
on knowing that you stopped it. In the TUI, `Ctrl+B` is **Run in background**.

## Several at once

Each job says how many cores it uses. A session's jobs start while their cores
fit the machine and wait in a queue when they do not, so an ensemble of runs
can be started in one go without overloading the machine. To leave cores for
other work, set `job_cores` in the [user config](configuration.md#user-config)
or **Cores for jobs** in the web UI's settings. A session counts
only the jobs it started: two sessions, or a job kept from an earlier one, can
together use more cores than the machine has.

A Julia ensemble (`run_ensemble`) is one REPL call, so it is one job: waiting
for it returns every result, and stopping it, or ending the session, ends its
worker processes too.

## When the session ends

A job ends with the session that started it, however the session ends. A job
started with `keep` runs on, for a run that takes hours; the approval card says
so. A time limit, when one is set, ends the job either way. What the command
leaves running (`sim &`) is part of its job: the job runs until the last of it
ends, and stopping the job ends all of it.

The web UI keeps only a few sessions open at a time and closes the ones not
in use. A session whose jobs would end with it counts as in use until they
have ended, and an update from the page waits for them too. **Stop** in a
chat's menu ends the session, and its jobs with it.

```sh
makker jobs                # running jobs and the latest ended ones (--all for every one)
makker jobs log job-3      # the end of a job's output
makker jobs stop job-3
makker jobs clear          # delete the records of ended jobs
```

In the web UI, the overview at the right lists them as they run, with the
end of each one's output, and stops a command. In the TUI, `/jobs` lists them and
`/jobs stop <job>` ends one. A job's record
and output are in `.makker/jobs/<number>/` in the workspace, and the session's
[trace](trace.md) notes when each command started and how it ended. The output
is kept whole in `output.log` there, however much the command prints, and the
folder stays until `makker jobs clear` deletes those of ended jobs. A terminal
session that ends while jobs it kept are running names them as it leaves.

A job reads as lost when the process that ran its command was killed without
leaving a record. Its command may still be running then, and Makker cannot
stop it: stopping such a job names the process id the command had, to look for
on the machine.
