# Plugins

A plugin adds something to a project: a simulator, the skills to use it,
the programs and packages it needs, MCP servers. A project lists the ones it
uses, and a new session starts with all of them.

```sh
makker plugins                      # this project's plugins and what each needs
makker plugins add opm              # one Makker ships
makker plugins add ~/code/my-plugin    # a folder of your own
makker plugins remove opm
makker plugins set flow /opt/opm/bin/flow   # where a program is on this machine
makker plugins unset flow                   # forget that path again
```

The list is the `plugins` key of the [workspace config](configuration.md).
`set` is for the machine, as **Settings** in the web UI is: the path goes in your
user config, and every project finds the program there ([where a program is looked for](configuration.md#user-config)).

Makker ships these:

| Plugin | What it is |
|---|---|
| `jutuldarcy` | JutulDarcy: flow in porous media |
| `battmo` | BattMo: battery cells |
| `fimbul` | Fimbul: geothermal systems |
| `mocca` | Mocca: adsorption-based CO2 capture |
| `opm` | OPM Flow, a reservoir simulator that runs as a program |
| `reservoir` | Reservoir simulation: brings `jutuldarcy` and `opm`, with guides on decks and on comparing the two |
| `ert` | History matching with Equinor's ERT, on Linux and macOS: brings `opm`, and the agent installs ERT in the project's Python environment |

Every plugin on the list is a layer of the session: its guides, its word to
the agent, its tools, what it needs. None of them is first. A plugin can bring
Julia packages of its own, with their version bounds, compiled once per
machine so that the first solve is fast; the first four above do. The
project's Julia environment is made with the packages of every plugin on the
list. The order of the list only decides which plugin keeps the project's
environment when two plugins' packages do not fit together: the later one gets
an environment of its own, `.makker/julia-envs/<name>`, which the agent works
in with `reset_julia(environment="<name>")` or a job. `--plugin <name>` on the
command line puts a plugin on the list.

A project needs no plugin. Every session has a Python REPL, the shell and the
file tools, and a Julia REPL when the machine has Julia. Makker makes each
REPL's environment at its first call; where a plugin on the list brings Julia
packages, Julia starts behind the session at once.

## In a session

A session has its own list, which starts as the project's and can change while
it runs:

- The agent adds one when the task needs it (`add_plugin`, which asks you
  first and says which MCP servers the plugin starts) and removes one with
  `remove_plugin`. It reads the plugin's guides in the same turn; the plugin's
  tools are there from its next turn.
- In the web UI, the top bar names the session's plugins, and a click turns
  one on or off. **Plugins** in the sidebar (or `/plugins`) lists what can be
  used here with a switch each; a click on one shows what it
  needs on this machine and the MCP servers it starts, and **Add** takes a
  plugin's folder by its path.
- In the TUI, `/plugins` lists them, and `/plugins add <name>` and
  `/plugins remove <name>` change the list.

A change is also the project's list from then on, so the folder's next session
starts with it. A plugin folder inside the project is listed by its path from
there, so the project can be moved or shared with it. A session you resume has the plugins it had. A change from
the web UI or the TUI waits for a turn in progress to end.

A plugin with Julia packages, added to a session, is there in the same turn:
its packages go into the project's Julia environment, and the agent loads it
in the Julia REPL. Where that Julia has already loaded packages the plugin
needs in another version, Julia has to start again, which loses what the REPL
holds. The agent is told so and adds the plugin again with a restart; from the
web UI or the TUI the change is refused with that reason. While Julia still
runs a call that became a job, the change is refused too, since it would wait
for that call: add the plugin when the call has ended. Where the plugin's
packages do not fit the project's environment at all, it gets an environment
of its own, and the running Julia is left alone. `makker setup --with <name>`
prepares a plugin's packages ahead, so that adding it takes seconds.

## A plugin is a folder

```
my-plugin/
  plugin.json           # optional: name, version, description
  plugin.toml           # optional: what Makker adds
  skills/<name>/SKILL.md
  mcp.json              # optional: MCP servers
  julia_env/            # optional: a Julia environment of its own
```

A folder made as a plugin for another agent loads as it is, in either layout:
the [Agent Plugins](https://agent-plugins.org) standard (`plugin.json`,
`skills/`, `mcp.json`) or Claude Code's (`.claude-plugin/plugin.json`,
`skills/`, `.mcp.json`). A folder can have both. `makker plugins` lists the
parts of such a plugin that Makker does not use, such as hooks.

`plugin.toml` adds what such a plugin cannot say:

```toml
name = "opm"
title = "OPM Flow"
description = "Run the OPM Flow reservoir simulator and read its results."
hints = """
A few lines that go into every session's instructions.
"""
example_prompts = ["Run this deck in OPM Flow and plot the field oil rate."]

[[executable]]            # a program that must be installed
name = "flow"
env = "OPM_FLOW"          # an environment variable that may hold its path
hint = "install OPM Flow, or `makker plugins set flow <path>`"

[[executable]]
name = "mpirun"
optional = true

[python]
packages = ["resdata"]    # the agent installs these in the Python REPL

[julia]
packages = ["GeoEnergyIO"] # the agent adds these in the Julia REPL
environment = "jutuldarcy" # or: they come with the project's Julia environment
```

`name` is what the plugin is called in a list, and without it the folder's
name is. It has only letters, digits, spaces, `.`, `_` and `-`, begins and
ends with a letter or a digit, and is not `base`. Long `hints` can be kept in
a file of the folder instead, named by `hints_file`.

`plugins = ["jutuldarcy", "opm"]` at the top brings other plugins along: a
project that lists this one has them too, and they go when it goes.
`reservoir` is written that way.

A Julia package can name the version to ask for, `"Example@0.5"`. Without one, Julia
takes the version that fits what the project already has, which for a package
with tight bounds can be an old one.

`environment` names a plugin that has a Julia environment. The project's
environment is then made with that plugin's packages in it, prepared once on
the machine, and the plugin itself is not added to the session. The OPM Flow
plugin uses it for JutulDarcy's viewers. Where the packages do not fit beside
what the project has, the plugin still loads and says what is missing.

`makker plugins` and the start of a session say which of these are in place.
A missing program or package does not stop a session; the agent is told what is
missing and how to install it.

## Julia packages of its own

A folder with a `julia_env/Project.toml` brings its Julia packages: Julia
resolves the list as a whole, with the bounds it gives, together with
Makker's base packages, and Makker compiles it once per machine. This is how a
simulator that runs in Julia is packaged. `plugin.toml` names what the session
loads:

```toml
[julia]
imports = ["Jutul", "JutulDarcy"]   # loaded at the start of a session
package = "JutulDarcy"              # its own package; default: the last import
warm_package = "MakkerJutulDarcy"   # optional: compiles the first solve ahead
```

[Making a plugin](adding-a-simulator.md) goes through one from start to
finish.

Making an environment compiles its packages, which runs their code. A plugin
Makker ships, one an installed package ships and one in your own plugins
folder are yours to use. One that came with a project, in its
`.makker/plugins/` or named by path in its config, is used without its Julia
packages until you agree: with `makker plugins trust <name or folder>`, by adding
it by its path (`makker plugins add <folder>`), or with its switch in the web
UI. Adding it by name is no yes: it can carry the name of a plugin you know. The yes is for the files of `julia_env/`,
the packages it names by a path and the `[julia]` table as they are: a change
to any of them asks again. A checkout of a plugin's package that the project's
config names (`source_path`) waits for `makker plugins trust <name>` alone:
adding the plugin does not agree to it.

## A plugin that also works in other agents

A folder with both layouts is a plugin in Claude Code, Codex and GitHub Copilot
CLI as well: its skills are listed there. Give it a manifest in each place,
with the same content:

```json
{
  "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
  "name": "my-plugin",
  "description": "What it is for."
}
```

as `plugin.json`, and the same without `$schema` as
`.claude-plugin/plugin.json`. The other agents skip `plugin.toml`.

Skills that use Makker's tools need Makker there too. Either the user has the
[Makker plugin](mcp.md) in their agent, or the folder names the server itself,
in `mcp.json` (with the standard's `$schema`) and `.mcp.json`:

```json
{
  "mcpServers": {
    "makker": { "type": "stdio", "command": "makker", "args": ["mcp", "serve"] }
  }
}
```

Makker leaves that server out when it reads the folder. The plugins Makker
ships (`plugins/bundled/` in the package) are written this way, and Makker's
repository lists each in its catalogue beside the Makker plugin. A session
that such a plugin's server starts has the plugin on from its first call.

## Where a named plugin is found

| Where | Folder |
|---|---|
| Shipped with Makker | `plugins/bundled/` in the package |
| Shipped by an installed Python package | the folder it publishes under the `makker.plugins` entry point |
| Yours, in every project | `plugins/` in Makker's data folder |
| This project | `.makker/plugins/` in the workspace |

A later row replaces an earlier one of the same name. An entry with a path
(`~/code/my-plugin`, `./my-plugin`) names the folder itself.

## MCP servers a plugin brings

The servers in a plugin's `mcp.json` or `.mcp.json` join the session like the
ones you [add yourself](mcp-servers.md). An entry can name the plugin's own
folder as `${PLUGIN_ROOT}` and a folder that is its to write in as
`${PLUGIN_DATA}` (`${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}` mean the
same). A shipped plugin's servers and your own
start without a question. A folder a project names by path starts programs on
your machine, so its servers wait until you agree: `makker plugins add
<folder>` agrees for the folder you add, and `makker plugins trust <name or
folder>` for one that came with a project (`makker mcp trust <name>` for one
server alone). The yes is for that entry from that folder; a changed one asks again.
