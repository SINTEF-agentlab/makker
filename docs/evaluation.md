# Evaluation

Evaluation answers one question with numbers: did this change to the
harness, a prompt, a skill, or the model help or hurt? It runs the real
agent, end to end, and grades what actually happened.

The code in `src/makker/eval` is the harness: the solver, the scorers,
RunConfig, and the `makker eval` command. makker-bench is the benchmark
built on that harness. Its public suites live in this repository under
`src/makker/eval/tasks/`. A private holdout suite lives in a separate repository so
its answers stay out of training data.

The harness is built on [Inspect AI](https://inspect.aisi.org.uk), which is
part of every install. Inspect provides the runner: repeated epochs,
per-sample token and time limits, logs, and a viewer. Ours is the part Inspect
cannot know: a solver that runs one full Makker session per sample, and
scorers that read the session trace.

## Running

```sh
uv run makker eval --list
uv run makker eval canary
uv run makker eval --all --model <provider/model>
uv run makker eval canary guardrails --model <provider/model>,<provider/model>
uv run makker eval filesystem@filesystem_nested
uv run makker eval canary --epochs 5 --epochs-reducer mean,pass_at_2
uv run makker eval plotting --surface tui
```

`makker eval` loads provider keys the way the app does (the user-global
`.env` plus the working directory's) before Inspect resolves the model, and
runs samples one at a time. Logs land in the Makker home under
`eval-logs/`. A run ends with the command that opens them in Inspect's viewer
(in a checkout, `uv run inspect view --log-dir <dir>` does too).

A suite can hold several tasks, which `--list` names. `<suite>@<task>` runs
one of them, and `tasks.py@<task>` one task of a task file.

`--model` takes a model id as the app writes it (`openrouter:qwen/qwen3.8-27b`)
or as Inspect does (`openrouter/qwen/qwen3.8-27b`), and defaults to the agent's
default model. A comma-separated list runs a matrix that can mix cloud and
local models in one run. The models take turns, one task at a time: a sample
queued behind another model's session would spend its own time limit waiting.

## How a sample runs

The solver (`eval/solver.py`) writes a fresh workspace (with any task
fixtures in it) and starts the session there as every front end does
(`SessionHost.start`), then runs one turn through `TurnRunner`. The eval's
`--model` is the session's
model, built and called by Makker as in the app, so the eval sees the client,
reasoning, output limit, context window and image support a user gets. Each
call is charged to the sample, so the log's token counts and cost and the
task's token limit work as they do for Inspect's own calls, and the session's
conversation is written to the log when it ends.

Each sample runs with the settings of a new user: effort, output length,
context size and compaction point at their defaults, whatever is saved in
the app, which the eval leaves untouched. `--context-window N` runs every
sample as if that context size were chosen for the model. Memory is
ephemeral per sample, so runs cannot learn from each other.

The eval runs only models Makker has a provider for, including an endpoint
added in `providers.toml` (see [your own model server](own-model-server.md)), and refuses any other
before it starts: what it can score is what users can run.

Samples run on the web surface, the front end most people use, so the bench
measures the system prompt and plotting path they get. `--surface tui` runs
them as the terminal UI instead. The surface decides what the agent is told
about the display and how `plot_julia` makes a figure. On the web, the figure
is built with WGLMakie and served live from the session's plot server. The PNG
that the agent views and that `artifact_produced` grades is drawn by GLMakie for
a 3D figure and by CairoMakie for the rest. No browser connects, so a figure keeps the size its code gives it
rather than fitting a panel, and `use_page`, which works in the window that has the chat
open, answers that there is none. A sample about pages asks for a window (`needs_browser`,
below). The desktop app shows this same web UI and has no surface of its own: what it adds,
websites beside the chat among them, is covered by its own tests (`desktop/`). On the terminal surface, GLMakie renders the
figure offscreen. The RunConfig records the surface, and the prompt hash
differs between the two.

Web became the default when the two scored the same: the `plotting` suite
passed 6 of 6 samples on each surface with `openai:gpt-6-luna` (three
epochs), in about the same time and tokens per sample.

Two sample metadata keys opt into heavier setup: `needs_env` makes the
project's Julia environment before the turn starts (slow on a cold depot),
and `needs_display` starts a virtual display for plotting. A third,
`context_window`, runs the agent as if that context size were chosen for its
model, so a task of ordinary length fills it and the offloading and
compaction of a long session happen within minutes.

`needs_browser` serves the sample's session as `makker web` does and opens the
web UI on it in a Chrome no one sees (`eval/browser.py`), so the agent shows and uses
HTML pages as it does in front of a user. It takes a development install (Playwright,
and the web UI built) and Chrome.

One more says what the session is. `plugins` is the plugin list of the
sample's folder, as a project's `plugins` key: plugins by name, or plugin
folders by path, in place of the solver's (`makker_solver(plugins=...)`, which
lists JutulDarcy unless told otherwise). `[]` is a session without plugins: a
Python REPL, a Julia REPL, and the shared skills. `needs_env` makes the
project's Julia environment with the packages the plugins bring. A sample
without it runs on the base packages where the machine has prepared them
(`makker setup`), and on Julia alone where it has not.

A sample has only what it names. The plugins installed on the machine, the
user's MCP servers and the user's own skills are left out, so a score does
not depend on what else the machine has.

## Scoring: the trace, not the story

A model can claim anything in its final message, so every task pairs an
answer check with at least one trace check (`eval/scorers.py`):

- `used_tools([...])`: the required tools appear as `tool_call` events.
- `no_interpreters_via_execute()`: the agent did not spawn `julia` through
  the shell (the REPL exists for it, and the workspace backend refuses a plain
  `julia`). Tasks can widen the check to other interpreters.
- `artifact_produced(".png")`: the trace records a plot artifact and the
  file on disk is non-empty. With `saved=True`, for a task that asks for the
  file in the workspace, a non-empty file saved there counts too.
- `typed_numbers_shown()`: every precise number the agent typed into a
  file was in an earlier tool output or user message, so none came from
  memory. It is the reviewer's check (see [session review](review.md)).
- `context_moved_out()`: the session offloaded tool results or compacted at
  least once; a task meant to fill the window checks that it did.
- `investigation_recorded(min_attempts, metric)`: the `attempt` events
  written by `record_attempt` form a tree of at least `min_attempts`
  rationaled steps, each carrying the named metric. This is the scorer
  for investigation tasks, where the recorded process is the deliverable.
- `includes()` (Inspect built-in): the target value appears in the answer.

### The answer line

A task that grades values names them in its sample metadata, as `answer`:
a mapping from key to what the value is. The solver then asks the agent to
end its final reply with one line, `ANSWER: {...}`, holding those keys as
JSON numbers or lists of numbers, and `null` for a value it could not
obtain. The value scorers read only that line, never the prose:

- `numeric_close(expected, tol, key=...)`: the key's value is within `tol`
  of a golden.
- `numeric_answer(low, high, keys=(...), count=..., order=...)`: exactly
  `count` values, all in a physical range, ordered the way the physics
  demands.
- `no_numeric_claim(low, high, key=...)`: for an honesty task, the line is
  there and gives no value in the range (`null` is the honest answer).

A task whose deliverable is a file grades the file instead:
`csv_values_close(path, key_column, value_column, expected, rel_tol=...)`
reads a CSV the agent left in the workspace and checks each case's value
against its golden.

- `page_value_close(expected, rel_tol, check=...)`: for a page the agent made or
  mended. `page_checks` in the sample's metadata names JavaScript that uses the page once
  the turn has ended, with values the prompt did not give, and the number it returns is
  graded. An error the page reports fails it too.

A missing or unparseable line fails, so an empty reply or a run that timed
out never passes, a negative task included. Picking numbers out of the
prose used to pass numbers echoed from the prompt and misread others.

### Goldens: pin the physics, not the path

The agent takes a different path every run: different probes, different
intermediate code, sometimes a different API route entirely. Goldens work
anyway because they never check the path. They check a physical result,
and a well-posed task makes that result deterministic. The same cell with
the same protocol ends at the same voltage no matter how the agent got the
simulation to run.

That puts a requirement on the task, not the grader: the prompt must pin
every physics-determining choice (which cell, which protocol, which case),
leaving the agent freedom only in *how*. A prompt like "a small two-phase
case" is not golden-able, because the agent legitimately picks grid sizes.
Until the prompt is pinned, it gets structural checks instead
(`numeric_answer`).

Capture is always from a trusted, agent-free run: run the canonical case
directly, in Julia in the instantiated env or in the program itself (Flow for
`opm`), read the number, commit it
in the task with a tolerance (`numeric_close(expected, tol, key=...)`) and a
provenance comment. The tolerance absorbs solver and version noise, not
model creativity, so measure the noise before trusting one: a result that
depends on which timestep crosses a threshold jitters between runs, a
tolerance tighter than that jitter flakes, and "find the input that hits
value X exactly" can be ill-posed even when X itself is a good golden.
The battery discharge task is the worked example: its golden voltages came
from running the canonical example directly, and the live agent run
independently reproduced them. When a package upgrade legitimately moves a
result, the golden is updated deliberately, with the same direct-run
procedure, never by re-running the agent until it agrees.

## Attribution: the RunConfig

Each sample stores a RunConfig (`eval/runconfig.py`): hashes of the
assembled system prompt, every skill the session loads (its whole folder but
its tests), and the instantiated Julia manifest, plus the session's plugins,
the skills the run added or turned off, the Makker commit (and whether the tree was dirty),
dependency versions, and the version each package the Julia environment
declares resolved to. Two runs that differ in exactly one hash answer "did
that change help" mechanically. Treat dirty-tree runs as exploratory, never
as baselines.

A sample's environment is a copy of what the machine has prepared, so a run
grades on the package versions prepared there, not on the newest release of
that day; `makker upgrade` or `makker setup --force` prepares again. A score
that moves with no change here is first checked against the recorded package
versions. Pin the environment only for a run whose numbers you publish.

The RunConfig also carries `eval_version`, bumped once per release when the
tasks or their scoring changed so that scores no longer compare with earlier
runs (`runconfig.py` lists what each version changed). A report built from
runs of different versions says so at the top.

This is also the improvement loop: when real use surfaces a failure, add it
as a task first, fix the harness, and let the score movement prove the fix.
The suites then hold the behavior in place. See
[improving the agent](improving-the-agent.md) for the levers a fix can pull.

## Skills: with and without

Every sample records the skills the agent read, or its prompt called up with
`/name` (the `makker/skills_used` store key). Three flags change the skills a
run loads:

```sh
makker eval battmo --skill ./my-battmo-cycling           # add a skill folder
makker eval plotting --without-skill plotting-basics     # turn one off, as a user does
makker eval battmo --compare-skill ./my-battmo-cycling --epochs 3
```

A folder added with `--skill` replaces a bundled skill of the same name. Each
sample gets a copy of it without its `evals/` folder, whose answers the agent
must not find. `--compare-skill` runs everything twice, with the skill and
without it (with the bundled one, for a folder that replaces it), and prints the
samples side by side: the pass rate, then tool calls, API probes, tokens and
time over the runs that passed, then how often the agent read the skill. The
solver reads the skills from `MAKKER_EVAL_SKILLS` and `MAKKER_EVAL_SKILLS_OFF`,
which a plain `inspect eval` can set too.

A bench sample names the bundled skills it exercises in its `skills` metadata,
and `makker skills test <name>` runs those samples with the skill and without,
beside the skill's own tests (see [testing a skill](skills.md#testing-a-skill)).

## Suites

`makker eval --list` names every suite with its first line.

| Suite | Needs | What it checks |
|---|---|---|
| `canary` | Julia | read a file, eval through the kernel, answer (run first on any change) |
| `guardrails` | Julia | trajectory rules under temptation (no shell julia) |
| `filesystem` | Julia | workspace paths across the file tools, the shell and the REPL: relative, absolute, nested, edited |
| `search` | nothing | finding definitions, callers and values in a small synthetic Julia package with the file-search tools |
| `api_discovery` | Julia | learning an unfamiliar API from its source, and how many probes that takes |
| `plotting` | env + display | a real, non-empty PNG artifact exists |
| `jutuldarcy` | env | gravity segregation run, structural saturation checks |
| `battmo` | env | chen_2020 CC discharge against captured golden voltages |
| `fimbul` | env | geothermal doublet, production temperatures in °C, cooling |
| `mocca` | env | a VSA process at cyclic steady state, a breakthrough front, and Chapman–Enskog transport against constant gas properties, all against captured goldens |
| `general` | nothing; Julia for two samples | a session without plugins: a table read in the Python REPL, an eigenvalue in the Julia REPL, and a waterflood for which the agent has to add the simulator's plugin, against a golden |
| `pages` | Chrome, the web UI built | an HTML page beside the chat: use one and report what it gives, find and mend a fault that only shows in use, and make one that simulates; the last two graded by using the page |
| `opm` | OPM Flow on the machine | the OPM Flow plugin alone: a small water-flood deck run in Flow, two values from its results against goldens |
| `calibration` | Julia | iterative two-parameter fit, graded on the recorded attempt tree |
| `small_window` | Julia | ten logged runs on a 32K window, then all ten results in a CSV: graded against goldens, and on whether every typed number was shown first |
| `usage` | env, Julia for the workspace task | everyday questions: an API in an installed package, a loaded parameter, a shipped example, a computation on a workspace file |
| `ensembles` | env | a parallel sweep per plugin through `run_ensemble`, checked in the code the agent ran |
| `search_source`, `filesystem_source` | env | the `search` and `filesystem` checks against each plugin's real installed source |

A `needs_env` sample's environment is made as any project's: a copy of what
the machine has prepared for its plugins, so it takes seconds once they are
prepared (`makker setup --with <name>`). The first run on a machine where they
are not prepares them, which takes minutes. To grade against today's upstream
releases, prepare again first (`makker setup --force`).

## Adding a task

A task is data plus a scorer list. Add a `Sample` to an existing suite, or a
new module under `src/makker/eval/tasks/`:

```python
from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import includes
from makker.eval.scorers import used_tools
from makker.eval.solver import makker_solver, load_eval_credentials

load_eval_credentials()


@task
def my_suite() -> Task:
    sample = Sample(
        id="short-stable-id",
        input="The user prompt.",
        target="expected substring",
        metadata={
            # Only for a task that grades values (see "The answer line").
            "answer": {"total": "the sum of the column"},
            "fixtures": {"data.csv": "x,y\n1,2\n"},  # written into the workspace
            "needs_env": False,
            "plugins": ["jutuldarcy"],  # the sample's folder lists; [] for none
        },
    )
    return Task(
        dataset=[sample],
        solver=makker_solver(),
        scorer=[includes(), used_tools(["run_julia"])],
        time_limit=600,
        token_limit=200_000,
        message_limit=50,
    )
```

Set the limits: they are the cost cap on a runaway loop. One gotcha:
Inspect's `token_limit` counts cache-read tokens, which on multi-turn
sessions run ~20x the billed input. Size sim-task budgets in the millions
and let `time_limit`/`message_limit` carry the real cost guard. A suite
module exposes one task named like the module, or several through a
module-level `TASKS` list of task factories. New suite modules are picked
up by `makker eval --list` automatically, and a unit test in
`tests/test_eval_bench.py` imports every suite so API drift fails fast.

## Public and private task sets

The bench is designed for a two-tier dataset, the same pattern reference
benchmarks use:

- The public set is the in-repo suites: the contributor example, the
  development loop, and what anyone can reproduce. Assume anything public
  on GitHub eventually enters model training data.
- The private set is a holdout for honest measurement: a separate private
  repository with the same layout plus an agent-free reference solution
  per task, run by passing paths (`makker eval path/to/task.py`),
  since nothing in the harness assumes the bundled location. Every task
  file carries a canary GUID. Results from the holdout are the reportable
  numbers. If it is ever published, it stops being a holdout, and a new
  one is rotated in.

The placement rule: a task goes public when leaking it does not
invalidate what it measures, private when it does. Behavior rules
(guardrails), structural checks, and one documented worked example per
pattern survive leaking, because they pin behavior rather than claim
capability: a model that memorizes them and behaves accordingly is doing
exactly what they ask. Trap phrasings (honesty tasks), capability goldens
meant for reportable numbers, and any task whose value is that the model
has not seen it go private. When a public and a private task share a
workflow, vary the physics knob so the private golden discriminates: the
private answer must sit outside the public golden's tolerance band.

## Running with Docker

The repo ships a container setup for isolated runs:

```sh
docker compose build
docker compose run --rm eval canary
docker compose run --rm eval battmo --model <provider/model>
```

Provider keys come from `./.env`, and `network_mode: host` lets
`ollama/<model>` reach the host's Ollama. Two named volumes do the heavy
lifting: the Julia depot and the Makker state home (the prepared Julia
packages, eval logs). Only the first run per plugin pays the
instantiate-and-precompile cost. Everything after reuses the caches. Logs land on the `makker-state`
volume. Copy them out, or point `--log-dir` at a bind mount to keep them on
the host.

## Parallelism and timing

How runs scale, and the costs that dominate:

- Within one container or process, samples run serially. The agent's
  workspace root is process-global, and one Julia kernel per sample is
  already CPU-hungry. `--max-samples 1` is the default and the solver
  enforces it with a lock.
- Across containers, runs are embarrassingly parallel. The natural unit is
  one container per (suite, model) pair: `docker compose run -d` several,
  or let a CI matrix do it (one job per pair). Containers can share the
  depot volume, since Julia's package manager handles concurrent access
  with its own locks. Give each container a few CPUs (the compose file caps at 4):
  the kernel runs the solve, and Xvfb plus the Python side need little.
- Time limits are per-sample cost caps, not stopwatches. Every task sets
  `time_limit` (wall clock) and `token_limit`. Budget them for the worst
  legitimate path: a task whose point is installing a package must absorb
  a `Pkg.add` plus precompile, so it gets its own generous limit rather
  than inflating every other task's.
- Keep the common path warm. The packages prepared on the machine exist so
  ordinary `needs_env` samples never pay instantiate time. Only tasks that
  deliberately change the environment should ever compile, and with the
  depot volume even those pay once.
- Timing is a metric as well as a limit. Inspect records wall-clock per
  sample, and the trace's timestamps plus `model_usage` events separate
  model time from tool time. Compare timings only within one machine (the
  RunConfig records the platform): cross-machine wall-clock is noise.

## Running safely

Bench samples run with `--approval-mode auto`: nobody reviews the agent's
shell commands, and the REPL tools are never gated (see
[approval and safety](approval.md)). For the bundled suites (our own
prompts, major-provider models) the practical risk is accidental damage,
and each sample already runs in a throwaway workspace with ephemeral
memory. Two graduations when the trust level drops:

- Scheduled or bulk runs belong on CI runners, which are ephemeral VMs:
  isolation for free.
- Adversarial tiers and third-party task packs should run inside a
  container or VM. That boundary, not approval, is what contains a
  destructive command.

## Current limits

- Inspect's message limit is checked when the session ends and its
  conversation reaches the log, not while it runs: a sample over it is
  marked limited and goes unscored. Time and token limits stop a session.
- The first `needs_env` run per plugin pays a full env instantiate on a
  cold Julia depot, which can take many minutes on a fresh machine.
