# How it works

Makker is a Python program around live code sessions. A session is one
folder, one agent and what it works in: a Python REPL, a Julia REPL where
the machine has Julia, the shell, the file tools and [jobs](jobs.md). Everything it does is written to
one trace.

What a session knows about a field comes from its [plugins](plugins.md). A
plugin is a folder of guides, with what it needs: packages, programs, MCP
servers. The agent itself is the same in every folder.

![Makker architecture](assets/architecture-light.svg#only-light)
![Makker architecture](assets/architecture-dark.svg#only-dark)

## Interfaces

`makker` serves the web UI (`makker web` is the same), `makker tui` is the
terminal UI, `makker run "<prompt>"` runs one turn without a UI, for scripts
and CI, and `makker mcp serve` gives a session's tools to another agent over
MCP ([Makker in another agent](mcp.md)). The other commands set things up and
read what sessions left: `setup`, `key`, `plugins`, `skills`, `mcp`, `doctor`,
`sysimage`, `upgrade`, `transcript`, `sessions`, `jobs`, `review`, `eval`.

Every interface starts a session the same way. `SessionHost.start`
(`session_host.py`) makes the session (its REPLs, trace, checkpoints, plugins
and agent), and `drive_turn` runs each turn through `TurnRunner`
(`agent/turns.py`), which reads the agent's event stream, passes output and
approval requests to the interface, and writes the trace. The interfaces only
show what it hands them. The web UI's protocol is described in
[the server interface](server-interface.md), a turn in [turns](turns.md).

## The agent

`build_agent` (`agent/builder.py`) builds a
[deepagents](https://github.com/langchain-ai/deepagents) agent around the
session. The loop itself (planning, tool calls, streaming) is deepagents on
LangGraph. Makker does not keep a loop of its own: its code goes into what is
around the loop (the REPLs, the plugins, the trace and the interfaces).

The context is what the model is given besides the conversation. Its system
prompt (`agent/prompts.py`) is one text for every session, made of sections:
the REPLs the session has, the ground rules, the interface, then one section
of the same form for each plugin (what it is, where its packages are, its
hints and what it needs). The list of skills (names and descriptions) and the
folder's `MEMORY.md` come with it; a skill's body and a memory note are read
when the agent needs them. Skills come with Makker, with plugins, and from
your own folders ([skills](skills.md)). Rules that must always hold go in the prompt, not in a skill (see
[improving the agent](improving-the-agent.md)).

### Tools

- `run_julia` and `run_python` run code in the session's REPLs and stream the
  output. `reset_julia` and `reset_python` start one again, on the same
  environment or another.
- `plot_julia` makes a figure and saves a picture of it; `recapture_julia_plot` and
  `close_julia_plots` look after the live figures. The agent works a figure's
  sliders, menus and 3D camera from `run_julia`.
- `show` puts a picture, a film or an HTML page any program wrote in front of
  the user ([pictures and views](pictures.md)).
- `start_job`, `wait_job`, `list_jobs` and `stop_job` run a command, or a long
  REPL call, as a [job](jobs.md).
- `add_plugin` and `remove_plugin` change the session's plugins.
- `record_attempt` keeps one step of a parameter study (why, the numbers, a
  plot), and `write_report` makes a report from them.
- `remember` adds a note to the folder's memory.
- `task` hands a task to a [subagent](subagents.md), which has the same tools,
  REPLs of its own, and answers with a report.
- An MCP server's tools come in as they are ([MCP servers](mcp-servers.md)).

The file tools (`ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`,
`grep`) and the shell (`execute`) are deepagents', on a backend that works on
real paths: a relative path is in the project folder, an absolute path is
itself, the same file the shell and the REPLs see. Writes into installed
Julia package source are refused, so the agent can read a package without
changing it. The shell finds the programs in the project's Python environment,
as a job does. It does not start a plain `julia`, or, before that environment is
made, a bare `python` or `pip` where the session has a Python REPL: code runs in
the session's REPLs, and a long run goes to a job. Tools that change files or
start processes ask first, unless the approval mode says otherwise
([approval](approval.md)).

## Plugins

Everything about a simulator or a program is in its plugin's folder:

- `plugin.toml`: name, description, the hints for the prompt, starter prompts,
  the programs it needs, its Python packages, and under `[julia]` what a
  session loads.
- `skills/`: the guides, as `SKILL.md` files.
- `julia_env/`: the Julia packages, where the plugin has any, with a warm-up
  package that compiles a first solve and plot ahead of time.
- `mcp.json`: MCP servers the plugin brings.

Makker comes with JutulDarcy, BattMo, Fimbul and Mocca (Julia packages), OPM
Flow (a program and its guides), `reservoir`, which brings JutulDarcy and OPM
Flow with guides for the field, and `ert`, which brings OPM Flow with guides
for history matching. A folder written for another agent (the
Agent Plugins layout, or Claude Code's) is read as it is. A plugin can also be
made in Python (`Plugin` in `plugins/base.py`) and handed to
`SessionHost.start`, or published by an installed package under the
`makker.plugins` entry point. [Making a plugin](adding-a-simulator.md) goes
through one.

A plugin is found by name, the last place winning: shipped with Makker,
published by an installed package, the user's `plugins/` in Makker's data
folder, and the project's `.makker/plugins/`. A list entry can also be a
folder's path. A project's list is in `.makker/config.toml`, and a session
keeps its own copy, which the agent and the user can change while it runs.
No plugin on the list is set apart: each adds its guides, tools and packages
to the session, and the order only decides which keeps the project's Julia
environment when two sets of packages do not fit together.

## The REPLs

Each REPL is a process of its own, run by `kernel/`: `julia server.jl` and
`python server.py`, each talking to Makker over one local socket in the same
frames. Output arrives as it is written, including output from C and Fortran
libraries. An interrupt stops the running code and keeps the variables; where
it cannot, the process is started again and the agent is told. Each REPL
starts at its first call, so a session that runs no Julia starts no Julia,
unless a plugin brings Julia packages, in which case Julia starts behind the
session at once. [The REPL kernels](julia-kernel.md) has the protocol.

The Python REPL runs in the project's `.makker/python-env`. Figures made with
matplotlib reach the user as pictures without a call to `show`.

## The project's Julia environment

Makker runs its own Julia once `makker setup` has fetched it (where there is
no Julia 1.10 or newer), else the one on PATH (`julia/requirements.py`). Its
own comes first even when another is installed later, so a project keeps the
Julia its environment was made with.

Every project's Julia environment is made the same way (`julia/prepared.py`):

- The base packages (`julia/base_env/Project.toml`: the Makie backends and a
  few for data and numerics) are resolved and compiled once per machine, in
  Makker's data folder (`julia/envs/base/`), by `makker setup` or the first
  Julia call. Their versions fit beside the shipped simulators', so that none has
  Makie compiled again.
- Each plugin with Julia packages has a prepared environment of its own beside
  it (`julia/envs/<name>/`): the base and the plugin's packages resolved
  together, by `makker setup --with <name>` or at first use.
- A project's environment, `.makker/julia-env/`, is a copy of the prepared
  environment of the first plugin with Julia packages (else of the base). It
  names the same versions, so Julia uses the compiled code as it is and a new
  folder starts in seconds. The other plugins' packages are added to it where
  they fit. What the project adds with `Pkg.add` changes its copy only.
- A plugin whose packages do not fit gets an environment of its own,
  `.makker/julia-envs/<name>/`. Its guides are in the session all the same,
  and the agent works in it with `reset_julia(environment="<name>")`.
- The shared `Makker` package (figure capture, a figure's controls, the
  ensemble runner) and each warm-up package lie once on the machine
  (`julia/runtime/`), named by path from every environment, so they compile
  once.

The plot backends for the terminal (GLMakie, CairoMakie) and the browser
(WGLMakie, Bonito) are ordinary packages of that one environment. One
environment means one resolve, so the plugins' packages and the plotting
stack always load at versions compiled together.

A plugin added while the session runs gets its packages in a copy of the
environment, which replaces it only where the running Julia can go on in it;
otherwise the agent is told, and can restart Julia to take it. A checkout set
for a plugin (`[plugin.<name>] source_path`) is developed into the
environment once the user agrees (`makker plugins trust <name>`).

## Memory, trace and models

Memory belongs to the folder (`agent/memory.py`). Only the index, `MEMORY.md`,
is in the prompt; each note is a file the agent reads when it needs it
([memory](memory.md)).

Every session writes a trace (`trace.sqlite` in its folder in Makker's data
folder): messages, reasoning, every tool call with its arguments and result,
token use, pictures, attempts and approvals. The recorder is middleware, so it
sees what the model sees. Transcripts, reports, [review](review.md) and
[evaluation](evaluation.md) all read the trace, not the model's last message.
The conversation itself, for resuming and switching models, is kept apart in
`checkpoints.sqlite` ([the trace database](trace.md)).

A model is a `provider:model` id, taken from `--model`, the project's config,
the user's config, `$MAKKER_MODEL`, or the default, in that order. The web
UI's model menu and the terminal UI's `/model` change it during a session, and
the conversation carries over. Keys are kept
in one `.env` in Makker's data folder, never in config files
([models](models.md)).
