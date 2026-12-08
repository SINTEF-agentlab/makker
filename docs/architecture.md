# Architecture

Makker is a Python harness around persistent code sessions. The Python side
runs the agent loop, the tools, and all bookkeeping. A session is the agent
with what it works in: a Julia REPL (where the machine has Julia), a Python
REPL, the shell, the file tools, and [jobs](jobs.md). One session means one
workspace, one trace.

A project is a folder and its list of [plugins](plugins.md). Every plugin on
the list is a layer of the agent: its skills, prompt text, tools and what it
needs. Each REPL and its environment is made at its first call; where a
plugin on the list brings Julia packages, Julia starts behind the session at
once, and the session does not wait for it. Any folder starts a session, with
or without a config.

![Makker architecture](assets/architecture-light.svg#only-light)
![Makker architecture](assets/architecture-dark.svg#only-dark)

<p class="ja-legend">
  <span class="ja-dot" style="background:#2563eb"></span> Python
  <span class="ja-dot" style="background:#7c3aed"></span> Julia
  <span class="ja-dot" style="background:#b45309"></span> on-disk state
  <span class="ja-dot" style="background:#047857"></span> simulator data
  <span class="ja-dot" style="background:#475569"></span> external
</p>

## Interfaces

With no command, `makker` serves the web UI over an HTTP + WebSocket
server (`web` names it explicitly), `tui` is the Textual terminal UI, and
`run "<prompt>"` runs one headless turn, which is what scripts, CI, and the
bench use. Subcommands handle the rest: `setup`
makes the machine ready, `doctor` diagnoses a broken setup, `transcript` renders
a past session, `eval` runs bench suites. The CLI entry points live in
`src/makker/interfaces/cli/`, the terminal UI in `interfaces/tui/`, and the
server plus its bundled web app in `interfaces/server/` (its protocol has its
own page: [the server interface](server-interface.md)).

Every interface funnels into the same place: `SessionHost.start`
(`session_host.py`) stands up the session (its REPLs, trace, checkpointer,
plugins, agent build) for a named surface, and
`host.drive_turn` runs each turn through `TurnRunner` (`agent/turns.py`) plus
the shared approval-policy loop and end-of-turn duties. The TurnRunner consumes
the agent's event stream, surfaces streaming output and approval interrupts,
and writes the trace events that make a session reconstructable. The turn
lifecycle has its own page: [turns](turns.md).

## Session and agent core

A `Session` (`session.py`) is the unit of one invocation: a session id, a
state directory, the trace log, and handles to its Julia and Python REPLs and
its jobs. A
`SessionHost` wraps it with everything needed to take a turn (the agent, the
turn runner, the approval policy, rebuild-in-place for `/model`, compaction,
titling), so front ends stay presentation-only.

`build_agent` (`agent/builder.py`) assembles a
[deepagents](https://github.com/langchain-ai/deepagents) agent around the
session: the system prompt, the custom tools, the filesystem, the model, and
any plugin layers (see "Composition and extension seams"). The agent loop
itself (planning, tool dispatch, streaming) is
deepagents/langgraph: Makker deliberately does not own a loop. Generic
agent machinery is built and improved elsewhere at a pace not worth
competing with. The value of this project is the scientific harness around
the loop and the specialization for the simulators, so that is where the
code goes.

The system prompt (`agent/prompts.py`) is one text for every session,
assembled from sections, each there when what it speaks of is: the REPLs the
session has, the ground rules, the interface, and one section of the same
form for each of its plugins (what it is, where its Julia packages are, its
hints and its needs). Two things ride along with it: the index of available skills
(names and descriptions only) and the workspace memory index `MEMORY.md`.
Always-on behavior rules belong here, not in skill bodies, because skills are
read on demand (see [improving the agent](improving-the-agent.md)).

Custom tools (`agent/tools.py`, `agent/plot_julia.py`, `agent/show.py`,
`agent/memory.py`):

- `run_julia` runs code in the persistent Julia kernel and streams output;
  `run_python` does the same in the Python REPL.
- `plot_julia` builds a figure, saves a PNG artifact, and records it in the
  trace. `recapture_plot` and `close_plots` manage live figure windows. The
  agent works a shown figure's sliders, menus, buttons and 3D camera from
  `run_julia`, with the Julia runtime's `figure_controls`, `set_figure_control!`
  and `set_figure_view!`.
- `show` shows the user a picture, a film or an HTML page that any program
  wrote to a file
  (see [Pictures and views](pictures.md)).
- `reset_julia` restarts the kernel process when the REPL state is wedged, or
  starts it on another environment (`environment=`: a plugin's own, or any
  folder); `reset_python` does the same for Python.
- `add_plugin` and `remove_plugin` change the session's plugins, and
  `start_job` runs a command as a [job](jobs.md).
- `record_attempt` logs one step of a parameter investigation (id, rationale,
  metrics, plot) so calibration runs form an auditable tree.
- `write_report` renders an investigation report from those attempts.
- `remember` appends a note to workspace memory.

Standard deepagents tools (`read_file`, `write_file`, `edit_file`, `glob`,
`grep`, `ls`, `execute`) operate on a real-path filesystem backend rooted at
the workspace: a relative path resolves against it and an absolute path as
itself, the same file the shell and the Julia REPL see. Skills, memory,
installed package source (each at its `pkgdir`), and folders added with
`--add-dir` are all read and written at their real paths through this one
backend; writes into the shared Julia depot (installed package source) are
refused so the agent can study a package without corrupting it. Side-effecting
tools go through the approval middleware (`ask`, `workspace`, or `auto` mode).

## Composition and extension seams

The agent for a session is *composed from layers* rather than hard-coded, so a
plugin, a front end, or a host application can add to it without editing the
core. `build_agent` assembles:

1. **Base** — the tools of the session's REPLs (`run_julia`, `plot_julia`,
   `run_python`), memory and reports, and
   the shared skill directory (the package's `skills/`).
2. **Surface** — the front end driving the session (`tui`, `web`, `cli`). It
   selects which plugins apply and tunes a few surface-specific tools and
   prompt fragments (e.g. the web surface's interactive plotting).
3. **Plugins** — zero or more `Plugin` objects (`plugins/base.py`),
   the single unit of "extra behavior." Each can contribute tools, skill
   directories, subagents, and `hints` for its section of the prompt,
   optionally restricted to a surface. `build_agent` takes a list of them and,
   for the active surface, collects their contributions (`select_for_surface`,
   then `collect_tools` / `collect_skill_dirs` / `collect_subagents`, and a
   prompt section each) and merges them with the base layer.

Plugins reach a session four ways: as a folder the project's list names (see
"Plugins are data"), passed in directly, discovered from
installed packages' `makker.plugins` entry points (`discover_plugins`),
or built from a host application's declarative HTTP tool specs
(`http_tool_plugin`, which lets an app in any language expose its routines as
tools over HTTP).

A plugin folder is found by name (`plugins/folder.py`), lowest precedence
first: shipped with Makker (`plugins/bundled/`), shipped by an installed Python
package that publishes the folder's path under the `makker.plugins` entry
point, the user's `plugins/` in Makker's data folder, and the project's
`.makker/plugins/`. A later one overrides an earlier one of the same name, and
an entry of the project's list can also be a folder's path. No plugin of the
list is set apart: the project's Julia environment is made with the Julia
packages of each (`plugins/environments.py` finds the plugins that have
them), and the order only decides which keeps that environment when two do
not fit together. A broken entry point warns and is skipped, and a list entry
that names nothing is reported as a problem, never fatal.

These are the extension points, and they are deliberately additive: new behavior
is a plugin folder a list names, or a `Plugin` in the list `build_agent`
composes (or one discovered alongside `discover_plugins`).
The agent loop, the server, and the kernel stay put.

## The Julia kernel

`kernel/` is a standalone package (stdlib-only on the Julia side) that
supervises one Julia process per session. Python launches
`julia server.jl <port>` and connects one loopback TCP socket. Everything
travels over that socket as length-prefixed frames:

```
Julia -> Python   RDY <token>            handshake
                  OUT <stream> <n>       live stdout/stderr bytes
                  RES <id> <status> <n>  one result per eval
Python -> Julia   EXE <id> <n>           code to evaluate
                  INT <id> 0             interrupt eval <id>, if it is running
```

The server redirects file descriptors 1 and 2 into in-process pipes, so
output from C and Fortran libraries is captured, not just Julia prints. Pump
tasks forward those bytes as `OUT` frames, and a drain marker guarantees all
of an eval's output is on the wire before its `RES` frame. TCP ordering does
the rest, and the Python side is one reader task and one pending future
(`kernel/connection.py`).

Interrupts are cooperative: Julia raises an `InterruptException` in the eval,
so a stuck simulation cancels without losing the session. A cancel first sends
an `INT` frame, which the server turns into that exception for an eval that is
waiting, and SIGINT a second later for one that is still computing (the signal
alone can land in another task while the eval waits). The kernel is launched
with an interactive thread (`--threads N,1`) so the eval loop and the output
pumps never share one. If a cancelled eval cannot be recovered within a
timeout, the supervisor restarts the process and says so.

Reset is cheap by design: Julia cannot unload code, so `reset_julia` always
starts a fresh process and relies on precompile caches to make that fast (see
warm packages below). Any restart, a reset or a cancel's recovery, runs the
session's warm-up again on the fresh process, so the session comes back as it
started rather than as a bare Julia. The protocol and its design constraints
are covered in [the Julia kernel](julia-kernel.md).

## Plugins are data

Everything specific to a simulator or a program lives in one plugin folder.
The ones Makker ships are under `plugins/bundled/` (see
[adding a simulator](adding-a-simulator.md)):

- `plugin.toml` declares the metadata: name, title, description, hints,
  starter prompts, and under `[julia]` the packages to import and the warm
  package.
- `julia_env/Project.toml` lists the plugin's Julia packages, resolved and
  compiled once per machine with the base packages; a project's environment
  is a copy of that. No `Manifest.toml` is committed, so envs resolve at
  instantiate time.
- `julia_env/Makker<Sim>/` is the warm package. Its precompile workload
  bakes the simulator's solve and plot paths into Julia's cache, which is why
  a first solve takes seconds rather than minutes. It is an optimisation only:
  when Julia cannot precompile it, the env records that (`.makker-warm-failed`)
  and sessions load without it until Julia or the packages change.
- `skills/` holds the plugin's skill markdown.

A plugin needs no `julia_env/`: `opm` has the skills for a program, OPM Flow,
and `reservoir` brings `jutuldarcy` and `opm` and has skills of its own.

The shared `Makker` Julia package (`julia_runtime/`) lies once on the machine,
named by every environment, and carries the runtime helpers, including the
ensemble runner and a figure's controls (`controls.jl`): it finds the sliders,
menus, toggles and buttons in any Makie figure's layout, with the text beside
each, so that code can set them where a hand would use the mouse.

A project has one Julia environment that the REPL starts on, shared by every
interface, and every plugin's packages go into it where they fit. The
plotting backends for both the terminal (GLMakie, CairoMakie) and the web
(WGLMakie, Bonito) are ordinary deps of that one env, so a single `Pkg`
resolve satisfies the plugins' constraints and the plotting stack's at the
same time. Splitting the web backends into a second environment stacked via
`JULIA_LOAD_PATH` does not work: Julia resolves each environment on its own, so
the second one pins whatever versions of Makie and HTTP were newest when it was
built, and at load time whichever environment comes first in the path wins for
every package both provide. The packages on the losing side then run against
versions they were never compiled against. Plugin dependencies land in the
same env for the same reason (see
[extending for your application](extending-for-your-application.md)).

Adding a simulator adds such a folder, which is found by its name. No agent
code changes.

## The project's Julia environment

Which `julia` runs is decided in one place (`julia/requirements.py`): the one
on PATH when it is 1.10 or newer, else Makker's own, which `makker setup`
fetches into the data folder (`julia/fetch.py`, `julia/dist/julia-<version>/`).
A process that uses Makker's own puts its `bin` first on its own PATH, so the
kernel, a job and whatever the agent starts find the same one.

Every project's Julia environment is made one way, whatever its plugins
(`julia/prepared.py`, `project_env`):

- The *base* is a list of packages (`julia/base_env/Project.toml`: the Makie
  backends and a few packages for data and numerics) that is resolved and
  compiled once per machine, by `makker setup` or by the first Julia call. It
  lies in Makker's data folder, `julia/envs/base/`. No session runs in it.
- The shared `Makker` package lies once beside it, `julia/runtime/Makker/`,
  and the base names it by that path. Julia compiles a package again for each
  place it lies in, so one place means one compile for every project.
- A project's environment, `.makker/julia-env/`, starts as a copy of the
  base's `Project.toml` and `Manifest.toml`. It names the same versions, so
  Julia loads the compiled code in its depot as it is: the first Julia call in
  a new folder starts in seconds. What the project adds with `Pkg.add` changes
  its own copy alone. When what it is a copy of is prepared again, a copy the
  project added nothing to is copied again; one it added to is kept, and
  Makker's own packages in it are brought up to date.
- Every environment whose versions differ has caches of its own in the depot,
  and Julia keeps ten of a package's caches unless told otherwise, dropping
  the one used longest ago. Every Julia Makker starts is told 30
  (`JULIA_MAX_NUM_PRECOMPILE_FILES`, unless it is set already), so a machine
  with many projects and plugins does not compile again on a session's start
  what another environment's caches pushed out.

The REPL itself is made at its first call (`julia/repl.py`): a session that
runs no Julia makes no environment and starts no process, unless a plugin on
the list brings Julia packages, in which case it is begun behind the session
at once. A folder with a `Project.toml` of its own is used as it is.

### Plugins with Julia packages

Each plugin on the list that brings Julia packages (a `julia_env/`) adds them
to that same environment:

- Such a plugin has a prepared environment of its own on the machine,
  `julia/envs/<name>/`: the base and the plugin's list resolved together,
  made by `makker setup --with <name>` or when the plugin is first used.
  `Pkg.add` does the resolving, so the base's versions stay where the
  plugin's fit beside them and move where they do not. Where the two lists do
  not resolve at all, the plugin's own list is prepared alone and the base
  packages it lacks are named to the session.
- Its warm-up package lies once on the machine too,
  `julia/runtime/Makker<Sim>/`, and is named by that path.
- A new project's environment is a copy of the prepared environment of the
  first plugin on the list with Julia packages (else of the base), which
  compiles nothing. Each other plugin's packages are added to it, its
  versions kept where they fit.
- A plugin whose packages do not fit gets an environment of its own,
  `.makker/julia-envs/<name>/`, a copy of its prepared one, and stays apart at
  later starts (deleting the folder puts it back in line). Its guides are in
  the session all the same, and the agent works in it with
  `reset_julia(environment="<name>")` or a job with `julia --project=<folder>`.
  Only Pkg's word that no versions fit sets a plugin apart, or prepares its
  list alone. A step that fails for another reason (a download that times
  out, a Julia that was stopped) is an error where a plugin is prepared or
  added. Where a session starts, Julia starts on the rest and says so, and
  the next start tries again.
- Added while the session runs (`add_plugin`), the plugin's packages go into
  the project's environment in a folder beside it, which takes its place only
  when the session's Julia can go on in it. A running Julia is asked what it
  has loaded; when one of those packages has another version in the new
  environment, what it loads next would be compiled against the wrong one.
  The change is then refused, and made with a restart of Julia when the agent
  asks for that (`add_plugin(..., restart=True)`). It is also refused where
  the project's environment was changed while the folder was made (another
  session added a package): adding the plugin again takes that along.
- A checkout the config names (`[plugin.<name>] source_path`) is developed
  into the environment at the next session, with its own bounds, once the user
  agreed to it (`makker plugins trust <name>`, kept in `trust.json` with the
  checkout's path).

### Other environments

`reset_julia(environment=...)` starts the REPL again on another environment:
`"project"`, the name of a plugin with one of its own, or a folder. A folder
Makker did not make gets the project's environment behind it on
`JULIA_LOAD_PATH`, so Makker's figure capture, the plot backends and the
plugins' packages load from there where the folder has none of its own; the
folder stays the active project. `reset_python(environment=...)` starts Python
on a virtual or Conda environment, or an interpreter. A job runs `julia` on
the project's environment unless its command names another with
`--project`.

## Memory

Memory is per workspace and maintained by the agent itself
(`agent/memory.py`). Only the index file `MEMORY.md` is loaded into the
prompt. Each fact is a sibling markdown file the agent reads on demand and
edits with the normal file tools. `--ephemeral-memory` swaps in a throwaway
directory, which the bench uses so runs cannot learn from each other.

## Trace, transcripts, artifacts

Every session appends events to `trace.sqlite` in the session state
directory: user and assistant messages, reasoning, every tool call with
arguments and result, token usage per model turn, plot artifacts,
investigation attempts, and approval round-trips. The recorder is a
middleware (`trace/recorder.py`), so it sees the same stream the model does.

The trace is the source of truth. Transcripts (HTML or markdown, via
`makker transcript`) are renderings of it, and bench scorers grade
against it rather than trusting the model's final text. Conversation state
for resuming and model switching lives separately in `checkpoints.sqlite`
(langgraph's checkpointer). The event schema is documented in
[the trace database](trace.md).

## Models

Model ids are opaque `provider:model` strings resolved by precedence:
`--model` flag, workspace config, user config, `$MAKKER_MODEL`, default.
`/model` in the TUI opens a selector that can also pull Ollama models and
collect missing API keys. Keys live in a user-global `.env`
(`credentials.py`), never in config files. Switching models mid-session
rebuilds the agent on the same checkpointer, so the conversation carries
over.

## Evaluation

makker-bench drives this whole stack, unchanged, through Inspect AI: a solver
builds a real session per sample and scorers read the resulting trace. See
[evaluation](evaluation.md).
