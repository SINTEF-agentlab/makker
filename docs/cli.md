# CLI reference

Installed with the install script or `uv tool install`, every command is just
`makker …`. From a dev checkout, run them through `uv run makker …` instead. Two
flags are accepted by every command that works in a folder (`makker setup`,
which prepares the machine, takes only `--state-home`):

| Flag | Meaning |
|---|---|
| `--workspace <path>` | Workspace directory (default: current working directory) |
| `--state-home <path>` | Where sessions and traces live (default: `$XDG_DATA_HOME/makker`, falling back to `~/.local/share/makker`) |

## Interfaces

`makker` has three interfaces, and serves a session to another agent too. With
no command it starts the web UI:

| Command | Interface |
|---|---|
| `makker [options]` | Web UI (HTTP + WebSocket server + bundled web app); `makker web [options]` is the same |
| `makker tui [options]` | Terminal UI |
| `makker run "<prompt>" [options]` | One headless turn, then exit |
| `makker mcp serve [options]` | A session for another agent, over MCP |

`makker --help` lists the commands, and `makker --version` prints the
version. A word that is not a command is an error, so a typo or a bare prompt
never starts a server.

### Makker (web UI)

```sh
makker [--plugin <name>] [--approval-mode <mode>] [--model <m>] [--host <addr>] [--port <n>]
```

Serves the web UI (default <http://127.0.0.1:8742>) and opens it in your
browser once it is up. It also prints the link, which carries the server's
[token](server-interface.md#who-may-use-it). The browser opens only for a
launch from a terminal on this computer: not over SSH, not on a machine without
a desktop, and not when another program starts Makker.
`makker web` is the same command with the same options. A session starts with
the folder's list of [plugins](plugins.md), and `--plugin` adds to that list
as `makker plugins add` does, so the choice is remembered. The window can open
other folders too, each a project with its own plugins (see
[the web UI](web-ui.md)); started in your home folder, it opens the project
you used last, or asks for a folder. Runs locally
for a single trusted user; the protocol and embedding are covered in
[the server interface](server-interface.md).

The session knobs below set the default for every session this server creates;
the model and approval policy can still be changed per session in the UI.
`--julia-project` and `--add-dir` are for the folder the server starts in, not
for another project opened in the window.

| Option | Meaning |
|---|---|
| `--plugin <name>` | Put a plugin on this folder's list, as `makker plugins add` does (repeatable) |
| `--approval-mode ask\|workspace\|auto` | Default human-in-the-loop policy for new sessions (change per session in the UI with `/approval-mode`) |
| `--model <provider:model>` | Default model for new sessions (override per session with the UI model picker) |
| `--julia-project <path>` | Use a prepared Julia project at this path; skip workspace env setup |
| `--threads <N\|auto>` | Julia compute threads (default: physical cores minus one); with more than one, OpenBLAS runs on one thread in the REPLs and jobs (see `MAKKER_JULIA_THREADS`) |
| `--add-dir <path>` | Add an extra folder the agent can read and edit (repeatable; also runtime `/add-dir`) |
| `--ephemeral-memory` | Use a throwaway memory directory; nothing persists to workspace memory |
| `--mcp-config <file>` | Also start the [MCP servers](mcp-servers.md) in this file (repeatable) |
| `--no-mcp` | Start no MCP servers |
| `--sysimage` / `--no-sysimage` | Start sessions from the folder's [system image](sysimage.md), or skip it, overriding the folder's setting |
| `--host <addr>` | Address to bind (default `127.0.0.1`, localhost only) |
| `--port <n>` | Port to bind (default `8742`) |
| `--base-path <prefix>` | The URL prefix the browser sees the server under, behind a reverse proxy (default: none) |
| `--no-browser` | Don't open the browser; only print the link |
| `--until-stdin-closes` | Stop when standard input closes, for [a program that runs the server](server-interface.md#started-by-an-application) |
| `--background` | Start the server so that it runs on by itself, or find the one that does, and print its port and token. The desktop app runs this on [another machine](desktop.md#makker-on-another-machine). It ends when nobody has used it for 16 hours and nothing runs |
| `--stop` | Stop the server in the background |
| `--allowed-origin <origin>` | Let pages from another origin use the server (repeatable). Only its own pages may by default; see [who may use it](server-interface.md#who-may-use-it) |

`--sim <name>`, the earlier name of `--plugin`, still works on every command
that takes `--plugin`.

### makker tui

```sh
makker tui [options]
```

Launches the interactive terminal UI. A paste of more than 30 lines or 4,000
characters shows in the prompt as `[Pasted text 1: 300 lines]` and is sent whole;
backspace after it removes it.

| Option | Meaning |
|---|---|
| `--plugin <name>` | Put a plugin on the folder's list, as `makker plugins add` does (repeatable). Without it the session has the folder's list, or, where it has none, the plugin whose package the folder's own `Project.toml` uses |
| `--model <provider:model>` | Model for this session. Precedence: this flag, workspace config, user config, `$MAKKER_MODEL`, default |
| `--julia-project <path>` | Use a prepared Julia project at this path; skip workspace env setup |
| `--threads <N\|auto>` | Julia compute threads (default: physical cores minus one); with more than one, OpenBLAS runs on one thread in the REPLs and jobs (see `MAKKER_JULIA_THREADS`) |
| `--add-dir <path>` | Add an extra folder for the agent (repeatable) |
| `--continue` | Continue the most recent session in this workspace |
| `--resume [id]` | Resume a session by id or unique prefix; with no value, pick from a list |
| `--approval-mode ask\|workspace\|auto` | Human-in-the-loop policy |
| `--ephemeral-memory` | Throwaway memory directory for this session |
| `--mcp-config <file>` | Also start the [MCP servers](mcp-servers.md) in this file (repeatable) |
| `--no-mcp` | Start no MCP servers |
| `--sysimage` / `--no-sysimage` | Start from the folder's [system image](sysimage.md), or skip it, overriding the folder's setting |

### makker run

```sh
makker run "<prompt>" [options]
```

Runs one headless turn and exits, with the same options as `tui`. It cannot
ask for approval, so a turn that calls a [gated tool](approval.md) needs
`--approval-mode auto`. Exit codes: 0 on success, 3 when the turn needed an
approval.

### makker mcp serve

Serves the folder's session to another agent over the Model Context Protocol,
on stdin and stdout. That agent's MCP settings start it; it is not run by hand. See
[Use Makker from another agent](mcp.md) for setup and options.

## makker init

Gone: a folder needs no step before a session. The command says what to use
instead, and ends with an error so that a script which still calls it stops.
`makker setup --sim <name>`, its other old form, does the same.

| It did | Now |
|---|---|
| `--sim <name>` | `makker plugins add <name>` in the folder, or ask for the plugin in a session |
| compile the packages | `makker setup --with <name>`, once per machine; else behind the first session that uses them |
| `--source-path <path>` | `source_path = "<path>"` under `[plugin.<name>]` in the folder's `.makker/config.toml`. Once `makker plugins trust <name>` agrees to it, the next session develops the checkout into the folder's environment, and the checkout's own `[compat]` replaces the prepared bounds for the package and what it depends on |
| `--python` | Nothing: every session has a Python REPL |
| `--force` | Delete the folder's `.makker/julia-env`; the next session makes it anew |
| `--sysimage` | `makker sysimage build` |

## makker plugins

List the [plugins](plugins.md) this project uses, and change the list. A new
session starts with the plugins it names.

```sh
makker plugins                         # each plugin, where it is from and what it needs
makker plugins add jutuldarcy          # one by name, or a plugin folder by its path
makker plugins remove jutuldarcy
makker plugins trust my-plugin         # agree to what a plugin that came with the project brings
makker plugins set flow /opt/opm/bin/flow   # where a program a plugin needs is on this machine
makker plugins unset flow                   # forget that path again
```

The list says what each plugin needs and whether it is there. For one with a
Julia environment that is a line `Julia packages: ready` or `missing`. `set`
writes the path to your user config, for every project; a project's own
`[executables]` setting wins over it ([configuration](configuration.md)).

A plugin folder that came with the project (in `.makker/plugins/`, or named by
its path in the config) is used without its Julia environment and its MCP
servers until you agree. `trust` is that yes, and so is adding it by its path;
adding it by name is not, since it can carry the name of a plugin you know. A checkout the config names for a plugin's package
(`source_path`) waits for `trust <name>` alone; adding the plugin does not
agree to it. See [plugins](plugins.md#julia-packages-of-its-own).

## makker setup

Make the machine ready, once. The [install line](usage.md#installation) ends
with it, and it is the same for someone who installed Makker by hand. It does
these things:

- *Julia.* A `julia` on PATH that is 1.10 or newer is used as it is. Where
  there is none (or only an older one), the setup downloads the official build
  of the Julia version this release was tested with, checks it against the
  SHA-256 that ships in Makker, and unpacks it into Makker's data folder
  (`julia/dist/`, a download of 220 to 320 MB). It is for Makker's own use:
  nothing is added to PATH or to a shell profile. From then on Makker uses
  it, also where another Julia is on PATH, so a project's packages are not
  compiled again for another Julia; to use that one instead, delete
  `julia/dist/`. Where a later release of Makker was tested with another
  Julia version, the next `makker setup` fetches that one in its place. Only
  the setup downloads Julia; a session never does. Its packages are kept
  where Julia keeps them (`~/.julia`).
- *Packages.* It resolves and compiles the base: the Julia packages every
  project's environment starts with. They are kept in Makker's data folder,
  and a project's own environment starts as a copy of them, so its first
  Julia call compiles nothing. This part is optional: where it was not run,
  the first Julia call of a session does the same.
- *Plugins,* with `--with`. It resolves and compiles a plugin's Julia packages
  together with those above, so that adding the plugin to a session or a
  project takes seconds. Optional too: adding a plugin that is not prepared
  does it then.

From a terminal it first asks which plugins' packages to prepare, when `--with`
names none, and for the key of the model's provider, when that has none.
Both come before anything is built, so the minutes after need no one. It ends
with what is left to do. Without a terminal, or with `--yes`, it asks nothing.

| Option | Meaning |
|---|---|
| `--with <name>` | Prepare this plugin's Julia packages too; can be given more than once. Without it, the ones prepared before are looked at and renewed with the rest |
| `--yes`, `-y` | Ask nothing: prepare the base and what `--with` names |
| `--no-compile` | Fetch Julia where there is none and compile nothing: the first Julia call of a session does that, or the [desktop app](desktop.md) behind its window |
| `--no-julia` | Leave Julia out: nothing is fetched or compiled. Sessions work in Python, and a later `makker setup` brings Julia |
| `--check` | Say which Julia is used and whether the packages are prepared, and change nothing; exit code 1 when Julia is missing or they are not |
| `--force` | Prepare again, with the newest versions that fit together |
| `--state-home <path>` | Makker's data folder, where what is prepared is kept |

It is about the machine, not the folder it is run in. A folder's environment
is made by its first session, as a copy of what is prepared here.

## makker sysimage

Manage this folder's Julia [system image](sysimage.md): every package the
project's environment uses, whatever its plugins, compiled into one file the
session starts from, which takes most of the package loading out of every
launch.

```sh
makker sysimage           # status: what it contains, and whether it still fits (default)
makker sysimage build     # build one, and start from it from now on
makker sysimage clear     # remove it, and stop using it
```

A successful build turns the folder's setting on and `clear` turns it off, so
the setting and the file on disk cannot drift apart. A failed or interrupted
build leaves the previous image in place: the new one is verified under a
temporary name and only then moved in.

| Option | Meaning |
|---|---|
| `--plugin <name>` | Put a plugin on the folder's list before the build, as `makker plugins add` does (repeatable) |
| `--cpu-target <target>` | CPU the image is compiled for. The default, `native`, is fastest here and will not run on other hardware; pass `generic` for a portable image |

## makker doctor

Diagnose the setup, in one flow for every folder: the model and its provider
key (or that Ollama, or [your own model server](own-model-server.md),
answers); Julia, which one is used (the one `makker setup` fetched, or the one
on PATH) and what is not prepared on this machine yet; a row for each plugin
on the folder's list, with what it needs; the project's Julia environment:
which one the workspace resolves to, each plugin's package resolved in it,
whether it is current for this Makker, whether a system image still matches
it, and a display for plotting; the Python REPL and the MCP servers; last,
whether Julia starts in the environment. Julia is a failure only where a
listed plugin brings Julia packages; elsewhere sessions work in Python. Each
finding comes with a fix.

| Option | Meaning |
|---|---|
| `--plugin <name>` | Check the project as if this plugin were on its list too; the list is left as it is (repeatable) |
| `--model <provider:model>` | The model to check (default: the one this folder uses) |

## makker key

View and set the provider API keys Makker saves (in the global `.env`).
Run it from anywhere; it needs no workspace or Julia. Use it to add a key from
a terminal, or to replace a wrong or expired one.

```sh
makker key                # list which keys are set, and where each comes from
makker key openai         # prompt for the OpenAI key and save it (hidden input)
makker key --show         # list status only, never prompt
```

The status flags a key that the process environment or a project `.env`
overrides, since those take precedence over the saved one.

## makker skills

List the skills Makker uses in this folder, add your own, and turn skills on or
off. Changes count from the agent's next message. See [Skills](skills.md).

```sh
makker skills                        # every skill, where it is, and its state
makker skills add ./my-skill         # a folder, a .zip, or a SKILL.md, into your skills
makker skills add ./my-skill --project   # into this folder's .agents/skills
makker skills disable pdf            # turn a skill off (enable turns it back on)
makker skills remove my-skill        # delete one of your own skills
makker skills test my-skill          # its evals/ tests, with it and without it
```

`makker skills test` takes `--model`, `--runs` (per trigger query, default 3),
`--epochs` (per case, default 1), `--triggers-only` or `--cases-only`,
`--grader` (the model that judges assertions) and `--log-dir`. See
[testing a skill](skills.md#testing-a-skill).

## makker mcp

The MCP servers Makker's agent uses: other programs whose tools join every
session. Changes count from the next session. See [Add MCP servers](mcp-servers.md).

```sh
makker mcp list                             # each server, started to check it
makker mcp add viewer -- /path/to/server    # a program; --scope project for this folder
makker mcp add -t http docs https://example.com/mcp   # a URL (-H 'K: V' for headers)
makker mcp add-json db '{"command": "/path/to/db-server", "args": ["--read-only"]}'
makker mcp list --no-connect                # list without starting any
makker mcp get viewer                       # one server's entry
makker mcp remove viewer                    # --scope project for this folder's
makker mcp disable viewer                   # turn off (enable turns it back on)
makker mcp allow viewer                     # its tools run without asking (ask undoes it)
makker mcp trust tool                       # start one this folder's .mcp.json brings (untrust undoes it)
makker mcp login docs                       # sign in, in a browser (logout forgets it)
```

`makker mcp serve` is the other direction, [Makker as a server](mcp.md).

## makker upgrade

Bring everything up to date, in three steps:

1. Makker itself, when a newer release exists: a tool install runs
   `uv tool upgrade makker`, and a dev checkout is told how to pull,
   sync and build the web UI again.
2. The Julia packages prepared on this machine. What `makker setup` or a
   first session prepared is prepared again when the new version ships other
   packages, here rather than behind the next session. Nothing is prepared
   that was not before. Each folder's environment follows at its next session,
   in seconds.
3. This folder's Julia environment, when it is behind: made by an earlier
   version, or a copy of packages the machine has prepared again since. A
   copy the project added nothing to is copied again; one it added to keeps
   what it added, and Makker's own packages in it are brought up to date. A
   checkout the config names is developed in, and the folder's system image
   is rebuilt if it uses one (from a terminal, you choose between rebuilding
   it and no longer using one).

```sh
makker upgrade             # all steps
makker upgrade --check     # report them, change nothing
makker upgrade --env-only  # only the Julia packages and environment
```

| Option | Meaning |
|---|---|
| `--check` | Report the installed and latest versions, what the machine has prepared and this folder's environment; change nothing |
| `--env-only` | Only steps 2 and 3 |
| `--sysimage rebuild\|off` | If the folder uses a system image: rebuild it after the update, or stop using one (asked when run from a terminal) |

Delete the folder's `.makker/julia-env` instead for an environment made
anew. A launch does not wait for this step: a session makes the folder's
environment current itself.

Makker also checks for updates when the web UI and the terminal UI start,
and prints a one-line notice when a newer version exists (cached for a day;
runs in the background so it never delays startup). The web UI shows
Makker's version at the foot of the sidebar, with an "available" note when a
newer release exists; clicking it runs the same update from the browser (see
[Upgrading](usage.md#upgrading)). Disable the check in the web UI's **Settings**
or with `MAKKER_NO_UPDATE_CHECK=1`.

## makker transcript

Render a recorded session.

```sh
makker transcript                  # last session in this workspace, HTML
makker transcript <id>             # a specific session
makker transcript --format markdown
makker transcript -o out.html      # somewhere else than the session's folder ('-' for stdout)
makker transcript --bundle         # zip including artifacts
```

## makker sessions

List this workspace's sessions, newest first: start time, id, and title
(from the first prompt, then the model's after the first turn, or a rename). Any id (or unique prefix)
can be passed to `--resume`.

```sh
makker sessions
makker sessions --limit 0    # show all
```

## makker jobs

The [jobs](jobs.md) started in this workspace: commands that run in the
background, with their state and output file.

```sh
makker jobs                # running jobs and the latest ended ones (--all for every one)
makker jobs log job-3      # the end of a job's output
makker jobs stop job-3     # end it and everything it started
makker jobs clear          # delete the records of ended jobs
```

## makker review

A developer tool: list the issues the [session reviewer](review.md) found, or
review a session. `makker review <session-id>` reviews one, and `--model`
names the reviewer's model. See [session review](review.md) for the rest.

## makker eval

Run bench suites through Inspect AI. See
[evaluation](evaluation.md).

```sh
makker eval --list
makker eval <suite> [<suite>...] --model <provider/model>[,<provider/model>...]
makker eval <suite>@<task>
```

`<suite>@<task>` runs one task of a suite, and `tasks.py@<task>` one task of a
task file.

| Option | Meaning |
|---|---|
| `--model` | Model id(s) as in the app (`provider:model`) or as Inspect writes them (`provider/model`), comma-separated for a matrix |
| `--epochs <n>` | Repetitions per sample (default 1) |
| `--epochs-reducer <names>` | How scores are combined across epochs, as Inspect's reducer names (`mean`, `max`, `pass_at_2`, ...) |
| `--max-samples <n>` | Concurrent samples (default 1: sessions only interleave, the workspace root is process-global) |
| `--limit <n>` | Only the first n samples of each task |
| `--context-window <tokens>` | Run as if this context size were chosen for the model |
| `--surface web\|tui` | The front end each sample runs as (default `web`) |
| `--log-dir <path>` | Where Inspect writes logs (default: state home `/eval-logs`) |
| `--skill <folder>` | Add a skill folder to every sample (repeatable) |
| `--without-skill <name>` | Turn a skill off in every sample (repeatable) |
| `--compare-skill <folder or name>` | Run with the skill and without it, and compare |
| `--list` | List available suites and their tasks |
| `--all` | Run every built-in suite |

Exit code 1 when any task errored.
