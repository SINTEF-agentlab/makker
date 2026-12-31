# Approval and safety

The agent can edit files and run shell commands. Approval is the
human-in-the-loop checkpoint in front of those actions. This page explains
how it works, and what it does and does not protect against.

## What is gated

Seven tools require approval, and so does every tool of an
[MCP server](mcp-servers.md) you add:

| Tool | Action |
|---|---|
| `execute` | run a shell command |
| `start_job` | start a shell command as a background [job](jobs.md) |
| `write_file` | write a file |
| `edit_file` | edit a file |
| `delete` | delete a file or directory (directories recursively) |
| `add_plugin` | add a [plugin](plugins.md) to the session and the project; the card says what it is, which MCP servers it starts, and when Julia starts again for it |
| `use_page` | use a website in the [desktop app](desktop.md); a page of your own project, or one served on this computer, does not ask |
| `mcp__<server>__<tool>` | call a tool of another program |

When the agent calls a gated tool, the session's approval mode decides
whether the call needs a person. If it does, the turn pauses, the call (tool
name and arguments) is shown as an approval card, and the turn goes on with
your decision. Calls the mode allows run without a pause, so a card only ever
holds what needs a decision. Typing a reply instead of choosing declines the
request and gives the agent your text as the reason. When several requests
are pending at once, the card shows them all and one decision answers every
one. A [subagent](subagents.md)'s call is gated as the agent's own, and its card
names the subagent. Every request and decision is recorded in the trace (`hitl_request`,
`hitl_response`).

A question the agent asks you (`ask_user`) is no approval: it is put to you in every mode,
`auto` too, since only you can answer it ([questions](studies.md#questions-and-next-steps)).

A card that holds only edits to files inside the workspace offers "always
allow file edits" for the rest of the session, and one that holds only calls to
one MCP server or for one website offers "always allow" for that. Nothing else can be
always allowed: each shell command and each delete gets its own prompt, and so
does an edit to a file outside the workspace. One of your own MCP servers can
be allowed in every session too (`makker mcp allow <name>`). A server from a
folder's `.mcp.json` can be allowed for a session only: the same name in
another folder is another program.

## Modes

| Mode | Behavior |
|---|---|
| `ask` (default) | prompt for all of them |
| `workspace` ("accept edits") | allow `write_file`/`edit_file` inside the workspace; prompt for the rest |
| `auto` | allow all |

Set it at launch (`--approval-mode`), with `/approval-mode` in the TUI and
web UI, or cycle with `Shift+Tab` in the TUI. The web UI names the mode under
the message box, beside the model, and a click there changes it for that
session. A session starts in the mode Makker was launched with, else in the one
saved in the web UI's **Settings**. A folder never sets it, so a
folder from someone else can't turn approval off.
A change applies from the agent's next tool call, mid-turn included, and
`/approval-mode` or the web UI's menu resumes a pending approval the new mode
allows at once.
`Shift+Tab` leaves the card on screen for you to answer, since cycling from
"accept edits" back to "default" passes through `auto`. Headless runs cannot
prompt, so a gated call under `ask` ends the turn with an error; scripts and
the bench run with `auto`.

A card left unanswered when Makker stops is shown again when the session is
resumed, and is answered as it was shown, whatever mode Makker was started in
this time: a call you reject does not run. "Always allow" is not kept with a
session. A resumed one starts in the mode a new one does, or in the one you chose
in it if that asks more: a chat you set to `ask` does not come back in `auto`.

## What approval is not

Approval is a review checkpoint for visible side effects, not a security
boundary. Three honest limits:

- The REPL tools (`run_julia`, `run_python`, `plot_julia`) are not gated.
  Running code is the agent's core job (a simulation can read and write
  files and use the network like any program), so gating it would mean
  approving every working step. The design trusts the REPLs the way it
  trusts the user's own.
- `remember` and `show` write without asking. `remember` saves or updates a note in
  the project's [memory](memory.md), which later sessions read, and writes nowhere
  else. `show` can put the steps a page links to, with the session's own files they ran,
  at the end of that page's file ([studies](studies.md#to-keep-or-send)).
- Approval inspects intent, not effect. You approve the command the agent
  *says* it will run. A reviewer skimming `execute` arguments is the
  protection, and that protection is only as good as the attention given.

The consequence: approval is the right tool for supervising an interactive
session you are watching. For unattended runs, the protection that matters
is *where the process runs*, not which tools are gated.

## Isolation for unattended runs

`--approval-mode auto` hands the agent its full toolset without review, so
match the blast radius to the trust level:

- Bench and CI runs of the bundled task suites are our own prompts against
  major-provider models, where the practical risk is accidental damage, not
  malice. CI runners are ephemeral VMs, which is already strong isolation,
  so scheduled bench runs belong there.
- On a workstation, prefer a dedicated workspace directory and
  `--ephemeral-memory`, and remember the shell is not confined to the
  workspace.
- For adversarial evaluation tiers, third-party task packs, or any prompt
  you did not write, run the whole invocation in a container or VM. That
  is the boundary that actually contains a destructive command.

See [evaluation](evaluation.md) for how the bench applies this.
