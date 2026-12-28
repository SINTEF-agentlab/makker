# The trace database

Every session appends its events to `trace.sqlite` in the session state
directory. The trace is the system's source of truth for what happened:
transcripts are renderings of it, eval scorers grade against it, and
[session review](review.md) reads it. The model never sees it.

## Schema

One table, append-only, WAL mode (`trace/log.py`):

```sql
CREATE TABLE events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp    TEXT NOT NULL,      -- UTC ISO-8601
    kind         TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
```

Payloads are JSON, so new event kinds and new fields are additive: no
migrations, and old traces stay readable. The `TraceLog` class is the
writer and reader API, though plain `sqlite3` works too. Kind names live
in `trace/schema.py`; writers and readers import the constants rather
than restating the strings, and the table below is the payload contract.

## Event kinds

| Kind | Written by | Payload |
|---|---|---|
| `session_start` | `Session.create` | `session_id`, `plugins` (the plugins it starts with; a trace from before plugins has `simulator`) |
| `session_resume` | `Session.resume` | `session_id`, `plugins` |
| `session_title` | `Session.adopt_title`, `Session.retitle` | `session_id`, `title` (from the first prompt, then a model's title or a rename) |
| `session_end` | `Session.finalize` | none |
| `repl_restart` | the session's REPLs | `name` (`Julia` or `Python`): it was started again while the session went on, by the agent, the user or Makker, so its variables from before are gone |
| `repl_setup` | the session's REPLs | `name`; `began` (seconds since the epoch), `took` (seconds) and `status` (`done`, `error` or `stopped`) of one time it got ready, and `log`, its steps with what was printed in each, up to the last 1000 lines. Recorded once it has ended |
| `message_user` | `TurnRunner` | `content`; `note` is true for an action the front end recorded on the user's side (a replayed plot), which a reopened chat does not show as the user's; `joined` is true for a message that joined a running turn |
| `message_reasoning` | recorder middleware | `content` (the model's reasoning text) |
| `message_assistant` | recorder middleware | `content` |
| `model_usage` | recorder middleware | `input_tokens`, `output_tokens`, `total_tokens`, provider detail fields, and `context`: what the request held, part by part (`parts`: system prompt, tool definitions, skills index, memory, summary, user, assistant, tool results; they add up to input plus output), and its `largest` tool results |
| `model` | agent builder (session start, resume, model switch) | `model`, `window` and `window_source` (`provider`, `ollama` or `assumed`), `compact_at` (the context size at which automatic compaction runs), `offload_at` (the size at which older tool results start moving to files), `settings` (the reasoning and output settings the model was built with) |
| `context_offload` | offload middleware | `count` (older tool results moved to files to free context), `freed_tokens` (about how many tokens that freed) |
| `context_compaction` | summarization middleware / `/compact` | `summarized`, `kept` (message counts, null when unknown), `offloaded`, `manual`, `cutoff` (the compaction's position in the checkpointed messages; it only grows, so each compaction is recorded once), `freed_tokens` (about how much smaller the summary made the context) |
| `turn_no_reply` | `TurnRunner` | none (the turn ended on a model reply with no text and no tool call) |
| `tool_call` | recorder middleware | `id`, `name`, `args` |
| `tool_result` | recorder middleware | `tool_call_id`, `name`, `content`, `status` |
| `subagent` | subagent recorder middleware | `task` (the `id` of the `task` call the subagent works for), and the `kind` and `payload` of what it did: a `message_reasoning`, `message_assistant`, `model_usage`, `tool_call`, `tool_result`, `repl_restart` or `repl_setup`, as in this table |
| `hitl_request` | `TurnRunner` | the pending tool call awaiting approval |
| `hitl_response` | `TurnRunner` | `interrupt_id`, the decision payload; its type is `stopped` when the turn was stopped instead |
| `artifact` | `plot_julia` / `recapture_julia_plot` / `show` / a figure in `run_python` or `run_julia` / an MCP tool that returns a picture or file / a picture a reply links | `path` (relative to the session output dir), `mime`, `caption`, `tool_call_id`, `task` (for a subagent's call, the `id` of the `task` call it works for), `format`, `kind` (`plot` and `page` are pinned in the side panel, as is `report`, which only older sessions have; `step` stays beside its call; `snapshot` shows in the conversation; `linked` is the copy of a picture a reply links; see [pictures and views](pictures.md)), `size_px`, `dpi`, `slot`, `source_code`, `poster` (thumbnail for an interactive plot), `live_url`, `linked_from` (the file a shown or linked picture was copied from) |
| `next_steps` | `SessionHost` | `stands` (where the work stands after the turn) and `requests` (what could follow), as the card under the reply shows them |
| `upload` | web server | `path` of a file the user uploaded into the workspace |
| `ui` | a plugin's user-interface tool | `action` and `payload`, forwarded to the front end as a `ui` message |
| `ui_event` | web server | `payload` of an interaction the front end reported (recorded for later analysis) |
| `host_context` | web server | `session_id` and the `context` object the embedding application had selected, recorded each time it is adopted or changes (the system prompt only ever states the current one, so this is where the earlier selections survive) |
| `mcp_servers` | session start | `servers`: one per configured MCP server, with `name`, `origin` (`user`, `project`, `launch`, `plugin`), `transport`, `state` (`connected`, `failed`, `not configured`, `off`, `not trusted`), `detail` (why it did not start), `tools` (their names as the server gives them), `server` (the name and version it reported), `tokens` (about how much of the context their descriptions take) and `digest` (a hash of its entry); `window`, the model's context window when they take some |
| `plugins` | `SessionHost.change_plugins` | `plugins` (the session's list after the change), `added`, `removed`, `by` (`user` or `agent`) |
| `job` | `jobs.manager.Jobs` | `event` (`started`, or `ended` once the session sees that it has), `id`, `title`, `command`, `state`, `cores`, `keep`, and for one that ended `code` and `seconds`. Commands only: a REPL call that became a job is in its tool call |
| `eval_target` | eval solver | `expected` golden answer for an eval session |
| `eval_result` | `makker eval`, after scoring | `passed`, `task`, `scores` |

The recorder is an agent middleware (`trace/recorder.py`), so it observes
the same stream the model produces: every model turn and every tool
round-trip, including tool errors (a raised tool exception is recorded as
an error result, not lost).

A subagent's events are wrapped in `subagent` events, so that a reader of the
agent's own calls, replies and token use never takes a subagent's for them.
`trace/subagents.py` unwraps them: `with_subagents` for all that was done in a
session in order, `by_task` for each subagent's own events.

`artifact` ties every figure to the exact code that produced it. What was tried
and what an answer rests on is not recorded as such: it is written from the trace
when somebody asks for it (see below).

## Consumers

- `makker transcript` renders the trace as HTML or markdown, with
  `--bundle` zipping the referenced artifacts alongside.
- [Studies](studies.md): what was tried and what the answer rests on, the agent's
  `history`, and the steps put in a page it writes. `trace/steps.py` reads a trace as numbered steps
  for all three; a step's number is the id of its event.
- Eval scorers read tool calls, arguments and artifacts to
  verify the agent did the work it claims
  ([evaluation](evaluation.md)).
- [Session review](review.md) reads the rendered session, and checks
  the numbers the agent typed against what it was shown.
- `model_usage` events make token cost per turn and per workflow
  measurable in real sessions, not just eval runs.

## Reading one

```python
from makker.trace import TraceLog

with TraceLog.open_readonly(path_to_trace) as log:
    for event in log.iter_events():
        print(event.timestamp, event.kind, event.payload)
```

`open_readonly` inspects a trace without touching it (no schema creation,
no journal-mode change), which is the right way to read another session's
file, possibly one still being written.

Traces live under the state home, at
`workspaces/<hash>/sessions/<id>/trace.sqlite` (see
[configuration](configuration.md)), and are plain files: copy one next to a
bug report and the whole session comes with it.
