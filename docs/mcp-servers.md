# Add MCP servers

An MCP server is another program that offers tools over the Model Context
Protocol: a results viewer, a documentation search, a database. Add
one and its tools join every session, next to Makker's own. This page is about
servers Makker uses; for the other direction, Makker's tools in another agent,
see [Use Makker from another agent](mcp.md).

## Add one

```sh
makker mcp add viewer -- /path/to/server
makker mcp add --transport http docs https://example.com/mcp
makker mcp add -e API_KEY='${API_KEY}' search -- npx -y some-mcp-server
makker mcp add-json db '{"command": "/path/to/db-server", "args": ["--read-only"]}'
makker mcp list                   # each server, started to check it, with its tool count
```

In the web UI, **MCP servers** in the sidebar (or `/mcp`) does the same: add a
server from a command line, a URL or the JSON a server's README prints, turn one
off, and see each server's tools and why one did not start. A change there
starts the servers again for the open session; one made with `makker mcp`
counts from the next session. In the TUI, `/mcp` lists the servers.

## Where servers come from

The files use the `mcpServers` format other agents use, so an entry copied from
a README works as it is. When two files name the same server, the later one in
this table is used.

| Where | File | Added with |
|---|---|---|
| Yours, in every folder | `mcp.json` in Makker's data folder | `makker mcp add` |
| This folder | `.mcp.json` in the workspace | `makker mcp add --scope project` |
| This launch | the file given to `--mcp-config` | `makker --mcp-config servers.json` |

A [plugin](plugins.md#mcp-servers-a-plugin-brings) on the project's list can
bring servers too. `--no-mcp` starts a session without any.
`makker mcp disable <name>` turns a server off wherever it is configured, and
`enable` turns it back on.

## An entry

```json
{
  "mcpServers": {
    "viewer": {
      "command": "/path/to/server",
      "args": ["--data", "${MAKKER_WORKSPACE}/results"],
      "env": {"VIEWER_PORT": "${VIEWER_PORT:-8080}"}
    },
    "docs": {"type": "http", "url": "https://example.com/mcp"}
  }
}
```

| Key | Meaning |
|---|---|
| `command`, `args` | A program to start, which speaks MCP on stdin and stdout |
| `env` | Variables for the program. It sees only these, a few basics (`PATH`, `HOME`) and on Linux where the desktop is (`DISPLAY`), so pass a key with `"KEY": "${KEY}"` |
| `cwd` | Where the program starts (default: the workspace) |
| `type`, `url` | A server reached over the network: `http` (the default for a URL) or `sse` |
| `headers` | HTTP headers, such as `"Authorization": "Bearer ${TOKEN}"` |
| `timeout` | How long a call may take, in milliseconds (default: no limit; stopping the turn stops the call) |
| `tools` | The tools the agent gets, by name (default: all) |

`${VAR}` and `${VAR:-default}` are read from the environment when the session
starts, and `${MAKKER_WORKSPACE}` is the folder Makker works in. A server whose
variable is not set is reported as not configured.

## In a session

Every server starts when the session does, all at once, each with 30 seconds to
answer. One that fails is a line at the start of the session with the reason,
and the session goes on without it. One that stops during the session is started
again by the next call to it; the call it stopped in is not repeated. Each server
program ends with its session. One that `uvx` or `npx` fetches at its first start can
miss the 30 seconds on a slow connection: run its command once in a terminal, and it is
there from then on.

The agent calls a tool by the name `mcp__<server>__<tool>`; the transcript shows
it as `server: tool`. A server's own instructions join the agent's prompt. A
picture a tool returns is saved in the session's `artifacts/` and shown, and
the model gets a copy at most 1024 pixels across. Progress a server reports
during a call is the call's live output. When the servers' tools take more than
a fifth of the model's context, the session says so: turn off the servers you
don't need, or list the ones you use in `tools`.

## Approval

A call to an MCP tool asks first, except in `auto` mode. The card offers
"always allow" for that server, for the rest of the session, and only for the
program it was given to: if the server's entry changes, it asks again. To let
one of your own servers run without asking in every session, use `makker mcp
allow <name>` or the switch in the web UI's MCP servers dialog; `makker mcp ask
<name>` undoes it, as does removing or replacing the server. A server from a
folder's `.mcp.json` can be allowed for a session only, since the same name in
another folder is another program. See
[Approval and safety](approval.md).

## A folder's `.mcp.json`

A `.mcp.json` can come with a folder you did not write, and its servers are
programs that would run on your computer. So nothing in it starts until you
trust it: `makker mcp trust <name>`, or **Trust** in the web UI, which shows the
whole entry first. The answer is kept in Makker's data folder, never in the
folder, and holds for that entry as it is: if the entry changes, Makker asks
again. `makker mcp untrust <name>` takes it back. Trusting a server lets it
start; its tools still ask before they run. A server you add to the folder
yourself is trusted as you add it. Adding a program from the web UI starts it on
the computer Makker runs on, which anyone who can use that web UI could already
do through the agent.

## Sign in

A server that needs you to sign in (OAuth) fails at the start of a session with
`makker mcp login <name>`. That command opens the server's sign-in page in a
browser on the computer Makker runs on, and keeps the result in `mcp-auth/` in
Makker's data folder, a folder only you can read. Sessions use it from then on
and renew it as needed; a session never opens a sign-in page itself, and when
the server stops taking the sign-in, its calls fail with the same command.
`makker mcp logout <name>` forgets it. A server that takes a fixed token instead
gets it in `headers`.

## Not supported yet

A server that asks you a question in the middle of a call (elicitation) or asks
Makker's model for a completion (sampling) is told no, and the call fails. Its
prompts and resources are not offered either: only its tools.
