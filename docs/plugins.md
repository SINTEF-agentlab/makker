# Plugins

A plugin adds something to a project: a simulator, the skills to use it,
the programs and packages it needs, MCP servers. A project lists the ones it
uses, and a session loads all of them.

```sh
makker plugins                      # this project's plugins and what each needs
makker plugins add opm              # one Makker ships
makker plugins add ~/code/my-plugin    # a folder of your own
makker plugins remove opm
makker plugins set flow /opt/opm/bin/flow   # where a program is on this machine
```

The list is the `plugins` key of the [workspace config](configuration.md).
The simulators Makker ships (`jutuldarcy`, `battmo`, `fimbul`, `mocca`) are
plugins too. The first simulator in the list leads the session; the others
are installed into the same Julia environment when their versions fit it, and
are left out with a note when they do not.

A project needs no simulator. With only other plugins in the list, a session
has no Julia: the agent works in a Python REPL, the shell and what the
plugins bring. A plugin's Julia packages need a simulator in the
project, which is what gives it a Julia REPL.

## A plugin is a folder

```
my-plugin/
  plugin.json           # optional: name, version, description
  plugin.toml           # optional: what Makker adds
  skills/<name>/SKILL.md
  mcp.json              # optional: MCP servers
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
packages = ["resdata"]    # the session gets a Python REPL; the agent installs these there

[julia]
packages = ["GeoEnergyIO"] # the agent adds these in the Julia REPL
```

`makker plugins` and the start of a session say which of these are in place.
A missing program or package does not stop a session; the agent is told what is
missing and how to install it.

Two small ones to copy are in the repository under `examples/plugins/`:
`pybamm` (a Python library) and `judi` (a Julia package that runs beside the
project's simulator). Each is one `plugin.toml` and one skill.

## Where a named plugin is found

| Where | Folder |
|---|---|
| Shipped with Makker | `plugins/bundled/` in the package |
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
<folder>` agrees for the folder you add, and `makker mcp trust <name>` for one
that came with a project.
