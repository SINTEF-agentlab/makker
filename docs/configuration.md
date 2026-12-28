# Configuration

Three layers, each optional: workspace config, user config, environment.
For the model, precedence is `--model` flag, then workspace, then user
config, then `$MAKKER_MODEL`, then the built-in default.

## Workspace config

`.makker/config.toml` in the workspace, written by `makker plugins`,
`makker sysimage`, the web UI's settings, and the model menus when you choose a
model for the folder:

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
`[workspace] simulator` and `[simulator.<name>]`, is still read.

Every session has the Python REPL, unless `[python] enabled` is `false` and no
plugin on the list asks for Python packages, and a Julia REPL when the machine
has Julia; a folder without a config has the same.

`[plugin.<name>] source_path` names a checkout of a plugin's Julia package; a
relative path is the project folder's. Once you agree to it with
`makker plugins trust <name>`, the next session develops it into the project's
environment, with the checkout's own bounds, and again whenever the environment
is made anew. Compiling a checkout runs its code, and a config can come with a
cloned project, so a session leaves it out until then and says so. A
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
its packages, and a system image if it has one, run as you. Its Python
environment, `.makker/python-env/`, runs at the first Python call. So open a
folder from someone else only if you would run its code. A plugin folder that came
with the project (in `.makker/plugins/`, or named by its path in the config)
is used without its Julia environment and its MCP servers until you agree:
`makker plugins trust <name>` is the yes, and so is adding it by its path. The servers in a folder's `.mcp.json` wait for
`makker mcp trust` the same way ([MCP servers](mcp-servers.md)).

## User config

`<state home>/config.toml` (default `~/.local/share/makker/config.toml`)
holds user-wide defaults, all of them optional. **Settings** in the
[web UI](web-ui.md) changes most of them, and saves them here:

```toml
model = "<provider:model>"
pinned_models = ["<provider:model>"]
compact_at = 85                    # percent of the window, 50 to 95
approval_mode = "ask"              # of new sessions: "ask", "workspace" or "auto"
julia_threads = 8                  # or "auto" for all logical cores
job_cores = 8                      # cores the jobs of one session may use together
max_live_sessions = 4              # how many chats the web server keeps open
update_check = true                # look for a new release once a day
computer_use = false               # let the agent use the programs open on this computer
ollama_host = "http://gpu-server:11434"  # where Ollama answers, if not on this machine

[executables]
flow = "/opt/opm/bin/flow"         # written by `makker plugins set flow <path>`

[model_settings."<provider:model>"]
effort = "high"
output = 32768
context = 131072
```

A program is looked for in the project's `[executables]`, then the user
config's, then the variable the plugin names (`OPM_FLOW` for `flow`), then
`PATH`. `makker plugins unset <program>` takes it out of the user config.

A flag or an environment variable for the same thing wins over this file, except
for the model, where `$MAKKER_MODEL` comes last. `approval_mode` is for the web
and terminal UIs; `makker run`, where nobody can answer, goes by
`--approval-mode` alone.

The file also holds each model's [settings](models.md#settings) and what you
turned off or allowed among the skills and MCP servers (`makker skills`,
`makker mcp`). In the terminal UI, `Ctrl+A` in the model selector saves the model
for all workspaces.

## API keys

Keys are read from the process environment, a `.env` in the workspace
folder, and the user-global `<state home>/.env`, in that order of
precedence. The global file is what the interactive key prompts write to,
with owner-only permissions. Recognized: `OPENAI_API_KEY`,
`AZURE_OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`,
`OPENROUTER_API_KEY`, and `<NAME>_API_KEY` for each
[model server you add](own-model-server.md). Only these are read from the
workspace `.env`; its other variables are left alone. The workspace is the
folder Makker was started in: a server reads that folder's `.env` once, not
the one of each project opened in the window. Ollama needs none. The agent's
shell commands, REPLs and jobs run without these variables, or any other
named like a credential (ending in `_KEY`, `_TOKEN`, `_SECRET`, `_PAT`,
`PASSWORD`, `PASSWD` or `PASSPHRASE`), so a command that prints its environment
cannot copy one into the session's trace or transcript.

You never have to edit that file by hand. `makker key` lists which provider
keys are set and where each comes from, and `makker key <provider>` (e.g.
`makker key openai`) prompts for a key and saves it; it needs no workspace or
Julia. In the terminal UI, `/key` and `/key <provider>` do the same. In the
web UI, a dialog asks for the key when the selected model has none, and
**Settings**, under **Models**, adds, replaces and removes keys at any time.

Because the process environment and a project `.env` take precedence over the
saved file, a key set there shadows the saved one. The status views say so,
so a stale shell variable can't silently override a key you just changed.

## Environment variables

| Variable | Meaning |
|---|---|
| `MAKKER_MODEL` | Default model when no flag or config sets one (useful in CI) |
| `MAKKER_JULIA_THREADS` | Compute threads for the Julia REPL: an integer, or `auto` for all logical cores. The `--threads` flag overrides it; without either, `julia_threads` in the user config counts, then the default, physical cores minus one. In a Slurm job or a container, the cores it was given count, not the machine's. Julia gets two interactive threads on top: one runs the session's code, one its live figures. With more than one thread, OpenBLAS is pinned to one thread in the session's REPLs and jobs (unless `OPENBLAS_NUM_THREADS` is set), so Julia's threads and BLAS's do not oversubscribe the machine; numpy built on OpenBLAS (the Linux and Windows wheels) then runs on one thread in the Python REPL too. Evaluations use the same default |
| `MAKKER_HYPRE_THREADS` | OpenMP threads for HYPRE's BoomerAMG, the pressure preconditioner JutulDarcy uses. Defaults to physical cores minus one, at most 4, since HYPRE gets slower with many threads |
| `OLLAMA_HOST` | Where Ollama answers. Overrides `ollama_host` in the user config (default `http://localhost:11434`) |
| `MAKKER_NO_XVFB` | Opt out of starting a virtual display on headless Linux (GLMakie, and so `plot_julia`, then cannot draw) |
| `MAKKER_SYSIMAGE` | Start from the folder's [system image](sysimage.md) when the workspace config says nothing (`1`/`true` to enable). The `--sysimage` / `--no-sysimage` flags override it |
| `MAKKER_JOBS` | Set to `0` to turn off [jobs](jobs.md) |
| `MAKKER_EVAL_WAIT` | Seconds a REPL call waits before it answers that the code is still running (default 120) |
| `MAKKER_SHELL_PYTHON` | Set to `allow` to let the shell run `python` and `pip` in a session that has a Python REPL before the project's Python environment is made |
| `MAKKER_MAX_LIVE_SESSIONS` | How many sessions the web server keeps open at once; beyond that it closes the oldest, which can be resumed. Overrides `max_live_sessions` in the user config (default 4) |
| `MAKKER_NO_OPEN` | Never open the web UI in a browser or artifacts in the OS default application (CI, tests) |
| `MAKKER_NO_UPDATE_CHECK` | Skip the once-a-day release check at launch |
| `MAKKER_REVIEW` | Developer tool: set to `1` to review each terminal UI or `makker run` session when it ends (see [session review](review.md)) |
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
    jobs/<n>/            # each job's record and output
    sysimage/            # the system image, if this folder has one (several GB)
  .mcp.json              # MCP servers that belong to the folder
  .agents/skills/        # skills that belong to the folder
  makker-output/
    sessions/<date>-<id>/
      artifacts/         # plots and reports the agent saved
```

In the state home (default `~/.local/share/makker/`, created owner-only):

```
config.toml              # user config
plugins/                 # your own plugin folders, for every project
plugin-data/<name>/      # a folder each plugin's MCP servers may write in
skills/                  # your own skills, for every project
mcp.json                 # your own MCP servers
mcp-auth/                # MCP sign-ins (owner-only)
trust.json               # what you agreed a folder may start or compile
providers.toml           # model servers you add (see own-model-server)
.env                     # saved API keys (owner-only)
server-token             # the web server's token (owner-only)
ollama-context.json      # context sizes measured for local Ollama models
workspaces/<hash>/
  memory/                # the workspace's agent-maintained memory
  sessions/<id>/
    trace.sqlite         # the session event log
    checkpoints.sqlite   # conversation state (resume, model switching)
    julia-startup.log    # the Julia REPL's start-up log, named in error messages
    python-startup.log   # the same for the Python REPL
    julia-figures/, python-figures/  # a REPL's figures, before they move to the session's output
julia/
  envs/base/             # the base Julia packages, prepared once per machine
  envs/<plugin>/         # a plugin's Julia packages with the base, prepared once
  runtime/<package>/     # Makker's own Julia packages, at one place
  dist/                  # Makker's own Julia, if `makker setup` fetched one
eval-logs/               # Inspect logs from makker eval
```

`workspaces/<hash>` is named by a hash of the workspace path, so the same
folder always maps to the same memory and session history.
