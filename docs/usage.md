# Installation and usage

## Installation

One line installs Makker and makes the machine ready. On macOS and Linux:

```sh
curl -LsSf https://sintef-agentlab.github.io/makker/install.sh | sh
```

On Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://sintef-agentlab.github.io/makker/install.ps1 | iex"
```

It does three things:

1. Installs [uv](https://docs.astral.sh/uv/) when the machine has none. uv
   brings the Python Makker runs on and manages the install.
2. Installs Makker with it (`uv tool install makker`), which puts a `makker`
   command on PATH that runs from any folder.
3. Runs [`makker setup`](cli.md#makker-setup), which finds Julia or fetches
   one for Makker's own use, compiles Julia's base packages (a few minutes),
   and from a terminal asks which plugins' Julia packages to prepare and for
   the key of a model provider. It asks before it builds, so the minutes after need no
   one.

Nothing needs administrator rights. Outside Makker's own data folder and
Julia's and uv's package stores, the only change is uv's: `~/.local/bin` on
PATH.

The setup's options go on the same line, for an install that asks nothing:

```sh
curl -LsSf https://sintef-agentlab.github.io/makker/install.sh | sh -s -- --yes --with jutuldarcy
```

`--yes` asks nothing, `--with <plugin>` prepares a plugin's Julia packages too,
and `--no-julia` leaves Julia out: nothing is fetched or compiled, sessions
work in Python, and a later `makker setup` brings Julia.

By hand, the same is two commands, with
[uv](https://docs.astral.sh/uv/getting-started/installation/) on PATH:

```sh
uv tool install --python 3.14 makker
makker setup
```

The `--python` keeps uv from choosing a newer Python than every package Makker
uses has ready-made wheels for; on one it would need a compiler.

Julia 1.10 or newer is used when it is on PATH (for instance from
[juliaup](https://github.com/JuliaLang/juliaup)). On headless Linux, GLMakie
figures also need `xvfb`; the setup says so when it is missing.

`makker upgrade` keeps it current (see [Upgrading](#upgrading)).

API keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`) can go in
your environment or a `.env`, but you don't have to manage that file: run
`makker key <provider>` to set or replace a key (or just `makker
key` to see what's set), and the web UI and TUI prompt for a missing key on
their own. Local models through [Ollama](https://ollama.com) need no key.
`makker doctor` verifies the whole setup and prints a fix per finding.

[The desktop app](desktop.md) has the web UI in a window of its own.

Prefer a clone for working on Makker itself? See
[development](development.md), where you run commands as `uv run makker`.

## Workspaces

`makker` runs in the directory you invoke it from. That directory is the
workspace: the agent reads and writes files there, and the project's Julia
and Python environments live inside it, in `.makker/julia-env/` and
`.makker/python-env/`. Start it from a project folder. A
folder needs no step before a session; give it a plugin, then start the
agent there:

```sh
mkdir my-reservoir-study && cd my-reservoir-study
makker plugins add jutuldarcy
makker                         # the web UI, at http://127.0.0.1:8742
```

A plugin's Julia packages are compiled once per machine, terminal and web
plotting included, which takes a few minutes. `makker setup --with jutuldarcy`
does it ahead. Where it was not run, the first session that uses the plugin
opens at once and compiles them behind it: Julia calls made meanwhile wait and
say so. The folder's environment is then a copy of what the machine has, made
in seconds, and packages added to it stay the folder's own. If Julia cannot
prepare the fast start-up on your machine, Makker says so and works as usual,
but the first solve and the first plot of a session are slower. Updating Julia
may fix it.

For a new environment, delete the folder's `.makker/julia-env`: the next
session makes it anew. To work on a checkout of a plugin's package itself, name
it in the folder's `.makker/config.toml` and agree to it with
`makker plugins trust jutuldarcy`; the next session develops the checkout into
the folder's environment (`Pkg.develop`):

```toml
[plugin.jutuldarcy]
source_path = "/path/to/JutulDarcy.jl"
```

Compiling a checkout runs its code, and a config can come with a cloned
project, so a checkout nobody agreed to is left out, and the session says so.

A config an older version wrote, with `[simulator.jutuldarcy]`, is still read.

A folder does not need a plugin, or any setup. Every session has a Python
REPL, a Julia REPL when the machine has Julia, the shell, the file tools and
[jobs](jobs.md), and what the folder's [plugins](plugins.md) bring. Nothing is
installed at the start. Each REPL's environment is made at its
first call: the Python one with numpy, scipy, matplotlib and pandas, the Julia
one with Makie for figures and a few packages for data and numerics, and the
packages of the plugins that bring Julia packages. Where a plugin does, Julia
starts behind the session at once, and the session does not wait for it (in a
chat opened again in the browser, once you begin to write). A
session that makes no file leaves none in the folder.

```sh
makker                      # a session, in any folder
makker plugins add opm      # or first add a plugin, here OPM Flow
makker setup                # once per machine: fetch Julia if there is none, compile its packages ahead
makker setup --with jutuldarcy   # and a plugin's Julia packages, so that adding it takes seconds
```

Without `makker setup`, the first Julia call on the machine compiles those
packages, which takes a few minutes. After that, the first Julia call in a new
folder takes seconds: its environment, `.makker/julia-env/`, is a copy of what
was prepared, and what you or the agent add to it stays in that folder.

What a session installs stays with the project. Julia packages go into its
Julia environment and Python packages into `.makker/python-env/`. A package
whose build script installs Python packages "for the user"
(`pip install --user`) gets `.makker/python-user/` in the project for that,
not your home folder, unless the project has a `Project.toml` of its own or
you have set `PYTHONUSERBASE` yourself. Shell commands run in your own
environment, unchanged.

The home folder is the exception: a terminal opens there, and a session there
would have all your files as its workspace. Start Makker in a folder of its
own, or name one with `--workspace`. The web UI started in the home folder
opens the project you used last, or asks which folder to open.

A checkout named with `source_path` is one the agent can read and edit at its
real path (it is writable, unlike a registry install in the shared depot). Its
own `[compat]` then decides the package and the packages it depends on, so a
checkout ahead of the registry can use a newer Jutul (see
[trying a new simulator version](adding-a-simulator.md#trying-a-new-simulator-version)).
A folder with a `Project.toml` of its own is used as it is. When the folder
lists no plugin, one whose package that `Project.toml` uses (JutulDarcy, say)
is found from it, and the session starts with that plugin.

A project's Julia environment is made from the Julia packages of every plugin
on its list. Every plugin is a layer of the session, and the order of the list
only decides which keeps the project's environment when two plugins' packages
do not fit together. The later one then gets an environment of its own,
`.makker/julia-envs/<name>`, and its guides are in the session all the same.
The agent starts the Julia REPL on it with `reset_julia(environment="<name>")`,
or runs it in a job with `julia --project=<folder>`. `reset_julia` also takes
any folder with a Julia project: one Makker did not make gets the project's
environment stacked behind it, so Makker's figure helpers and the plugins'
packages still load. `reset_python` takes the folder of a virtual or Conda
environment, or an interpreter. Packages added to the environment in a
session are kept.

## Upgrading

Makker is actively developed, so keep it current:

```sh
makker upgrade          # upgrade makker, then the Julia packages it works with
makker upgrade --check  # just report what's installed, what's latest, and the packages
```

`upgrade` does the right thing for how you installed: a tool install runs
`uv tool upgrade makker`; a dev checkout is told to pull, sync and
build the web UI again.
Then it prepares again the Julia packages this machine has prepared, when the
new Makker ships others, so the first session after the update starts without
that wait. A folder's environment follows at its next session, in seconds.
Run in a folder whose environment is behind, it also makes that one again
now (`--env-only` does just these parts).
On Windows the running executable can't replace itself, so the upgrade runs in
a new console window and Makker exits to release the file; reopen it when
that window finishes.
At launch, Makker also prints a one-line notice when a newer version is
available (a background check, cached for a day; it never delays startup), and
the web UI shows Makker's version at the foot of the sidebar (a plugin's
package version is in the Plugins dialog). Turn the check off in the web UI's
**Settings** or with `MAKKER_NO_UPDATE_CHECK=1`.

The web UI can do the same update without a terminal. When a release is out,
the foot of the sidebar says so; click it to update. Makker upgrades
itself, updates the folder's Julia environment, restarts, and the page reloads
into the new version. Open chats are closed for it (their conversations are
kept), and it waits while a session is starting, working or has
[jobs](jobs.md) that still run. It only does this
when Makker runs on your own computer and was installed with `uv tool
install`. On Windows, where a running program can't replace its own files,
Makker closes and the update runs in a new console window. Makker
then keeps running in that window (Ctrl+C there stops it). In the desktop app the
update has no window, and the app starts Makker again. The output is also saved in `~/.local/share/makker/update/update.log`. If an
update fails, the page shows its output, also after it reloads into the
restarted Makker. A Julia environment that is behind the new version
gets an "Update environment" link in the same place, on every system.

A folder's environment is a copy of what the machine prepared. After an
upgrade, its next session copies it again from the renewed packages, unless
the project added packages to it. Then it is kept as it is, with what the
project added, the versions it has and its `LocalPreferences.toml`, and only
Makker's own packages in it are brought up to date, with the rest resolved
around them. Where what the project added does not fit beside them, the
session is told why, and the next one tries again. A checkout named with
`source_path` stays developed in. To do it ahead:

```sh
makker upgrade --env-only        # now, keeping packages added to the env
```

Or delete the folder's `.makker/julia-env` for a new one.

If the folder starts from a [system image](sysimage.md), the update also has to
rebuild it (about 20 minutes); from a terminal you can choose to stop using an
image instead.

## Adding folders

Add folders outside the workspace so the agent can use them with the same
file tools:

```sh
makker --add-dir ../shared-data --add-dir ~/datasets/spe10
```

`makker tui` takes the same flag. During a session, `/add-dir <path>`
adds one immediately, in the web UI and the TUI; in the TUI, `/add-dir` alone
lists the folders added so far. The agent uses each at its real absolute path in
every tool: the file tools, the REPLs and the shell. Added folders last
for the session and are not written to config.

## Interfaces

With no command, `makker` starts the web UI (`makker web` is the
same). The terminal UI and headless runs have their own commands:

```sh
makker                  # web UI: chat with interactive plots and pages
makker tui              # terminal UI
makker run "<prompt>"   # one headless turn, then exit
```

All three are the same agent and session core, so a session started in one
resumes in another. The web UI is covered in [the web UI](web-ui.md) and
[the server interface](server-interface.md); the terminal UI and headless runs
are below.

## The TUI

```sh
makker tui
```

The agent's work between two things it says folds into one line, such as "Read
4 files, ran Julia", marked when a step failed. Click the line for the steps, and
a step for its code, diff and output. A plot or page gets a line of its own
that opens the file. While the agent works, the line above the prompt says what
it is doing and for how long, with the last lines a long step prints, and its
plan shows above that.

A plot with controls of its own, such as a simulator's 3D viewer, is yours to
work with the mouse, and the agent's too: ask it to go to a step, colour by
another field or look from above, and the plot you have open follows.

| Command | Effect |
|---|---|
| `/model` | Open the model selector (or `/model <provider:model>`) |
| `/key` | Show provider key status (or `/key <provider>` to set or replace one) |
| `/approval-mode` | Set approval policy: `ask`, `workspace`, `auto` |
| `/add-dir <path>` | Add an extra folder |
| `/plugins` | List the session's [plugins](plugins.md) (`/plugins add <name>`, `/plugins remove <name>`) |
| `/context` | Show context usage: tokens held vs the model's window |
| `/compact` | Summarize older turns to free context space |
| `/memory` | View workspace memory (`/memory edit` opens it in `$EDITOR`) |
| `/study` | What was tried and what the answer rests on ([studies](studies.md); `/study page` saves it as an HTML file, `/study anew` writes it again) |
| `/transcript` | Write the session transcript (add `md` for markdown) |
| `/copy` | Copy the last assistant message |
| `/clear` | Clear the visible log |
| `/help` | List commands |
| `/quit` | Exit |

| Key | Effect |
|---|---|
| `Ctrl+C` | Interrupt the turn. With text selected, copy. Twice when idle, exit |
| `Ctrl+G` | Cancel the turn, also one that waits for your answer or approval; a REPL call that will not stop has its REPL restarted |
| `Ctrl+B` | Have the agent go on while the code it waits for runs in the background, as a [job](jobs.md) |
| `Ctrl+O` | Show every step and its full output, or fold them again |
| `Ctrl+L` | Clear the visible log |
| `Shift+Tab` | Cycle approval mode |
| `Ctrl+P` / `Ctrl+N` | Previous or next history entry (also `Ctrl+↑` and `Ctrl+↓`) |
| `Enter` during a turn | Send at the agent's next step |
| `Tab` during a turn | Send when the turn has ended |
| `Tab` in an empty prompt after a turn | Take up the request that stands there in grey |
| `Enter` in an empty prompt during a turn | Have the agent stop and read the last message that waits now |
| `↑` in an empty prompt during a turn | Take back the last message or command that waits |

A question the agent asks shows its answers in a list. Choose one with `↑`, `↓` and
`Enter`, or type its letter; anything else you type is your own answer, and `Esc` skips
the question.

What you send during a turn waits above the prompt until its time comes, as in
[the web UI](web-ui.md); cancelling the turn puts it back in the prompt.

Approval modes: `ask` (default) prompts before shell commands, file edits and
deletes, `workspace` auto-allows file edits inside the workspace, `auto` allows
all side-effecting tools. A change applies from the agent's next tool call.

## Resuming a session

The conversation survives the process: every session checkpoints its
thread, so you can pick an earlier one back up. The web UI lists past
sessions in its sidebar and reopens one where you left off. In the terminal:

```sh
makker tui --continue          # reopen the most recent session
makker tui --resume            # pick from a list of recent sessions
makker tui --resume 2026-06-12 # by id, or any unique prefix
makker sessions                # list what's resumable
```

A resumed TUI replays the prior exchanges and the model continues with the
full conversation. Sessions are named by start time plus a short suffix
(`2026-06-12-2315-3f2a`), so listings sort chronologically; the first
prompt also titles the session, and its output folder under
`makker-output/sessions/` carries that title as a slug.

One thing does not survive: the Julia and Python REPLs restart with the
process, so variables and loaded packages from earlier turns are gone (files and
artifacts on disk remain). The agent is told this and re-runs setup it
needs.

## Headless turns

`makker run` takes a prompt, runs one turn, and exits:

```sh
makker run --approval-mode auto "Plot the voltage curve for the chen_2020 cell."
```

Headless mode cannot pause for approval, so use `--approval-mode auto` (the
run exits with an error if it would have needed to ask). `--ephemeral-memory`
gives the run a throwaway memory directory.

## Transcripts

Every session appends an event log to
`$XDG_DATA_HOME/makker/workspaces/<hash>/sessions/<id>/trace.sqlite`:
prompts, responses, every tool call with arguments and output, artifacts,
token usage. Render one:

```sh
makker transcript                   # last session, HTML
makker transcript <id>              # specific session
makker transcript --format markdown
makker transcript --bundle          # zip with artifacts included
```

In the HTML transcript the agent's work between two things it says folds into
one line, as in the web UI and the TUI; open it for each call with its arguments
and output.

## Models

Model ids are `provider:model` strings. Resolution precedence: `--model`
flag, workspace config, user config (`Ctrl+A` in the selector), the
`MAKKER_MODEL` environment variable, then the default.

`/model` opens the selector on a short list: pinned and recent models, the
newest of each provider you have a key for, and installed local models. Typing
searches every model, and anything `init_chat_model` supports can be typed as
`provider:model`. Switching mid-session keeps the conversation. Missing API keys are prompted
for and saved to a user-global `.env` (never to config files).

### Local models (Ollama)

Pick an `ollama:` model in the selector. No key is needed. Your installed
models are on the short list; searching finds the recommended ones and Ollama
Cloud models, and the selector pulls anything missing. Requirements and caveats:

- The model must support tool calling (`ollama show <model>` lists `tools`
  under Capabilities). Keep Ollama itself current: an outdated Ollama can
  fail to parse a new model's template and silently lose tool support.
- The agent's prompt is large. A local model loads with the largest context
  that stays on your GPU, up to what the model supports. Makker measures it
  the first time you use the model on a machine, which makes that start a
  few seconds longer. A model whose Modelfile sets `num_ctx` loads at that
  size instead (see [models](models.md#local-models-ollama)).

### Other providers

Add the provider's LangChain package to the tool install, then use its
`provider:model` id (replace the package placeholder below):

```sh
uv tool install --python 3.14 makker --with 'langchain-<provider>'
```

(From a dev checkout, use `uv add 'langchain-<provider>'` instead.) If the
package is missing, Makker names the exact one to install.
OpenAI, Anthropic, Google, OpenRouter, and Ollama are already bundled.

## Troubleshooting

Start with the built-in check:

```sh
makker doctor
```

It verifies the model's key is set (or Ollama is running for a local model),
each plugin on the folder's list and what it needs, which Julia is used
(1.10+) and whether its packages are prepared, which Julia project the
workspace resolves to, that each plugin's package is resolved in its
manifest, the Python REPL, that a display (or xvfb) is available for
plotting, and that Julia boots cleanly in the env. Each failure comes with a
one-line fix.

Common cases:

- Workspace versus launch directory: `makker tui` and `makker run` work where
  you launch them; `cd` there or pass `--workspace <path>`. The web UI starts
  in that folder too and opens others from its sidebar.
- A `Project.toml` at the workspace root takes precedence over
  `.makker/julia-env/`. If that root project lacks the plugins'
  packages, `using <Package>` fails even though Julia starts. `doctor` flags
  this.
- "Julia failed to start before the kernel was ready" (or Python): the REPL's
  process crashed during startup. The message includes its own error and the
  path to `julia-startup.log` (or `python-startup.log`) in the session's
  folder in Makker's data folder. For Julia this is usually a stale env: delete the folder's
  `.makker/julia-env`, and the next session makes it anew.
- Headless Linux without `xvfb`: everything runs, but GLMakie cannot draw,
  so `plot_julia` fails. Install it (`sudo apt-get install -y xvfb`).
