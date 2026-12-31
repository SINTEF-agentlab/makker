# The web UI

`makker`, run with no command, serves a browser interface for a session
(`makker web` is the same command). It is the default way to work with the
agent. It speaks the same [server interface](server-interface.md) any front end
would, and runs the same session core as the command line and the terminal UI.

## Running it

Start it from a project folder:

```sh
makker
```

This serves the UI at `http://127.0.0.1:8742` by default and opens it in your
browser. It also prints the link, which ends in `?token=…`, for another browser
or a launch over SSH. The browser keeps the token after that, so the plain
address works there too. A session opens at once. Where a plugin's Julia
packages were not prepared on this machine, the first session that uses them
compiles them behind it, which can take a few minutes; later sessions start in
seconds. Use `--port` to change the port and `--plugin` to put a plugin on the
folder's list; see the [CLI reference](cli.md) for the full set of options.

## The layout

The sidebar on the left lists your projects and their chats. The conversation
is in the middle, the canvas on the right, and the overview, when you turn it
on, between them.

In the conversation you type a prompt, and the agent writes and runs code,
runs programs, and streams back what it says.
Its work in between (the files it read, the code it ran, its reasoning) folds
into one line, such as "Read 4 files, ran Julia", marked when a step failed.
Click the line for the steps, and a step for its code, diff and output. The pictures a step made are small at the
end of its line: hover for a larger look, click for a viewer that steps through
all the pictures of the chat with the arrow keys. The agent chooses which of
them to show large, in its reply where it discusses them.

While the agent works, a status line under its steps says what it is doing now
and for how long, below it the plan when the agent has made one. The steps it
has finished fold into a line above, which opens to each of them. A step that
runs for a while shows the last lines it printed, so you can follow a
simulation; click the status line for the full output. While the reply is being
written, the reply itself shows the progress.

The canvas is on the right. Interactive plots and pages the agent shows are pinned
here as tabs, so results stay visible while the conversation continues. The canvas opens
when the first view is produced. You can switch tabs, resize the split, pop a view
out into its own browser tab, or close the panel and reopen it from the top bar.
**Maximise**, at its top right, gives it the whole window until you click it again or
press **Esc**; a message sent from the panel brings the chat back.
A picture the agent links in its reply shows in the reply, also one it saved to a
file itself. A link to a file the agent names (a script it wrote, a result, a
picture) opens that file in the canvas: a picture as a picture, Markdown as a
reply shows it (with a button for its source), and other text as a step shows
code, Python and Julia in colour. A web address opens in a new browser tab. The
download button above a file, picture or page saves it as it is, also one the canvas
cannot show, such as a spreadsheet or a results file.

The agent sees the pages it shows here and can use them: it clicks through a page it
made to check it, with a pointer that shows where it is. The page stays yours to use
meanwhile. In the [desktop app](desktop.md#websites-beside-the-chat) it can do the same
on websites.

A click on the project in the overview opens its folder as a tree in the canvas. A
folder lists what is in it when you open it, a click on a file opens it as a
link to it does, and a dot marks what was written since the session started.
The tree is read again when the agent finishes a turn. Hidden files (a name
that starts with a dot) are left out.

The message box grows with its text to a good third of the window, and from there a
button in its corner makes it as large as the window allows. A paste of more than 30
lines or 4,000 characters shows as one line above the text, so what you write about
it stays in view. It follows your text in the message; click it to move it into the
box and change it. An unsent message is still there after the page is reloaded.

You can write on while the agent works. What you send waits above the message
box and joins the turn at the agent's next step: when the tool calls under way
have ended, before it thinks on. A long simulation runs on meanwhile, but the
agent stops waiting for it to read you. To have a message wait for the turn to end
instead, and then start the next, press **Ctrl+Enter** (⌘+Enter on a Mac), or rest the
mouse on the send button (on a phone, hold it) and choose **Send after this turn**.
A call that runs for more than a few seconds can be [stopped or left to run in the
background](jobs.md), and the agent goes on.
**Send now** beside a waiting message has the agent stop what it is doing and read it;
a simulation in Julia or Python runs on, and the agent goes on with its work after. The
cross (or ↑ in an empty box) takes the message back into the message box.
Commands that need the agent at rest, such as `/model` and `/compact`, wait for
the turn to end too, and what you send after one waits for it. Messages and commands
sent before a new chat is ready go to it in order once it is. **Stop**, or a
turn or command that fails, puts the messages that wait back in the message box.

When the agent needs something only you can say, its question stands in the chat,
with answers to click and a line for your own. The message box stays free for
anything else. And when something follows from what it did, a card under its reply
says where the work stands and offers what to do next; a click sends it
([questions and next steps](studies.md#questions-and-next-steps)).

Under the message box are the chat's project, its model and its
[approval mode](approval.md#modes): what the agent does without asking you
first. A click on the mode changes it, also while the agent works.

Type `/` in the message box for commands (switch the model, set the approval
policy, compact the conversation, download a transcript, and more) and for your
skills: `/name` at the start of a message hands the agent that skill. Past
sessions are listed in the left sidebar and reopen where you left off. Drag the
sidebar's right edge to make it wider or narrower; a double click puts it back.

**Projects** in the sidebar are the folders you have worked in: a project is
a folder, and Makker keeps its settings in `.makker` inside it. Each has its
chats under it, and a click on its name folds them away. The plus beside a
project starts a chat there, with that folder's own plugins and
model. **New chat** at the top starts one in the project of the chat you are
in, on the project's model. The folder's name under the message box says where a chat works. Until
the first message it is a menu that moves the chat to another project; after
it, a click opens the folder's tree in the canvas. **Open
folder** adds one: type the folder's path, and pick from the folders listed as
you type (Tab goes on to the only one left). **New folder** makes one in the
folder shown, and opens it. A project's menu has **Download**,
the folder's files as one zip (without its Python environment, which is made
again where it is needed, its `.git`, and its `.env`, where API keys may be), and
takes the project off the list, where its chats and files stay. Started in a
project, `makker` opens that project; started in your home folder, it opens the
project you used last, or asks for a folder. Reloading the page brings back
the chat it showed, a turn still running included.

A chat goes on working when you open another one, so you can start a task in
one and work in another meanwhile. A green dot marks a chat whose session is
still live: it comes back as it was, a running turn included. Its dot blinks
while the agent works in it, turns amber when the agent waits for your
approval or an answer, and blue when the agent finished while you were elsewhere, until you
open it.

Each chat in the list has a menu (the three dots that show when you point at
it). **Rename** edits the title in place. **Download** gives the chat as one
zip: its transcript as it stands, as a page and as Markdown, with the figures,
pages and other output it made. **Stop**, for a chat with a green dot,
ends its session and frees its memory; the chat stays and its next message
resumes it. **Delete** removes the chat for good, and leaves the files it wrote
in the project folder.

The names after "Makker" in the top bar are what the session works with. A
click lists the plugins there are, and turns one on or off for
this session. A plugin with Julia packages takes minutes the first time, and the
chat goes on meanwhile; the top bar names the change while it runs, and one
made during a turn joins when the turn ends. A plugin whose packages differ
from those the session's Julia has loaded is not added by a click: adding it
starts Julia again, so the note that says so has **Ask the agent**, which asks
the agent to add it (it saves what it needs first). A new chat's welcome screen
is named after the plugins the project lists, and offers their starter prompts.

The **overview** button, at the right end of the chat's top row, turns on a
panel with an overview of the chat, between the chat and the side panel. It
stays off until you turn it on, the button stays where it is as the panel
opens and closes, and while the panel is off the button counts the jobs and
subagents that are going. Where the window leaves the chat too little room
beside it, the panel steps aside and comes back when there is room; turned on
there, it lies over the chat, and makes way for what you open from it. The
panel shows:

- **Environment**: the project (a click opens its folder's tree), the plugins
  that are on, Julia and Python with whether each runs, and the MCP servers.
  While Julia or Python gets ready, its row says what it is at and for how long, or
  how many packages are compiled; the top bar says it too. A plugin that still needs something names it (a
  program by name, packages counted), and a server that did not connect says
  so; a click opens the plugins or MCP servers dialog, the plugins dialog with
  that plugin open at what it needs and how to get it. What the agent installs
  counts as soon as its call ends. A click on Julia or Python opens in the canvas
  what ran there, in order: the code of each call and what it printed, as it
  runs, with a line where the REPL was started again, and how it got ready, with
  what was printed meanwhile. A subagent's own REPLs
  open the same way, from the subagent's view. The restart button beside a running REPL
  starts it afresh between turns (the agent is told at its next turn that its
  variables are gone), and is refused while the REPL runs a call that went on
  as a job.
- **Context**: how full it is, split by what fills it, how much is left before
  it is compacted, and **Compact**. The tool results open to the largest of
  them; the memory and the skills open where they are.
- **Study**, once something has been run: **Investigation**, what was tried and what came
  of it, and **Assumptions**, what the answer rests on. Both are written from the chat when
  you open them ([studies](studies.md)).
- **Subagents**, once the agent has used one: those at work first, with what each
  does now, then those that ended. A click on one opens it in the canvas: its
  task, its steps and replies as they come, and its report
  ([subagents](subagents.md)).
- **Jobs**, once there is one: what runs or waits first, then what ended. A
  click on one shows its command and the end of its output, which follows a job
  that runs, and **Stop** ends a command that runs or waits.
- **Outputs**: the transcript (a click reads it in the canvas as it stands; the
  download button gives the chat as one zip, as the chat's Download in the
  sidebar does), then what the chat made, newest first: its plots and pages,
  pictures, and the files the agent wrote or linked in a reply.
- **Skills used**: the skills the agent read in this chat, or you called up
  with `/name` (a click opens the skill in the canvas), and how many there are.

The panel stays beside the chat, so a job can be watched while you go on.

**Skills** in the sidebar (or `/skills`) opens the skills dialog: every skill the
agent can use in this folder, grouped by where it lives, with a switch to turn
each off; a click shows where one is, and **Open** the skill itself. **Add** is a
form to write one, with buttons to upload a `.zip` of a skill folder or a
`SKILL.md` instead (dropping one on the dialog does too), or to ask the agent to
turn the chat into one. See [Skills](skills.md).

**Plugins** in the sidebar (or `/plugins`) lists the [plugins](plugins.md) in two
groups, **In this session** and **Can be added**, with a switch each. A click on
one shows what it needs on this machine and the MCP servers it starts. **Add**
takes a plugin's folder by its path. Switching on a plugin that came with the
project agrees to the Julia packages and the MCP servers it brings. A plugin's
"Julia packages" row names its package's version and where it is.

**MCP servers** in the sidebar (or `/mcp`) lists the [MCP servers](mcp-servers.md)
the session uses, each with its state and a switch to turn it off; a click shows
its tools, why it did not start, and whether its tools run without asking. **Add**
takes a command line, a URL or a pasted JSON entry, for you or for this folder.
A server this folder's `.mcp.json` brings waits for **Trust**.

**Settings** at the foot of the sidebar (or `/settings`) changes how Makker is set
up. A change is saved as you make it:

- **General**: light or dark appearance and notifications when a chat finishes
  (both for this browser), the [approval mode](approval.md#modes) new chats start
  in, the card with [next steps](studies.md#questions-and-next-steps), whether the agent
  may [use the programs open on your computer](computer-use.md), and the check for
  updates.
- **Models**: the default [model](models.md), where a long conversation is
  [compacted](context.md#growth-and-its-limits), and the providers: their keys,
  where [Ollama](models.md#local-models-ollama) answers, and
  [servers of your own](own-model-server.md).
- **Compute**: Julia's threads, the cores a chat's [jobs](jobs.md) share, how many
  chats keep their REPLs in memory, and where the programs plugins need are on
  this machine.
- **The open project**, by its name: the model of new chats in it, whether they
  have the Python REPL, and whether Julia starts from the project's
  [system image](sysimage.md), if it has one.

A new default counts from the next chat, and for an open one with no message yet.
What a flag or an environment variable set when Makker was started is shown, and
cannot be changed there. The settings are in two files you can edit too, one for
you and one for the project; see [Configuration](configuration.md).

The foot of the sidebar also names Makker's version. When a new
release or an environment update is due, a link there opens the update dialog,
which runs the update and reloads the page when it is done (see
[Upgrading](usage.md#upgrading)).

## On a phone or a tablet

**Return** starts a new line, and the arrow button sends. On a phone, the sidebar
and the overview lie over the chat and close when you choose something. The canvas
covers the chat there, so it opens only when you open a view, from its card in the
chat or with **Views** at the top.

A live plot answers to fingers:

| Gesture | What it does |
| --- | --- |
| Tap | A click: a button, a toggle, a menu, a cell |
| Drag | Pans a 2D plot, turns a 3D one, moves a slider |
| Pinch, or drag two fingers | Zooms, or moves the view |
| Double tap | Puts the view back |
| Hold, then drag | Zooms a 2D plot to a rectangle |

A plot made for a wide window is small when all of it is shown. The button that
fills the panel, above the plot, gives larger text and controls.

The server listens on your computer only. To open it from another device, put it
behind something that you trust to carry it there, such as an SSH tunnel or a
private network, and open the link with its token; `--host` sets the address it
listens on (see [who may use it](server-interface.md#who-may-use-it)).

## How it is built and shipped

The UI is a React and TypeScript application, built with Vite. The source lives in
`src/makker/interfaces/server/webapp`, and the server serves its build,
`src/makker/interfaces/server/web_dist`. Building the package builds the UI into
it (`hatch_build.py`), so users install with `uv` or `pip` and never need Node.

Git ignores the build, so a checkout has no UI until you build it there, and again
after its source changed. `makker` says so when it starts:

```sh
cd src/makker/interfaces/server/webapp
npm ci             # first time, and when package-lock.json changed
npm run build      # writes ../web_dist
npm test           # unit and component tests (vitest)
```

The webapp README has the full development workflow, including a dev server with
hot reload that proxies to a running backend.

## Extending the canvas

The canvas is the main place to extend the UI. Each pinned view has a `kind`
(`plot`, `page`, `study`, and so on), and the canvas looks up a panel component
for that kind (`canvas/registry.tsx`). The built-in kinds render in an iframe
(live plots and pages), as an image, or with a component of their own. A new surface registers its own
panel:

```ts
import { registerPanel } from "./canvas/registry";

registerPanel("map", MapPanel);
```

`MapPanel` is an ordinary React component that receives the view and renders it.
For example, a MapLibre map that places geothermal wells for Fimbul would be a
`map` panel. The agent emits a view of that kind over the
[wire protocol](server-interface.md) (a `viz` message carries the `kind`, and a
tool can drive the panel through `ui` actions), and the canvas mounts the
registered panel. The canvas core does not change.

This keeps a plugin small and self-contained: a Julia or Python tool on the
backend produces the data, a wire `kind` names the surface, and a registered panel
draws it.

## Producing an interactive plot from a tool

A view does not always need a custom panel. The simplest interactive plot is a tool
that writes a figure as self-contained HTML, which the canvas shows in a frame.
For a Makie figure, getting the WGLMakie and Bonito wiring right is the fiddly
part, so the demo example is the reference: its `plot_response` tool renders a
WGLMakie figure and exports it with `Bonito.export_static`, then records it as an
artifact that the canvas pins. See `examples/demo-app`. Any other program that
writes an interactive figure as one HTML file (plotly, Bokeh) needs no tool at
all: the agent passes the file to `show` (see [pictures and views](pictures.md)).
The built-in `plot_julia` tool goes further and serves its figure live from the
session's Julia, so its widgets run.
