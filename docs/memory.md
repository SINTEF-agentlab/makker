# Memory

Memory is how a workspace gets smarter over time without retraining
anything: a small set of markdown notes the agent maintains itself,
persisted across sessions.

## The model: an index plus notes

Memory lives in a real directory under the state home, keyed by workspace
(`workspaces/<hash>/memory/`; the agent reads and edits the files at their
real paths, and you can open them directly). It has one structural rule:

- `MEMORY.md` is the index. It is loaded into the system prompt of every
  session, so its contents are always visible. It holds one line per note:
  a link and a hook for when the note matters.
- Every fact is its own markdown file next to the index, read on demand
  with `read_file` and edited with the ordinary file tools.

This is the same progressive-disclosure shape as skills: the model always
knows what it knows (the index), and pays context for a note only when it
is relevant. A fat always-loaded memory file would crowd the context,
while an index of one-liners stays cheap at any size.

## How it gets written

The agent writes memory through the `remember` tool, which saves a note and
indexes it. If there is already a note with that title, the agent is shown it
and replaces it only by saying so. None of this asks you first; editing or
deleting a note with the file tools does. The agent is prompted to record
durable, non-obvious facts: a user preference, a quirk of this workspace's
data, a hard-won fix. If the agent keeps re-learning something, ask it to
remember the fact, then check what it wrote. Memory is plain markdown, and
editing it by hand is fine. `/memory` shows the index and the notes (in the
web UI, in the canvas). In the TUI,
`/memory <note>` prints one, and `/memory edit [note]` opens it in your
editor: `$VISUAL`/`$EDITOR` if set, else a platform default (nano/vim/vi on
Unix, Notepad on Windows). The agent sees the edit from its next turn.

A note of caution that applies to any self-written memory: notes reflect
what was true when written. The agent is instructed to verify stale-looking
claims (a path, an API) before acting on them.

## Scope

- Per workspace: the state home hashes the workspace path, so each project
  folder has independent memory. There is no memory shared across projects.
- `--ephemeral-memory` swaps in a throwaway directory: nothing read from or
  written to the real memory. Evaluation runs use this so they cannot learn
  from each other. It is also the right flag for one-off experiments.

## Memory versus skills

Both are markdown the model reads, but they answer different questions.
Skills are how to do a kind of task: the ones Makker ships, and the user's own
(see [Skills](skills.md)). Memory is what this workspace's agent has learned
about this project and this user. A memory note that turns into a method worth
repeating belongs in one of the user's skills; one that is true for every user
belongs in a bundled skill (see [improving the agent](improving-the-agent.md)).
