# Turns

A turn is the unit of interaction: one user prompt in, one assistant
answer out, with any number of model calls and tool calls in between. The
agent loop keeps going (model proposes tool calls, tools run, results
feed back) until the model answers without requesting tools, or a gated
tool needs approval.

Everything that runs the agent funnels through one class,
`TurnRunner` (`agent/turns.py`): the TUI, the headless CLI, the web
server, the live smoke test, and the eval solver. That is deliberate:
there is exactly one place where a turn's streaming, interrupts, and
trace bookkeeping are defined, so every interface and the bench exercise
the same behavior. One level up, `SessionHost.drive_turn`
(`session_host.py`) wraps the runner with what every front end shares:
it applies a change of plugins that waited for the turn, resumes past
interrupts the approval mode or the session allowlist already permits,
and keeps a copy of the pictures the replies link.

## Anatomy of a turn

```
run_prompt(prompt)
  └─ agent.astream(...)               the deepagents/langgraph loop
       ├─ model call ── tool calls ── tool results ── model call ── ...
       └─ final assistant message (or an approval interrupt)
  returns TurnRunResult(messages, interrupts)
```

The runner reads the graph's stream as one ordered sequence and turns each part
into the `Turn*` events the front ends render. They know only those events, so
langgraph's stream is a matter for one class, `_TurnReader`. It reads three
kinds of part:

- `messages`: what the graph's nodes write. Only the `model` node's messages are
  the assistant's visible output (text and reasoning deltas, forwarded to the UI
  as they arrive). Tool results and what middleware writes are not rendered here:
  that would paste raw tool output into the chat as if the assistant had typed it.
- `custom`: the tool calls as they run. The `ToolEvents` middleware
  (`agent/tool_events.py`) puts each call's start, live output and end on the
  stream. It sits around the trace recorder, so a front end hears the same result,
  with the same status, that the trace holds. The live output of `run_julia` and
  `run_python` reaches the front end this way while a long call runs. A reply that
  breaks off is ended here too (`agent/replies.py`), so that a new attempt is shown
  apart from it. What a [subagent](subagents.md) does comes here as its recorder
  (`SubagentRecorder`) writes it to the trace, between the start and the end of the
  `task` call it works for, and reaches the front ends as `TurnSubagentEvent`s.
- `values`: the conversation after each step. The model's finished reply, with the
  calls it asks for, is read from here, and so is an approval that paused the
  graph: the result then carries the pending requests instead of a final answer.

Events come in the order things happen. Of the calls the model makes in one reply,
those that only read run together, and so do subagents. Any other call waits for the
ones before it (`agent/call_order.py`), so a script is written before it runs. A turn
that is stopped, or whose front end fails, closes the stream first, so no tool is left
running. The results of the calls that had finished by then stay in the conversation,
and the model is told at the next message that the others did not complete. The web
server ends a stopped turn in the background: the page shows that it is stopping until
a slow call has ended.

## How a reply is kept

Each provider writes a reply in blocks of its own. The `Replies` middleware
(`agent/replies.py`) keeps every finished reply in LangChain's standard content
blocks instead, so that a chat can go on with another provider's model, and a
compaction counts the reasoning whichever provider wrote it.

It also reads the text of each tool call as the model writes it. LangChain makes
arguments of any text it can close off, so a call that was cut short would run
with half of its code. Such a call is marked invalid and does not run, and the
agent is asked to write it again (`agent/recovery.py`). Subagents have the same
middleware, so half a call does not run there either.

Each request has the results of a reply in the order of its calls. Gemini is not told
which call a result is for, and a stopped or partly rejected step would otherwise
have them in another order.

## Messages sent during a turn

What the user sends while a turn runs goes into the session's queue
(`message_queue.py`), which the TUI and the web server share. A message for the
agent's next step is taken up by a middleware (`agent/queued.py`) before the
next model call, when every tool call of the step has its result: it joins the
conversation as a user message, with a line that says it was sent during the
work. Without that line, models answered the message and dropped the task they
were on. Messages for the same step join as one, and one that comes before the
turn's first model call is added to the prompt: of two user messages in a row, a
model may answer only the last. A long REPL call or `wait_job` would keep the
message waiting, so it ends the wait (not the work, which goes on as a
[job](jobs.md)).

The user can also have a message read at once (`SessionHost.send_now`). A wait for
Julia, Python or a job then ends without the few seconds it is otherwise given to
finish. If the agent does something else, such as think or run a shell command, the
turn is stopped and the message starts the next one. Its line asks the agent to do
again what was cut off: without that, models reported the call as failed.

A message for after the turn, and a command that needs the agent at rest,
stay in the queue until the turn has ended. The front end then carries out the
commands and starts the next turn with the first message. A turn that is
stopped or fails hands the messages back to the user, and so does a command that
could not be done.

## Approval round-trips

A turn that hits a gated tool returns with `interrupts` set. The caller
shows the request and resumes with the decision:

```python
result = await host.drive_turn(lambda: host.runner.run_prompt(prompt))
if result.interrupts:  # only interrupts the policy could not answer itself
    decision = ask_the_user(result.interrupts)
    result = await host.drive_turn(lambda: host.runner.resume(decision))
```

A question the agent asks with `ask_user` (`agent/ask.py`) pauses the turn the same
way. The caller puts the answers in `Session.answers` and resumes with an approval:
the tool runs, and returns them. A question left without an answer was skipped, or a
message sent instead waits in `Session.queue` for the agent's next step, and the tool says
which. In a session where nobody can answer, the tool does not pause; it tells the agent
to choose.

Resume re-enters the same graph thread, which is why the agent is built
with a checkpointer: conversation state persists across the pause. The
TUI and the web UI drive this loop interactively. `makker run` stops with
exit code 3 when a turn pauses, because there is nobody to ask, and the eval
solver, which runs in `auto`, treats an interrupt as a failed sample. See
[approval and safety](approval.md).

## After the turn

`SessionHost.suggest_next` writes the card with [next steps](studies.md#questions-and-next-steps)
once a turn has ended (`agent/next_steps.py`): a small call to the session's model, which
gets what the user asked and the reply, and nothing of it reaches the conversation. It is
made for a turn that ran something, in a session with a person at it, and not when a
message waits. The next turn ends it, so that a model that takes one call at a time, as in
Ollama, answers the user first. Where nothing useful follows it answers with no requests,
and there is no card.

## The trace contract

The runner owns the turn's bookkeeping so call sites cannot forget it: it
records `message_user` when a prompt enters, `hitl_request` when a turn
pauses for approval, and `hitl_response` when a resume carries a decision. Everything in between (assistant messages,
reasoning, tool calls and results, token usage) is recorded by the trace
middleware as it happens (see [the trace database](trace.md)). One turn
therefore reads back from the trace as: `message_user`, then alternating
`tool_call`/`tool_result` and `message_*` events, ending in the final
`message_assistant`.

## Boundaries

State that outlives a turn lives elsewhere by design: conversation history
in the checkpointer, knowledge in [memory](memory.md), results in the
workspace and the trace. A turn itself is stateless plumbing, which is
what makes it equally usable from a chat UI, a one-shot CLI call, and an
eval harness.
