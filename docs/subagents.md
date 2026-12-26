# Subagents

A subagent is a second agent that the first one hands a task to. It works on
that task in a conversation of its own and answers with one report, so what it
reads and tries on the way does not fill the chat. Every session has one, and
there is nothing to turn on.

Ask for it in your own words: "have a subagent find out how the wells are set up
in that example", or "use a subagent for each of the three cases". The agent
also uses one on its own when a task takes much reading to arrive at a short
answer, or when independent tasks can go on at the same time.

## What you see

- **Web UI**: a line in the chat for each subagent at work, with what it does
  now and, small, the figures it made. The [overview](web-ui.md) lists them under **Subagents**, and its button
  counts those at work while the panel is closed. A click on one opens it beside
  the chat: its task, its steps and replies as they come, and its report.
- **TUI**: the subagent is one step. While it works, its calls show under the
  prompt's status line. The finished step opens on its task and its report.
- **Transcripts**: its steps are inside the call it worked for.

## How it works

The agent starts a subagent with the `task` tool (deepagents'), which carries the
whole task: a subagent sees nothing of the chat. Several calls in one reply run
at the same time. The agent waits for the reports, so a subagent never outlives
the turn, and stopping the turn stops them all. So does **Send now** on a message
that waits. Left to wait, the message reaches the agent once the subagents have
ended. For work that should go on beside the chat there are [jobs](jobs.md).

A subagent has the agent's model, tools, skills and
[MCP servers](mcp-servers.md), and works in the same folder. Its Julia and Python
REPLs are its own (`agent/subagent_repls.py`), so several run code at the same
time, and none sees or changes another's variables, or the agent's. Data goes
between them in files, and the agent has the report. A REPL starts the first time
its subagent runs code in it, on the project's environment with the packages the
session's REPL has, and closes when the subagent has reported or is stopped. It
stays while the subagent waits for an approval, and until a long call in it that
became a [job](jobs.md) has ended.

A Julia process takes one to two gigabytes. A subagent's runs on up to four
threads, and as many run at once as there are times four cores and four gigabytes
of memory, always at least one. A subagent that comes later waits for its turn.
Python has no such limit.

A subagent does not have the tools that change the session for everyone in it
(adding or removing a plugin), live figures (`plot_julia`; a figure `run_julia`
shows comes back as a picture), `remember`, the plan, or subagents of its own.

[Approval](approval.md) is the same as for the agent: a call that needs it pauses
the turn, and the card names the subagent that asks. Decline it, and the
subagent hears so and goes on. With several at work, the card comes once the
others have finished or wait for an approval too.

## Adding your own

A `Plugin` made in Python can add subagents, for a part of the work that needs
instructions of its own (`subagents`; see
[extending Makker](extending-for-your-application.md#add-tools-skills-subagents-and-prompt-text)).
Each is a function that takes the session and returns a deepagents subagent
spec:

```python
def reviewer(session):
    return {
        "name": "reviewer",
        "description": "Checks a finished script for errors in units and signs.",
        "system_prompt": "You review simulation scripts. Report each error with its line.",
    }


plugin = Plugin(name="review", subagents=(reviewer,))
```

It has the session's tools unless the spec names others (`tools`), and the
session's model unless it names one (`model`). One named `general-purpose` takes
the place of Makker's own. A spec with `mode: "fork"` (a subagent that carries on
from the chat) is refused.
