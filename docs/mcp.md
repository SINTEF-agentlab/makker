# Use Makker from another agent

`makker mcp serve` lets an agent you already use work in a Makker session, through
the [Model Context Protocol](https://modelcontextprotocol.io) (MCP). That agent
brings its own model and sign-in, so Makker needs no API key. Makker brings the
persistent Julia and Python sessions, your plugins with their guides, jobs,
the figures, and the record of what was run.

## Set it up

You need Makker [installed](usage.md#installation) and a folder for the work.
Any folder but your home folder will do. It starts as it does in Makker
itself: with the plugins its list names, or with none, and the agent adds what
the task needs. To choose a plugin yourself first:

```sh
makker plugins add jutuldarcy
```

### As a plugin

Makker's repository is a plugin catalogue for Claude Code, Codex and GitHub
Copilot CLI. Add it once, then install the `makker` plugin from it:

```sh
claude plugin marketplace add SINTEF-agentlab/makker     # Claude Code
claude plugin install makker@makker

codex plugin marketplace add SINTEF-agentlab/makker      # Codex
codex plugin add makker@makker

copilot plugin marketplace add SINTEF-agentlab/makker    # GitHub Copilot CLI
copilot plugin install makker@makker
```

The plugin brings the server and a skill that tells the agent how to work with
it. One install is enough: what Makker offers follows the folder you work in,
and the agent adds a plugin there when the task needs one.

The catalogue also lists the plugins Makker ships: `reservoir`, `jutuldarcy`,
`opm`, `ert`, `battmo`, `fimbul` and `mocca`. Each installs under its own name
(`jutuldarcy@makker`) and names the same server. A session that such a
plugin's server starts has that plugin on from its first call.

### As an MCP server

Or add Makker to your agent yourself, as a local (stdio) MCP server with the
command `makker mcp serve`. Each agent has its own way to do that; for example:

```sh
claude mcp add --scope user makker -- makker mcp serve    # Claude Code
codex mcp add makker -- makker mcp serve                  # Codex
copilot mcp add makker -- makker mcp serve                # GitHub Copilot CLI
```

Some agents also read a `.mcp.json` in the folder, which you can commit so
everyone working there gets the server:

```json
{
  "mcpServers": {
    "makker": { "type": "stdio", "command": "makker", "args": ["mcp", "serve"] }
  }
}
```

Makker's own sessions in that folder skip this entry. An agent set up for Makker
before 0.6.0 runs `makker mcp`; change its entry to `makker mcp serve`.

A session started after you add the server has its tools: ask the agent to use
Makker. A settings dialog that asks for a URL is for servers on the internet and
cannot reach Makker.

If the agent cannot find `makker`, give the command's full path (`uv tool dir
--bin` prints its folder). An organisation can switch local MCP servers off or
allow them by exact command: the command to allow is `makker mcp serve`.

Makker works in the folder the agent starts it in. Codex and Copilot CLI start
a plugin's server in the plugin's own folder, and an agent with no folder open
starts it in your home folder. Makker then asks the agent for the folder at its
first call, and the agent names it with `open_folder`. `--workspace <folder>`
in the arguments sets it ahead.

## What the agent gets

| Tool | What it does |
|---|---|
| `run_julia` | Runs code in the session's Julia. Variables and loaded packages stay between calls. |
| `run_python` | The same in the session's Python, which has the project's own environment. |
| `plot_julia` | Draws a figure, saves it as a PNG, and links to the live figure. |
| `recapture_julia_plot`, `close_julia_plots` | Looks at a live figure as you left it; closes figures. |
| `show` | Keeps a picture or film a program wrote to a file with the session. |
| `reset_julia`, `reset_python` | Starts Julia or Python afresh, on its environment or another. |
| `start_job`, `list_jobs`, `wait_job`, `stop_job` | Runs a command, such as a simulator's executable, as a [job](jobs.md) beside the calls. |
| `add_plugin`, `remove_plugin` | Adds a plugin to the session and the folder, or removes one. |
| `read_guide` | Reads Makker's guides for the session's plugins, the same ones Makker's own agent uses. |
| `open_folder` | Names the folder to work in, where Makker was started somewhere else. |
| `julia_wait`, `julia_interrupt` | Collects or stops a call that is still running (see below). |
| `record_attempt`, `write_report` | Keeps a log of approaches tried and writes an HTML report. |

The agent keeps its own tools for files, the shell and the web. Makker's own
memory, approval prompts and model settings do not apply: those are the other
agent's.

The list is the same in every folder. A tool the session does not have says
why when it is called: `run_julia` on a machine without Julia (`makker setup`
fetches one), `run_python` where the folder's config turns Python off.

Nothing starts when the agent connects, so the server costs nothing in a session
that never uses it. The session starts when the agent first uses Makker. Where
a plugin on the folder's list brings Julia packages, Julia starts then, behind
it; otherwise Julia and Python each start at their first call. In a folder used
for the first time Makker makes the Julia environment first, which takes
minutes where its packages are not yet compiled on the machine.

## Plugins

When the agent adds a plugin, the reply tells it what the plugin is and needs,
and `read_guide` lists its guides from then on. A plugin's Julia packages go
into the folder's Julia environment, or into one of their own where they do
not fit. The folder keeps the plugin for its next session, in Makker too. A
plugin's own MCP servers are not passed on: those are for your agent to start,
from the plugin's folder.

A job the agent starts ends when the agent's session does, unless it was started
to be kept. `makker jobs` lists the folder's jobs.

## Long calls

Agents stop waiting for a tool after a while, some after a minute. A call that
needs more than 45 seconds answers "still running" with what the code has
printed so far, and keeps going. The agent calls `julia_wait` to collect the
result, or `julia_interrupt` to stop the code. Both work for every tool, Python
calls too. `--max-wait <seconds>` changes the 45 seconds.

If the agent gives up on a call, or you press stop in it, the code keeps
running: a time limit and a stop look the same to the server, and a simulation
should not be lost to a time limit. Ask the agent to interrupt it when you
want the code stopped.

Calls take turns in the session: one made while another runs waits for it.
The job tools do not, so a job can be listed, waited for and stopped while
code runs. `wait_job` returns within that time as well, with how far the job
is, and the agent calls it again. That a job ended is added to the next result.

## Figures

Each plot is saved as a PNG in the session's output folder, and the result links
to the live figure: the same interactive view as in Makker's web UI, which you
can rotate, zoom and step. Open the link in a browser, or in your agent's
browser pane if it has one. When the agent draws a figure again under the same
name, the open page loads the new one by itself. The agent can also work a
figure's own controls: `figure_controls("<name>")` in `run_julia` lists its
sliders, menus and buttons, `set_figure_control!` sets one, `set_figure_view!`
turns a 3D camera, and the open page follows.

The figures are served on this computer only (127.0.0.1), on a port opened when
the first figure is drawn. Each link carries a random key, and nothing is served
without it. A live figure answers while Julia computes, as in the web UI (see
[live figures and running code](julia-kernel.md#live-figures-and-running-code)).

## What is recorded

An MCP session is a Makker session. What the other agent ran, what it got back,
and the figures and reports are in the trace, so `makker sessions` and
`makker transcript` work as usual. The other agent's own messages and reasoning
are not recorded: Makker only sees the calls made to it.

## Options

```sh
makker mcp serve [--plugin <name>] [--max-wait <seconds>] [--workspace <dir>]
                 [--state-home <dir>] [--julia-project <dir>] [--threads <n>]
                 [--sysimage | --no-sysimage]
```

`--plugin` puts a plugin on the folder's list, as `makker plugins add` does,
and can be given more than once. Without it the session has the folder's list,
or, where it has none, the plugin whose package the folder's own Julia project
uses. The rest mean what they do for the other commands; see the
[CLI reference](cli.md).
