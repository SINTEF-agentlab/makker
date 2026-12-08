# Configuration

Three layers, each optional: workspace config, user config, environment.
For the model, precedence is `--model` flag, then workspace, then user
config, then `$MAKKER_MODEL`, then the built-in default.

## Workspace config

`.makker/config.toml` in the workspace, written by `makker plugins` and by
the TUI when you save a choice:

```toml
model = "<provider:model>"         # optional, overrides the user default
plugins = ["jutuldarcy", "opm"]    # what this project uses

[plugin.jutuldarcy]
source_path = "/path/to/JutulDarcy.jl"  # a checkout of its package to work on

[julia]
sysimage = true                    # start sessions from this folder's system image

[python]
enabled = true                     # the Python REPL (on unless set to false)

[executables]
flow = "/opt/opm/bin/flow"         # this project's own build of a program
```

`plugins` lists the project's [plugins](plugins.md), by name or by the path of
a folder. Each is a layer of every session here. The project's Julia
environment is made with the Julia packages of all of them; the order only
decides which keeps it when two do not fit together, and the later one gets
an environment of its own (`.makker/julia-envs/<name>`). `--plugin <name>` on
the command line adds to the list. A config an older version wrote, with
`[workspace] simulator`, is still read. Every session has the Python REPL,
unless `[python] enabled` is `false`, and a Julia REPL when the machine has
Julia; a folder without a config has the same.

`[plugin.<name>] source_path` names a checkout of a plugin's Julia package; a
relative path is the project folder's. Once you agree to it with
`makker plugins trust <name>`, the next session develops it into the project's
environment, with the checkout's own bounds, and again whenever the environment
is made anew. Compiling a checkout runs its code, and a config can come with a
cloned project, so a session leaves it out until then and says so. A
config an older version wrote, with `[simulator.<name>]`, is still read. A
Windows path goes between single quotes (`'C:\Users\me\JutulDarcy.jl'`) or is
written with forward slashes: between double quotes a backslash begins an
escape.

The `[julia] sysimage` key is written by `makker sysimage build` and
`clear`, so it is not normally edited by hand. When it is on and the image is
missing or out of date, the session starts Julia without it, and the first
Julia call says why and names the fix; see [the system image](sysimage.md).

This file is safe to commit: API keys never go here, and the approval mode
is never the folder's to set.

Opening a folder runs its Julia environment, the way `julia --project` does:
its packages, and a system image if it has one, run as you. So open a folder
from someone else only if you would run its code. A plugin folder that came
with the project (in `.makker/plugins/`, or named by its path in the config)
is used without its Julia environment and its MCP servers until you agree:
`makker plugins add` is the yes, and `makker plugins trust` gives it for one
already listed.

## User config

`<state home>/config.toml` (default `~/.local/share/makker/config.toml`)
holds user-wide defaults: the model, the models pinned to the top of the
model menu, where compaction runs, where the programs plugins need are, and
each model's [settings](models.md#settings):

```toml
model = "<provider:model>"
pinned_models = ["<provider:model>"]
compact_at = 85                    # percent of the window, 50 to 95

[executables]
flow = "/opt/opm/bin/flow"         # written by `makker plugins set flow <path>`

[model_settings."<provider:model>"]
effort = "high"
output = 32768
context = 131072
```

A program is looked for in the project's `[executables]`, then the user
config's, then the variable the plugin names (`OPM_FLOW` for `flow`), then
`PATH`.

Set the model from the TUI model selector with `Ctrl+A` (save for all
workspaces), the settings from the model's settings in the web UI or
`/effort` in the TUI, and `compact_at` at the foot of the web UI's context view
(see [context](context.md#growth-and-its-limits)).

## API keys

Keys are read from the process environment, a `.env` in the workspace
folder, and the user-global `<state home>/.env`, in that order of
precedence. The global file is what the interactive key prompts write to,
with owner-only permissions. Recognized:
`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `OPENROUTER_API_KEY`.
Only these are read from the workspace `.env`; its other variables are left
alone. The workspace is the folder Makker was started in: a server reads that
folder's `.env` once, not the one of each project opened in the window.
Ollama needs none. The agent's shell commands and Julia session run without
these variables, or any other named like a credential (ending in `_API_KEY`,
`_ADMIN_KEY`, `_TOKEN` or `_SECRET`, such as `GITHUB_TOKEN`), so a command
that prints its environment cannot copy one into the session's trace or
transcript.

You never have to find or edit that file by hand. Set or change a key in
whichever interface you use:

- **Command line:** `makker key` lists which provider keys are set (and
  where each comes from); `makker key <provider>` (e.g. `makker key
  openai`) prompts for a key and saves it. This is the way to replace a wrong
  or expired key, and it needs no checkout, workspace, or Julia.
- **Terminal UI:** `/key` shows the same status; `/key <provider>` opens a
  prompt to set or replace one.
- **Web UI:** if the selected model has no key, a dialog asks for it before the
  session starts; **API keys…** in the model menu opens the same dialog any time.

Because the process environment and a project `.env` take precedence over the
saved file, a key set there shadows the saved one. The status views flag this
so a stale shell variable can't silently override a key you just changed.

## Environment variables

| Variable | Meaning |
|---|---|
| `MAKKER_MODEL` | Default model when no flag or config sets one (useful in CI) |
| `OPENROUTER_API_KEY` | API key for `openrouter:<vendor>/<model>` models; also saved by `makker key openrouter` |
| `MAKKER_JULIA_THREADS` | Compute threads for the Julia kernel: an integer, or `auto` for all logical cores. Defaults to physical cores minus one; the `--threads` flag overrides it. Jutul's assembly and preconditioner are threaded, so this speeds up larger solves. The kernel adds one interactive thread on top, and pins OpenBLAS to one thread (unless `OPENBLAS_NUM_THREADS` is set) to avoid oversubscription. The eval/benchmark harness uses the same policy (production parity); pin it per run with this variable. |
| `MAKKER_HYPRE_THREADS` | OpenMP threads for HYPRE's BoomerAMG (JutulDarcy's CPR pressure preconditioner). Defaults to physical cores minus one, capped at 8 (HYPRE's solver performance degrades with many threads). Independent of the Julia compute-thread count. |
| `MAKKER_NO_XVFB` | Opt out of starting a virtual display on headless Linux (plotting then errors at use) |
| `MAKKER_SYSIMAGE` | Start from the folder's [system image](sysimage.md) when the workspace config says nothing (`1`/`true` to enable). The `--sysimage` / `--no-sysimage` flags override it |
| `MAKKER_JOBS` | Set to `0` to turn off [jobs](jobs.md) |
| `MAKKER_EVAL_WAIT` | Seconds a REPL call waits before it answers that the code is still running (default 120) |
| `MAKKER_SHELL_PYTHON` | Set to `allow` to let the shell run `python` and `pip` in a session that has a Python REPL |
| `MAKKER_NO_OPEN` | Never open the web UI in a browser or artifacts in the OS default application (CI, tests) |
| `MAKKER_NO_UPDATE_CHECK` | Skip the once-a-day release check at launch |
| `MAKKER_REVIEW` | Developer tool: set to `1` to auto-review every finished turn (see [session review](review.md)) |
| `MAKKER_REVIEW_MODEL` | Model the reviewer uses (default `openai:gpt-5.4`) |
| `XDG_DATA_HOME` | Relocates the state home (`<value>/makker`) |
| `MAKKER_SERVER_TOKEN` | The token the web server asks for, in place of the one in the state home (for a launcher that builds the link itself) |

## What lives where

In the workspace:

```
<workspace>/
  .makker/
    config.toml          # workspace config (committable)
    julia-env/           # the project's Julia environment
    julia-envs/<name>/   # a plugin's own, where its packages do not fit the project's
    python-env/          # the project's Python environment
    plugins/             # plugin folders that belong to the project
    sysimage/            # the system image, if this folder has one (several GB)
  makker-output/
    sessions/<date>-<id>/
      artifacts/         # plots and reports the agent saved
```

In the state home (default `~/.local/share/makker/`, created owner-only):

```
config.toml              # user config
plugins/                 # your own plugin folders, for every project
providers.toml           # model servers you add (see own-model-server)
.env                     # saved API keys (owner-only)
server-token             # the web server's token (owner-only)
ollama-context.json      # context sizes measured for local Ollama models
workspaces/<hash>/
  memory/                # the workspace's agent-maintained memory
  sessions/<id>/
    trace.sqlite         # the session event log
    checkpoints.sqlite   # conversation state (resume, model switching)
    julia-startup.log    # kernel boot log, referenced by error messages
julia/
  envs/base/             # the base Julia packages, prepared once per machine
  envs/<plugin>/         # a plugin's Julia packages with the base, prepared once
  runtime/<package>/     # Makker's own Julia packages, at one place
  dist/                  # the Julia `makker setup` fetched, where there was none
eval-logs/               # Inspect logs from makker eval
```

The state home is keyed by a hash of the workspace path, so the same folder
always maps to the same memory and session history.
