# The server interface

Makker runs the same agent behind a command line and a terminal UI. The
server interface adds a third way to reach it: a network service that lets a
webapp, or any other graphical application, drive a session over HTTP and
WebSocket. It is how a non-expert works with the agent through a graphical app,
and how an existing application such as a simulator viewer or a dashboard gains a
conversational, tool-using assistant.

The server does not contain a second copy of the agent. It reuses the same
session core that the command line and the terminal UI run on (see
[architecture](architecture.md)), so the agent behaves the same way whichever
front end is attached. A front end only has to speak the HTTP and WebSocket
contract described here, so it can be written in any language with any framework.

```mermaid
flowchart LR
    FE["Front end (webapp or GUI)"]
    subgraph server [makker server]
        direction TB
        REST["REST: sessions, models, artifacts"]
        WS["WebSocket: live turn stream and UI control"]
        SESS["Agent session, the same core as the CLI and TUI"]
    end
    REPLS["Julia and Python REPLs"]
    FE -->|create, resume, fetch| REST
    FE <-->|prompt, events, approvals| WS
    REST --> SESS
    WS --> SESS
    SESS --> REPLS
```

## The web UI

`makker`, run with no command, starts the server with a built-in web app:
the chat interface Makker is normally used through (`makker web` is the
same command). The web stack ships in the core install, so nothing extra is
needed. Name a plugin and open the browser:

```
makker --plugin jutuldarcy
```

Open <http://127.0.0.1:8742>. Type a task and watch the agent stream its reply,
run tools, and return plots, with the same session core behind it as every other
interface.

![The web UI: the chat in the middle, an interactive 3D view in the side panel
on the right.](images/hero-light.jpg#only-light)
![The web UI: the chat in the middle, an interactive 3D view in the side panel
on the right.](images/hero-dark.jpg#only-dark)

The server starts in **one folder**, the same way the command line does: its
launch directory (or `--workspace`). A new session there starts with the
folder's list of plugins, which `--plugin` adds to; the list is read at each new
session, and a session keeps its own list after that. Every session in that
folder uses the folder's Julia and Python environments.

A session can also run in **another folder**: a project. `POST /sessions` takes
a `workspace`, and the session then has that folder's own plugins,
environments, files and memory. The folders with sessions are listed by
`GET /projects`. A stored session is found by its id in whichever project has
it, so resuming, renaming or deleting one needs no folder. The requests that
describe a folder (`/start`, `/models`, `/sessions/history`)
take `?workspace=` for a project other than the server's own. A server started
in the home folder has no folder of its own: `needs_folder` is true in
`GET /projects`, and a session needs a `workspace`.

The bundled UI ships prebuilt inside the Python package; see
[the web UI](web-ui.md) for what it shows, how it is built and how to add a
canvas panel. It uses nothing but the protocol below, so an application that
needs its own front-end stack can code against the same contract.

## Running a session

A front end starts by creating a session over REST. Creating a session chooses
the model and the approval policy (see [approval and safety](approval.md)), starts
with the folder's list of plugins (after adding those the request's `plugins`
names to it), and returns a session id. The create request can
also carry declarative tool specs, so an application in any language gives the
agent its own operations without a Python plug-in (see
[building your application](extending-for-your-application.md)). An earlier
session can be reopened by id, because conversation state is kept per session.
If the session is still live on the server, resume reattaches to it with its
REPL state intact; if it has since been closed, resume starts it again from disk
(the conversation and files return, the REPLs' state does not) on the model the
session last ran, unless the request names one. The response's
`kernel_restarted` flag says which happened. Each session is named from its
first prompt and, once the first turn finishes, given a short title a model
writes (the first-prompt name stands if that call fails). The bundled UI lists
sessions in its sidebar.

Once a session exists, the front end opens a WebSocket to it. That socket carries
the live, two-way exchange of a turn. The front end sends the user's prompt, and
the server streams the reply back as it is produced: assistant text, reasoning,
and each tool call as it starts and finishes. When the agent needs approval to
run a tool that has side effects, the server sends an approval request and waits
for the front end to send a decision. The front end can also cancel a running
turn.

A turn belongs to the session, not to the socket that started it: closing the
socket (switching chats, a dropped connection, a closed tab) leaves it running,
and only a cancel stops it. So every connection opens with a `snapshot` of the
session: the whole conversation replayed (text, reasoning, tool calls and their
results, and views), and, while a turn is running, everything that turn has sent
so far. A front end that applies it shows the session exactly as one that never
left, then follows the turn live. One socket at a time may hold a session; a
second is refused while the first is open.

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/sessions` | Create a session and return its id (optionally with the host app's `tools` and `host_context`). `workspace` names the project it runs in; the server's own folder when left out. `plugins` names plugins to put on that project's list before the session starts, as `makker plugins add` does (400 for a name that is nothing) |
| `GET` | `/sessions` | List live session ids |
| `GET` | `/sessions/history` | List resumable sessions on disk (title, time, the `plugins` each started with): the server's own folder's, or with `?workspace=` a project's |
| `GET` | `/projects` | The folders with sessions: the server's own first (`launch`), then the others, the one used last first. Each has `path` and `name` |
| `POST` | `/projects` | Put a folder on the list: `{"path"}`, a full path to a folder that exists, or with `"create": true` to one that does not and is made. The home folder is refused |
| `DELETE` | `/projects?path=` | Take a folder off the list. Its sessions and files stay |
| `GET` | `/projects/archive?path=` | A listed project's files as one zip, without its `.makker/python-env`, `.git`, `.env`, `.env.*` and `.mcp.json` |
| `GET` | `/folders?prefix=` | The folders a path typed so far can go on to, for a path field: `/data/re` gives the folders of `/data` whose names start with `re` |
| `POST` | `/sessions/{id}/resume` | Reopen an earlier session (reattaches if still live, else starts it again from disk; `kernel_restarted` says which) |
| `DELETE` | `/sessions/{id}` | Close a live session; its record stays and can be resumed. Answers 409 while a connection holds it, a turn runs or its jobs still run. `?force=true` is the user stopping it: a running turn is cancelled first, its jobs end with it, and only a connection that still holds it gives the 409 |
| `PATCH` | `/sessions/history/{id}` | Rename a session, live or not: `{"title"}` |
| `DELETE` | `/sessions/history/{id}` | Delete a session's record, closing it first if it is live. What it wrote under the project's output folder stays |
| `GET` | `/sessions/{id}/messages` | The full conversation (text, reasoning, tool calls and results, views), replayed as a connection's `snapshot` gives it |
| `GET` | `/sessions/{id}/artifacts/{path}` | Fetch a file the session produced |
| `GET` | `/sessions/{id}/picture?path=` | A picture or a film a reply links to (`![…](out/plot.png)`), by the path the agent wrote: under the workspace, or a full path. The session's kept copy once the file is gone |
| `GET` | `/sessions/{id}/file?path=` | A file a reply links to (`[the script](src/fit.py)`), by the path the agent wrote, as plain text of up to 2 MB. A page the agent wrote is read, not run |
| `GET` | `/sessions/{id}/download?path=` | The same file as it is, of any kind and size, for the user to keep |
| `GET` | `/sessions/{id}/where?path=` | Its full `path` on the server's machine, for the desktop app to open it |
| `GET` | `/sessions/{id}/files?dir=` | One folder of the project for the file tree, by its path under the project folder (none for the folder itself): `entries` of `name`, `dir` and `changed` (written since the session started), folders first, up to 500, and `more` for how many were left out. Hidden entries are not listed, and nothing outside the project folder but what a link in it leads to |
| `GET` | `/sessions/{id}/study` | The [study](studies.md) the session is, as it was last written: `study` (`null` before the first time), `behind`, whether the session went on since, `writing`, whether it is being written now, `problem`, why the last writing failed (else `null`), and `local`, whether the session's model runs on this computer, which takes minutes for it. `study` has `question`, `answer`, `parts` (each `id`, `question`, `from`, `measures`, `answer`, `pictures`, the numbers of those to show with it, and `tries`, each with `id`, `name`, `from`, `values`, a number for each measure, `numbers`, the same as they are shown, `outcome`, `why`, `picture` and `steps`), `assumptions` (`id`, `what`, `by`, `why`, `effect`, `steps`), `open` (each `question` and `by`, whether the `agent` or the `user` can settle it), and by number the `steps` (`kind`, `call`, `task`, `said`) and `pictures` (`title`, `url`) they name. While one is written from the start, it is what has come so far |
| `POST` | `/sessions/{id}/study` | Begin to bring it up to date with the session, or with `?anew=true` to write it again from the whole of it: one call to the session's model, a few seconds to a minute. It answers at once, as the `GET` does; ask that again until `writing` is false |
| `GET` | `/sessions/{id}/study/page` | The study as it was last written, as one HTML file: what was tried, the assumptions, the pictures and the steps they name. `404` before the first time |
| `GET` | `/sessions/{id}/transcript` | The transcript as a download (`?format=html` or `md`), or with `?view=true` as a page to read |
| `GET` | `/sessions/{id}/archive` | The session as one zip: its transcript as HTML and Markdown, and what it made |
| `GET` | `/sessions/{id}/memory` | The session's workspace memory, as a page |
| `POST` | `/sessions/{id}/upload` | Add a file to the session workspace (`uploads/<name>`) |
| `GET` | `/sessions/{id}/skills` | The skills for the session's folder and plugins: `folders` (each `label`, `path`, `scope`) and `skills` (each `name`, `description`, `source`, `scope`, `path`, `enabled`, `error`, `problems`, `replaced_by`, `replaces`, `model_invocable`). Every change below answers with this list |
| `GET` | `/sessions/{id}/skills/{name}/page` | A skill's `SKILL.md` as a page; `?source=` picks one of several of that name |
| `POST` | `/sessions/{id}/skills` | Write a new skill: `{"name", "description", "body", "scope"}`, `scope` `user` or `project` |
| `POST` | `/sessions/{id}/skills/upload` | Install the skill(s) in an uploaded `.zip`, or a `SKILL.md` (multipart `file`, form field `scope`) |
| `PATCH` | `/sessions/{id}/skills/{name}` | Turn a skill on or off, `{"enabled"}`, in every folder |
| `DELETE` | `/sessions/{id}/skills/{name}?scope=` | Delete one of the user's own skills from the user's folder (`user`, the default) or the project's (`project`) |
| `GET` | `/sessions/{id}/plugins` | The [plugins](plugins.md) the session can work with: `plugins` (each `name`, `label`, `description`, `origin`, `on`, a `note` when another plugin brings it or its switch counts from another session, and for one that is on its `needs` (`what`, `ready`, `optional`, `detail`) and `servers`), `problems` (entries that name nothing), `repls` (each of the session's REPLs, its `name`, the `environment` the agent started it on, `null` for the project's, and whether it is `running`), and `changing`, the change under way (`null` when none is): the `name` it was asked with, and `on`, whether it turns the plugin on |
| `POST` | `/sessions/{id}/plugins` | Turn one on or off: `{"name", "on"}`, `name` a plugin's name or a folder's path. Answers with the list. It rebuilds the agent, at once or, while a turn runs, when the turn ends (`plugins_changed`), so it answers 409 while an approval waits or another change is under way, and 400 for a name that is nothing |
| `GET` | `/sessions/{id}/jobs` | The session's [jobs](jobs.md), newest first: `enabled` (false where the session keeps none) and `jobs` (each `id`, `kind` (`process` or `eval`), `title`, `command`, `state`, `elapsed` as text, `cores`, and for a call in the agent's own REPL its name as `repl`) |
| `GET` | `/sessions/{id}/jobs/{job}` | One job, with the end of its `output` |
| `POST` | `/sessions/{id}/jobs/{job}/stop` | Stop a command that runs or waits its turn. Answers with the job; 409 for a call in the session, which its chat stops |
| `GET` | `/sessions/{id}/mcp` | The [MCP servers](mcp-servers.md) for the session's folder: `servers` (each `name`, `origin`, `transport`, `target`, `config` (the entry), `digest`, `enabled`, `trusted`, `allowed`, and how it fared in this session: `state`, `detail`, `tools`, empty when its entry changed since), `off` (the session started without them), `problem` (a file that could not be read) and `files`. Every change below answers with this list |
| `POST` | `/sessions/{id}/mcp` | Add a server: `{"name", "config", "scope"}`, `config` an `mcpServers` entry, `scope` `user` or `project` |
| `PATCH` | `/sessions/{id}/mcp/{name}` | Change a server: any of `{"enabled", "allowed", "trusted"}`. Trusting needs the `digest` of the entry shown (409 when it changed since); allowing a folder's server lasts for the session only |
| `DELETE` | `/sessions/{id}/mcp/{name}?scope=` | Remove a server from the user's (`user`, the default) or the folder's (`project`) file |
| `POST` | `/sessions/{id}/mcp/restart` | Start the servers again. Every change that starts or stops one does this too, which rebuilds the agent around their tools, so it answers 409, with nothing saved, while a turn runs or waits on an approval, or another change is under way; meanwhile a prompt gets an `error` |
| `GET` | `/sessions/{id}/context` | The context view as data: the meter (as in the `context` message), what fills the context part by part, the largest tool results, how many tool results and compactions were moved out, and `compact_percent`, the setting for where compaction runs. The TUI's `/context` renders the same report |
| `GET` | `/models` | List the models that can be selected, newest first per provider, each with `label`, `window` and `local`; `default`, the model a new session starts on; also carries `protocol`, the wire-contract version |
| `GET` | `/models/live` | The same list refreshed from configured provider APIs and the Ollama daemon (best effort; API-listed tool support is unverified) |
| `GET` | `/models/menu?current=` | The model menu's short list: `sections` (pinned, recent, the newest per provider with a key, installed local models) and `pinned` |
| `POST` | `/models/current` | Choose the model new sessions in a project start on, `{"model", "workspace"}` (the server's own folder when `workspace` is left out), saved as a switch in a session saves it. For a choice made before any session runs, such as when the default model has no key |
| `POST` | `/models/pinned` | Pin a model to the top of the menu, or unpin it: `{"model", "pinned"}` |
| `GET` | `/models/settings?model=` | What a model can be set to: `settings` (the saved `effort`, `output`, `context`), and `effort` (levels, default, current), `output` (choices, default) and `context` (sizes from `min` to `max` and `auto`, the size used when none is chosen; for a local model, `local` is true and each size has its memory and whether it stays on the GPU once `measured`), each `null` when the model does not support it |
| `POST` | `/models/settings` | Save a model's settings, `{"model", "effort", "output", "context"}` (an omitted one runs at its default), and return them as `GET` does. A running session picks them up when its agent is rebuilt: send `set_model` with an empty `arg` |
| `POST` | `/models/measure` | Measure a local model's memory at each context size by loading it in Ollama (seconds to a minute, once per model version): `{"model"}`, returned as `GET /models/settings` |
| `GET` | `/settings?workspace=` | What the user's and a project's config files hold (the server's own folder when `workspace` is left out): `file` (the user's), `cores`, `user` (`model`, `approval_mode`, `compact_at`, `julia_threads`, `job_cores`, `max_live_sessions`, `update_check`, `next_steps`, and `computer_use`, `null` on a computer without a desktop), `programs` (each `name`, `used_by`, `path` where it was found, `saved`, and `project`, the path the project's config names) and `project` (`folder`, `file`, `model`, `python`, `python_for` (the plugins that need Python), `sysimage`, `start_model` (the model of a new session there); `null` with no project). Each setting is `{"value", "default", "set_by"}`: the saved value or `null`, what counts without one, and the flag or variable that fixed it at launch. Every change below answers with this |
| `POST` | `/settings?workspace=` | Save any of the `user` settings, by name; `null` goes back to the default. They count from the next session. A running one takes a new `compact_at` when its agent is rebuilt: send `set_model` with an empty `arg` |
| `POST` | `/settings/project?workspace=` | Save any of the project's `model`, `python` and `sysimage` |
| `POST` | `/settings/programs?workspace=` | Save where a program is on this machine, `{"name", "path"}`, or forget it (`"path": null`). The sessions with a plugin that uses it look again (`plugins_changed`). 400 for a path that is no program |
| `GET` | `/models/window` | A model's context window: `window`, `window_source` (`provider`, `ollama` or `assumed`) and `compact_at` |
| `GET` | `/credentials` | Which providers have keys, and whether a shell variable shadows a saved one |
| `POST` | `/credentials` | Save a provider API key |
| `DELETE` | `/credentials/{provider}` | Forget a provider's saved key; one the environment sets is used again |
| `GET` | `/providers` | The OpenAI-compatible endpoints in `providers.toml` (see [your own model server](own-model-server.md)), each with its models and whether its key is set |
| `POST` | `/providers` | Add or replace an endpoint, `{"name", "base_url", "label", "key", "models"}`, and save its key. Only from this computer's own page |
| `POST` | `/providers/models` | The chat models a server lists for a key, `{"base_url", "key"}`. Only from this computer's own page |
| `DELETE` | `/providers/{name}` | Take an endpoint out of `providers.toml`, and forget its key. Only from this computer's own page |
| `GET` | `/ollama` | Where Ollama is looked for (`address`, and the `saved` one or the variable in `set_by`), whether it is `running`, and how many `models` it has |
| `POST` | `/ollama` | Save its address, `{"address"}`, or go back to this machine's own with `null`. Only from this computer's own page |
| `GET` | `/start` | What a project's welcome screen says: `welcome`, the `display_name` and `examples` (starter prompts) of the plugins the project's list names, or general starter prompts when it names none; and `branding`, the name, tagline and examples an installed application puts in their place (`null` without one) |
| `GET` | `/version` | The Makker version and a newer release if the update check knows of one (each `null` when unknown), whether that environment needs updating (`env_update`), and a `boot` id that changes when the server restarts |
| `GET` | `/update` | What an update would do here (newer release, whether this install can upgrade itself and how to otherwise, whether it does so in a separate window, whether this folder's Julia environment is behind), and the output of a running update (`?since=` skips lines already read). A server restarted by an update reports that update's output and outcome as its `job` |
| `POST` | `/update` | Start an update: `{"install": bool, "sysimage": "rebuild" \| "off" \| null}`. Accepted only from this computer's own page; refused (409) while a session is starting, working or has jobs that still run. With `install`, the server restarts into the new version when done. On Windows it exits instead, and a helper in a new console window runs the update and starts the server again there |

## The wire protocol

The WebSocket carries a small set of JSON messages. This is the contract a front
end is written against. It is a direct serialization of the events the agent
already produces, so the live stream never drifts from what the agent does.

Messages from the server to the front end:

| Message | Carries |
| --- | --- |
| `snapshot` | The first message on every connection: `messages`, the conversation replayed as `/sessions/{id}/messages` gives it; `busy`, whether a turn is running; `turn`, the messages that turn has sent so far, to apply as if they had arrived live; `model`, the model the session runs (`null` for the server's default); `approval_mode`, its approval mode (`ask`, `workspace` or `auto`); `context`, its context meter (`null` before an agent was built); and while busy `started_at` and `now`, when the turn began and when the snapshot was sent (epoch ms on the server's clock, as a `tool` message's `at` is); `setups`, a `repl_setup` message for each time a REPL got ready or does now, with all of its log; `queue`, what waits for the agent, as in a `queue` message; and `missed`, the messages with which commands that waited answered while no connection was open, if any |
| `text` | A piece of the assistant's reply |
| `reasoning` | A piece of the assistant's reasoning |
| `tool` | A step in a tool call: composing (the model has begun writing it), requested (with its arguments), started, its output so far (`delta`), finished, or failed (`error`). A replayed one can be `stopped`: its turn ended before it did. One replayed, or kept for a page that attaches mid-turn, carries `at`, when it happened (epoch ms) |
| `subagent` | What a [subagent](subagents.md) said or did, live and replayed: `task`, the `tool_call_id` of the `task` call it works for, and `message`, the `assistant`, `reasoning`, `tool` or `repl_start` message it is in a replayed conversation. The `task` call's own `tool` messages say when the subagent started and ended, and carry its task and report |
| `interrupt` | What the turn waits for: the `actions` that need an approval, each with a markdown `body` that has the detail the terminal shows (the command, a content preview, or the on-disk diff), the decisions allowed, and the `questions` the agent asks the user ([below](#questions-to-the-user)) |
| `interrupt_resolved` | The pending approval was resolved without a decision from this client (a change of mode now allows it): drop its card, the turn is running again |
| `artifact` | A file the session produced, given as a URL, with the `tool_call_id` of the call that made it and, for a subagent's call, the `task` it works for. `kind` `step` is a picture that stays beside that call; `source` is the file a shown picture is a copy of |
| `viz` | A view to pin in the side panel: a plot or a page, given as a URL, with a `poster` (its still picture), and the `tool_call_id` and `task` of its call |
| `popout_ready` | The answer to a popout `replot`: the popup's independent live view URL, or why there is none |
| `refit_done` | The answer to a `refit`: the figure's size now |
| `page` | The agent wants to see or use a page ([below](#pages-the-agent-uses)): an `id`, the page (`file`, the full path of an HTML file it showed, or `url`), and the `script` to run on it, empty for a look |
| `page_stop` | The answer to the last `page` is not waited for any longer: end what its script still does |
| `context` | The context meter: `used` (the last call's input plus output, `null` before the first call), `window` and `window_source`, `compact_at`, `offload_at`, `model`, and `estimated` (something changed since the last call measured it: a compaction or a model switch). Sent after every model call, when a turn ends however it ends, after `/compact` and after a model switch; it can arrive mid-turn |
| `turn_start` | A prompt began a turn, at once or after it waited: its `text`, and the `id` it was sent with |
| `queue` | What waits for the agent, in order, whenever that changes: `items`, each with `id`, `text`, `after` (it waits for the turn to end, not for the next step), `command` (a command, not a message) and `running` (the command is being carried out) |
| `user` | A message that waited joined the running turn: its `text` and `id` |
| `returned` | Messages that waited, taken out of the queue unsent (`text`): put them back in the message box |
| `turn_end` | The turn has finished |
| `next_steps` | A few seconds after a turn, where the work stands (`stands`, a sentence or two) and up to three `requests` that could follow, to send as a prompt when the user picks one. In a replayed conversation it comes last, and only if the user has not gone on since |
| `plugins_changed` | A change of the session's plugins that waited for a turn was applied, at the turn's end or once a stopped turn has ended: read its plugins, skills and MCP servers again |
| `ui` | A command for the front end to apply to its interface |
| `notice` | What came of a command (e.g. `/compact`, `/add-dir`): `text`, and `command`, the command it answers (`host_context` for a change of the application's selection) |
| `note` | A line about the turn to show in the thread, such as a model that stopped without a reply. It does not end the turn |
| `model` | A `set_model` command took effect: the model the session now runs |
| `approval_mode` | A `set_approval` command took effect: the `mode` the session now runs in |
| `repl_start` | A REPL began anew here, live and replayed, so the variables of the calls before it are gone: `name` (`Julia` or `Python`, `null` for both in a session opened again from disk) and for a replayed one, or one kept for a page that attaches mid-turn, `at`, when (epoch ms) |
| `repl_setup` | A REPL gets ready: its environment is made, its packages are installed and compiled, it starts and loads them. Sent every half second while something is new, and once it has ended: `name`; `task`, the call its subagent works for, or `null` for the agent's; `at`, when it began (epoch ms), which tells it from the REPL's other times; `ran`, how long it has taken (ms); `status` (`running`, `done`, `error` or `stopped`); `step`, what it is at (with the last packages by name), with `done` of `total` where that is counted (0 of 0 where not); and `log`, the lines since the last message of it |
| `compaction` | The conversation was compacted to free context: the note to show (`text`) and the trace event's fields. It can arrive mid-turn and does not end the turn |
| `credential_required` | A model switch needs a provider key; the front end collects it, POSTs `/credentials`, and retries |
| `error` | Something went wrong (a bad command, a failed turn, an unknown session): `message`, and for a command that failed its name as `command`. One with a `command` says nothing about a turn, which may have begun since |

Messages from the front end to the server are a prompt, a change to one that waits
(both [below](#messages-sent-during-a-turn)), a
decision to answer the pending approval requests (`approve`, `reject` with an
optional reason, `respond` with a message, or `always_allow`; one decision
answers every pending request), a cancel to stop a running turn, a `call` with the
`id` of one tool call and an `action` (`stop` ends it, `background` ends the agent's
wait for a REPL call or a job, and the turn goes on after either), a command to change a session setting
or run a session action (`set_model`, `set_approval`, `add_dir`, `compact`,
`restart_repl` with `julia` or `python`), a plot replay (`replot`, below), a
re-fit of a live view (`refit`, below), a popout-window close (`popout_closed`),
`typing` when someone begins a message (a chat opened again starts its Julia then),
`pages` and `page_answer` ([below](#pages-the-agent-uses)),
a change to the host application's selection (`host_context`, see
[embedding](#embedding-the-host-applications-selection)), and a user-interface
event, described next. A model switch rebuilds the agent in place, so it
changes mid-session without losing the conversation or the REPLs' state. The
commands other than `set_approval` go through the queue, and wait there for a
running turn to end; the approval mode is read at each tool call, so
`set_approval` is taken at once. A cancel stops a `compact` that is under way; the
other commands go on, and their answer follows.

The bundled UI offers these as slash commands in the composer (see
[the web UI](web-ui.md)), and renders each tool call in a form that fits it: a
plan as a checklist, a file edit as a diff, and so on. None of that is part of
the contract; it is how one front end chooses to present the same stream.

### Questions to the user

The tool `ask_user` pauses the turn as an approval does. Its `interrupt` has
`questions`, each with `question`, `options` (`label`, whose end
`(Recommended)` marks the agent's advice, and `description`; none where only the user
has the answer) and `several`, whether more than one can be chosen. The front end
sends all the answers with one decision, by question, and may leave out one the user
skipped, or did not answer because they sent a message instead:

```json
{"type": "decision", "decision": "approve", "answers": {"Which rate should the pump run at?": "50 m³/h"}}
```

An approval and a question that wait together come in one `interrupt`, with `actions`
and `questions`, and one decision answers both. Show both before it is sent: the
bundled UI puts the questions, then shows the approval card, and sends the answers
with what the user decides there. A question's answers count whatever the decision is.

### Pages the agent uses

The tool `use_page` works through the window: a front end that can run a script on the
pages it shows says so with `{"type": "pages"}` after each `snapshot`, and answers each
`page` within 90 seconds:

```json
{"type": "page_answer", "id": 3, "value": "42", "picture": "data:image/png;base64,..."}
```

All but `id` may be left out: `value`, what the script returned, as text; `error`, why it
stopped; `reported`, a list of the errors the page gave meanwhile; `picture`, the page
afterwards; `at`, the address a website is at; and `refused`, instead of all these, why the
page could not be used. A front end that never sends `pages` is not asked, and the agent is
told that no window can show the page. The bundled UI takes a `url` only in the desktop app.

### Messages sent during a turn

A prompt starts a turn when none runs. During a turn it waits: for the agent's
next step, or with `after` for the turn to end. It waits for the turn to end too
while an approval is open, and behind a command. A `cancel` drops an open
approval.

```json
{"type": "prompt", "text": "use metres", "id": "m1"}
{"type": "prompt", "text": "then plot it", "id": "m2", "after": true}
```

The `id` is the front end's own name for the message (the server makes one up
without it). The server's `queue` messages list it while it waits, and `user` or
`turn_start` names it when the agent gets it. Until then the user can change it, with
`{"type": "queued", "id": "m1", "action": "edit"}`: `edit` takes it out of the queue
and answers with `returned`, `remove` drops it, and `now` has the agent read it
at once. For that a wait for Julia, Python or a job ends and the work runs on. If
the agent does something else, the turn is stopped (`turn_end` with `cancelled`)
and the message starts the next one, with the others still waiting. A cancel and a failed turn
send `returned` with every message that waited; the commands stay, and run. A
command that could not be done, such as a switch to a model without a key, returns
the messages behind it.

### Driving the user interface

A graphical application is more than a transcript. The agent often needs to act
on the interface itself: set a parameter, toggle a control, highlight part of a
diagram, or move a map. The user acts on the same interface, and the agent should
be able to take that into account.

This two-way link is the `ui` message and the user-interface event. A tool can
emit a `ui` message, which names an action and carries a payload, and the front
end applies it. When the user changes something in the interface, the front end
sends a `ui_event` back, which the server records on the session's trace; the
agent is not told of it yet. The server fixes only the shape of these messages. Which actions exist, and what
they mean, belong to the application, because they describe that application's
own interface.

## Plugins

What the agent should do can depend on the front end. In a webapp it might
operate a battery model's configuration controls, drive a diagram of a model it
has built, or load map and dataset layers. None of that applies in a terminal.

The agent for a session is composed from layers, and each layer can contribute
tools, skills, subagents, and additions to the system prompt.

```mermaid
flowchart LR
    BASE["Base tools and skills"]
    LIST["The project's plugins"]
    INST["Installed plugins"]
    APP["The host app's tools and selection"]
    AGENT["The session's agent"]
    BASE --> AGENT
    LIST --> AGENT
    INST --> AGENT
    APP --> AGENT
```

The base layer provides the tools and skills every session has. The project's
[plugins](plugins.md) are the folders its list names. Installed plugins are
those a Python package publishes, and a host application sends its tools and its
selection with `POST /sessions`. Each of these, and each
[MCP server](mcp-servers.md) the session starts, is a `Plugin`. A plugin can be limited
to some front ends (`surfaces`: `web`, `tui`, `cli` or `mcp`), which is how the
behavior a webapp needs stays out of the terminal.

This is where an application adds what it needs without touching the core. How
to package and register a plugin (a Python entry point, or operations described
over HTTP when the backend is in another language) is covered in
[building your application](extending-for-your-application.md).

## Embedding: the host application's selection

An application that embeds this UI in a frame usually opens it *on something*:
the datasets, models, or other objects the user has selected in its own
interface. That selection reaches the agent as **host context**: an opaque JSON
object of the application's own identifiers, which becomes a `host-context`
plugin layer in the system prompt. The agent is told these are the host's identifiers and to pass
them to the host's tools rather than invent them or ask the user to read them out.

There are three ways in, and a front end embedded in a host app uses all three:

| When | How |
| --- | --- |
| Launch | `?data=` on the UI's URL: base64 of UTF-8 JSON. The bundled UI decodes it and sends it as `host_context` on `POST /sessions`. |
| Reopening a session | `host_context` on `POST /sessions/{id}/resume`. Omitting it means "unchanged", so a UI opened outside the host app cannot erase what a session was working on. |
| While a session is open | `{"type": "host_context", "context": {...}}` on the WebSocket. |

A host application that also exposes an HTTP API of its own passes its base URL
the same way: `?apiurl=` (base64 of the URL) becomes `host_api` on create and
resume, and lands on the session as `session.host_api` for a plugin's tools
to call. Unlike the selection it is **never stored**, because it describes the
application as it is running now, not the session: a remembered address could
point a later session somewhere that has since moved or closed. Every resume
therefore carries it afresh, and its absence means "the application is not there".

Only a plain http(s) address is accepted: no credentials, no query, no fragment,
and none of the characters that would let it escape a string literal. A
plugin may interpolate the address into code it evaluates, so anything else
is refused with a 400 rather than stored. Any real URL passes, so a rejection
means the caller sent something that was never an address.

The bundled UI reads `?data=` once at load and treats it as a property of the
page, not of a session: every session it creates or resumes is told the current
selection, so all of a user's conversations agree with what they see in the
application. Because the URL can only change by reloading the frame, a host that
wants to update the selection *without* losing the conversation posts a message
to the frame instead, sending `{type: "makker:host-context", context}` (or `data`,
the same base64 string), accepted only from the embedding window.

Adopting a selection rebuilds the agent, which is safe mid-session (the REPLs
and the conversation survive) but not mid-turn, so a
change that arrives while the agent is working is applied when the turn settles.
An unchanged selection is a no-op. Each adoption is recorded as a `host_context`
trace event and stored beside the session, so a session resumed from disk knows
its selection even when the front end has nothing to say about it, and the
transcript still shows what was selected earlier, which the system prompt cannot:
it only ever states the current selection.

Encoding note for the host side: `?data=` is read with `URLSearchParams`, which
applies form decoding, where `+` means a space. The decoder puts it back and also
accepts the url-safe alphabet and missing padding, so either encoder works, though
base64url is the safer thing to emit.

## Visualization

The terminal shows plots as images. A webapp can do better. A figure from
`plot_julia` is rendered with WebGL (WGLMakie) and served live from a small
Bonito server that runs inside the session's Julia process, which the front end
embeds in a frame. The user can rotate, zoom, and pan it in the browser, and
because the figure stays live in the session its in-figure widgets (a timestep
slider, a field selector) run their Julia callbacks and update the view. A
self-contained static HTML export is also written as the durable record and the
fallback when the live server cannot start.

The server announces such a view with a `viz` message. Besides its URL it carries
a `kind` (`plot`, or `page` for an HTML file the agent passed to `show`; older
sessions also have `report`), a stable `slot`, an optional `poster` image URL, whether the URL is
`live` (served by the session's figure server, so its widgets work), and the
figure's own pixel size (`width`/`height`). When the plot's source code was
recorded it also carries a `record` naming its trace entry. The bundled UI pins
each view in its side canvas with a tab, and reusing a `slot` refreshes a view
in place rather than stacking a new one. A front end is free to present `viz`
views differently; the protocol only fixes the message.

Two hard facts shape how a front end should treat a live view. A live figure
supports exactly **one** frame for its lifetime: a second window on the same URL
shares the figure's size and camera with the first, and closing either kills the
figure for both, so a live URL must never be embedded twice and its frame must
never be reloaded. And the figure renders at whatever size its frame is; the
bundled UI presents it at the figure's own recorded size, scaled to fit the
panel (a per-view toggle reflows it to the panel instead), which keeps a wide
dashboard's layout intact.

`record` is what makes a plot replayable. The front end sends
`{"type": "replot", "record": ...}` and the server re-runs the plot's *recorded*
source code in the session's Julia, busy-guarded like a turn. The code is
looked up in the trace; code a client sends is never executed. Optional
`width`/`height` give the rectangle the client measured, and the `viz` that
answers reports the figure's resulting size. Without a `target` a fresh `viz`
revives the view in place: that is the bundled UI's regenerate button, and how a
view comes back after a reload or a from-disk resume. With `target: "popout"`
the figure serves as an independent copy, and the server answers `popout_ready`
with the URL of a wrapper page (`/popout/{session}?route=...`) that stages the
figure at its real size and scales it to the window. Sending
`{"type": "popout_closed", "url": ...}` releases that figure when the window
closes.

The client can also tell the server the panel's size ahead of time with
`{"type": "ui_event", "payload": {"kind": "canvas_size", "width": ..., "height": ...}}`
(the bundled UI sends it with every prompt and after the panel's size changes).
A figure plotted or replayed with no explicit size is then fitted to the panel:
its aspect moves toward the panel's but stays within 2/3 and 3/2 of the
figure's own, and it is never made smaller than the pixels it was laid out for,
since a layout's text does not shrink with its canvas. A panel smaller than
that scales the figure down in the browser instead.

When a live view's panel stops suiting its figure (it grew, or changed shape
enough to leave much of it unused), the front end sends
`{"type": "refit", "record": ..., "width": ..., "height": ...}`. The server
applies the same fit rule and resizes the figure in place, without running its
code again, so the camera and widget state stay; `refit_done` answers with the
figure's resulting size, which is what the front end stages. During a turn the
resize waits for the current call. The popout wrapper does the same over
`POST /popout/{session}/refit`, which answers the size as JSON (204 when there
is nothing to re-fit).

A page the agent passes to `show` is delivered the same way: it is pinned in the
canvas next to the plots, closed off from the server (see
[pictures and views](pictures.md)).

A plugin's own Makie plotters are covered as well: a native 3D viewer such as
JutulDarcy's `plot_reservoir` builds a standard Makie scene, which `plot_julia`
builds with WGLMakie active. On the static fallback the camera still works but
the widgets are inert. The agent sets the same widgets and the camera from Julia
(`figure_controls`, `set_figure_control!`, `set_figure_view!`), and a live view
follows.

The image form is kept as well. It is the record written to the session's
history, the fallback when an interactive view is not available, and what
headless and evaluation runs use. An application that owns its own visualization,
such as a map, instead receives the underlying results through the plugin
mechanism and draws them in its own stack.

## Running it, and hosting it later

The service runs locally first: one trusted user, or one trusted deployment,
alongside the application. That is enough for local use and for demonstrations. In
that setting the agent's access to the workspace, the shell, and its REPLs is
appropriate, because the user is trusted.

A server belongs to the user who started it, and asks for that user's token
(below), so other users of a shared machine can't use it. Serving one server to
several users would need each session in a process of its own, isolated from the
others, which is not built. Until it is, a server should not be shared with
other users, because the agent has real access to the machine it runs on.

### Who may use it

Whoever can drive a session can run code as the user who started the server,
and on a shared machine other users' programs can reach its port too. So every
request carries the server's token, in one of three ways:

- **A browser** opens the link `makker` prints at launch, which ends in
  `?token=…`. The server answers with a cookie and reloads the page without the
  token. The cookie stays for a year, and the token survives a restart. So a
  bookmark of the plain address keeps working after the link has been opened
  once. The cookie is `SameSite=Strict`: another site can't open the UI as you,
  in a frame or in a new tab.
- **A script** sends `Authorization: Bearer <token>`.
- **A program that opens the UI**, or a WebSocket from one, adds `?token=<token>`
  to the address.

The token is in `server-token` in the [state home](configuration.md#what-lives-where),
readable by you only; delete it to make a new one. A launcher that builds the
link itself (an SSO wrapper, a desktop application) can set
`MAKKER_SERVER_TOKEN` to choose the token instead.

Live plots are the exception, and carry their own capability. Each session's
plot server picks a secret, and every figure's address contains it:
`/live/<session>/<secret>/viz/<plot>`. Holding that address is what it takes to
view the figure and use its widgets, without the token. So a live plot can be
shown where no cookie reaches, such as another application's frame or browser
pane, without handing out the token, which opens everything. The plot server
itself listens on a local port of its own, but answers with a figure only to an
address that names the secret.

One more thing passes: a server that has just restarted after an update from
the browser answers `GET /version` without the token. The page that started the
update is waiting for that answer, and a page from a version before the token
has no cookie; it then reloads onto the page that asks for the link.

A browser also lets any website send requests to `127.0.0.1` and open WebSockets
to it, so the server turns away pages that aren't its own as well. A WebSocket,
or a request that changes something, is only answered when the browser's
`Origin` is the server's own: the host the request was sent to, or the
`X-Forwarded-Host` a reverse proxy passed on. A server bound to localhost also
answers only to localhost names, so a site can't point its own domain at
`127.0.0.1` and pass as the server's page. Programs that aren't browsers send no
`Origin` and are not affected.

A front end served from another origin (your own web app, say) must be allowed
by name:

```sh
makker --allowed-origin https://app.example.org
```

Behind a reverse proxy (`--base-path`), the link to open is the proxy's address
with the prefix and `?token=…`. The `Host` check is off, since the
proxy's public name arrives there, but `Origin` is still checked. A proxy that
rewrites `Host` should pass the original on in `X-Forwarded-Host`; otherwise
allow its public origin with `--allowed-origin`. The server log names any origin
it refuses, with the flag to allow it.

### Started by an application

An application can run the server for itself, as the desktop app does:

```sh
MAKKER_SERVER_TOKEN=<token> makker --port <n> --until-stdin-closes
```

- Give it a pipe as standard input and keep that open. The server closes its sessions
  and stops when the pipe closes, which also happens when the application crashes, on
  every system. When the application quits, let it wait for the server's exit: on
  Windows a runtime may end its children with itself, as Node does.
- With Julia on the machine and its base packages not compiled, it compiles them behind the
  sessions, so an application can install with `makker setup --no-compile` and open at once.
- It is serving when `GET /sessions` answers. `busy` there says whether an agent, a job
  or an update is working.
- Exit code 75 means an update started in the UI is done with the server and wants it
  started again. Do that when its standard error has closed too, with the same port and
  token and `MAKKER_RESTARTED_AFTER_UPDATE=1`. The page waits, and reloads by itself.
- A Makker from before this option refuses it and exits with code 2.

## The example app

The repository includes a small, runnable example in `examples/demo-app/` that
exercises the whole interface and serves as a starting point to copy. It runs on a
tiny Julia package of its own rather than a full simulator, so it stays fast and
keeps the focus on the wiring. Its two plugins (one for every surface, one for
the web only) are `Plugin` objects made in Python and handed to each session
(`SessionHost.start(plugins=...)`), which also shows how to bring your own. The example covers creating a
session, streaming a reply, a tool call, an embedded interactive plot next to the
saved image, the user-interface round trip, and an approval round trip. Its
`README.md` has the command to run it and notes on extending it.
