# Pictures and views

A picture, a film or an interactive view reaches the user the same way whatever
made it. This page is the contract: what is recorded, the ways in, and what each
surface does with it.

## One record

Whatever is shown ends as an **artifact**: a file under the session's
`artifacts/` folder, and an `artifact` event in the [trace](trace.md) that names
it. The web UI, the TUI, the transcript and the [study](studies.md) all read that event, so a
new way to make a picture needs no change in any of them.

| Field | What it says |
|---|---|
| `path` | The file, relative to the session's output folder |
| `mime` | Its type, which decides how it is shown |
| `caption` | One line that says what it shows |
| `kind` | `plot` and `page` are pinned in the side panel, as is `report`, which only older sessions have; `step` stays beside the call that made it; `linked` is the copy of a picture a reply shows itself; anything else shows in the conversation |
| `slot` | A name that lets a later figure replace this one in place |
| `poster`, `live_url` | For an interactive view: its still picture, and where the live view is served |
| `linked_from` | The file a shown or linked picture is a copy of |
| `tool_call_id`, `source_code` | The call that made it, and for a plot the code, so it can be drawn again |

The file is the session's own copy. What the user was shown stays as it was when
the program writes its file again.

## The ways in

| Way in | What happens |
|---|---|
| A plot tool | `plot_julia` saves a PNG and, in the web UI, serves the figure as a live view |
| A tool result with a picture | A picture a tool returns (an MCP tool, say) is saved, beside its call |
| A figure in a REPL | A matplotlib figure a `run_python` call shows, leaves open or ends with, and a figure a `run_julia` call displays or ends with, is saved, beside its call |
| A file | `show(path, caption)` shows a picture or a film any program wrote, in the conversation, and an HTML page beside it |
| A page in use | `use_page` keeps a picture of the page, as it is after its script, beside its call (web UI) |
| A link in the reply | `![caption](file.png)` shows the picture where the reply puts it (web UI); the session keeps a copy |

No tool is the only way in. `show` is the general one: a figure a script saved,
the output of a [job](jobs.md), an animation, a picture from an external
program.

### The agent chooses what is shown large

A call often makes pictures on the way: a first look at the data, a figure
that is drawn again with better axes. So a picture a call made (kind `step`)
stays with that call. The model gets it to look at, with the path it was saved
at, and in the web UI the user has it small on the step.

What the agent shows is large: a picture its reply links, where the reply puts
it, and what it passes to `show`. Both take the saved path as it is, and
neither copies a file the session has already.

A picture is large once. `show` records the file it shows (`linked_from`), and
when a reply of the same turn links that file, the web UI leaves the picture to
the reply: the card steps back to the small picture on its step.

### Figures in the Python REPL

`run_python` treats figures as a notebook does. `plt.show()` hands the open
figures over and closes them, so the next plot starts on a new figure. When the
call ends, the figures it left open are handed over and closed too, and a figure
that is the value of the call's last expression is shown again. A figure the
code closes itself is not shown. The caption is the figure's title.

The session runs matplotlib on a backend of Makker's
(`python_runtime/makker_figures.py`, set with `MPLBACKEND`). It draws with Agg
and saves each figure into a folder of the session, from where Makker moves it
into `artifacts/`. A Python process the session starts inherits the backend, so
a script run from the REPL shows its figures with `plt.show()` as well. The
kernel calls what code registers in `__after_eval__` after each call, which is
how the figures left open are found. Code that picks another backend itself,
as `matplotlib.use("Agg")` does, has its figures shown all the same: a file
the session runs at its start (`python_runtime/makker_session.py`) hands over
what a call that has pyplot loaded without Makker's backend left open.

### Figures in the Julia REPL

`run_julia` treats figures as a notebook does too. What the code displays is
saved as a still picture when it is displayed, and so is what the call ends
with. Anything Julia can write as a PNG counts: a Makie figure, a Plots.jl plot,
a PyPlot figure, an image. What cannot be a picture is displayed as text. A
Makie figure with nothing drawn in it yet is not saved; one displayed that
early is saved when the call ends. A figure that is displayed and is then the
call's value is one picture. The caption is the title of a Makie figure's first
titled axis.

A Makie figure is drawn by CairoMakie, whichever backend is active. So
`display(fig)` opens no file viewer and no browser tab, and a figure in a live
view stays with the backend that shows it. GLMakie puts a figure in its window
without asking Julia's display stack, so the figure in that window is saved
when the call ends. In three dimensions CairoMakie's picture can differ from
what the window shows.

`plot_julia` stays the tool for a figure to explore: a live view, a slot that a
later figure replaces, a window beside the TUI. Its code says that it shows its
own figure (`MakkerFigures.QUIET`), so a plot is not saved a second time.

The session's Julia includes `julia_runtime/figures.jl` when it starts. The
file needs the standard library only, so it is there in a project with no
plotting package. It puts a display first in Julia's display stack, and it
registers in the kernel's `AFTER_EVAL`, which is called with each call's value.
The pictures land in a folder of the session (`MAKKER_FIGURES`), from where
Makker moves them into `artifacts/`. A display that a package pushes as it
loads comes first until that call ends.

### `show`

| Type | Files | Shown as |
|---|---|---|
| Picture | `png`, `jpg`, `gif`, `webp`, `svg` | A picture in the conversation |
| Film | `mp4`, `webm` | A film played in the conversation |
| Page | `html` | A page in the side panel, its scripts running |

A file of up to 200 MB is copied. Any other type is refused, and the agent is
told which types are shown.

A page is what many libraries write for a figure to explore: plotly, Bokeh,
a pyvista export. It is shown **closed off**. Its scripts run, and it may load
what it needs from the internet, but it is a document of no origin: it gets no
cookie of Makker's server, reads nothing of the page around it, and cannot
open windows or start downloads. A form works, for its script to read, but is sent
nowhere. The frame in the side panel says
so, and the server says so again when the page is opened in a tab of its own
(a `Content-Security-Policy` with `sandbox` on everything under
`artifacts/pages/`). One file is copied: a page that needs other files beside
it shows without them, so write it as a single file. The same file shown again
replaces its tab.

A page can link a statement to the step of the session that shows it, by the number the
agent's `history` gives: `<a href="#step-12">`, or `#step-<session>-12` for another session
of the project. `show` with `with_steps` puts those steps at the end of the file itself, each
with its code, output and pictures from the trace, and a click on the link opens one
(`agent/evidence.py`). Files the session wrote and the step ran are in it too, as they were
then: a script, a simulator's input. The page then carries its evidence with it, also when
it is sent to somebody.

### `use_page`

In the web UI the agent can also use a page, where the user has it open:
`use_page(page, script)` runs JavaScript on it, and the agent gets what the script
returned, the errors the page reported and a picture of it. For using the page as a
person would, the script has `click`, `hover`, `drag`, `set` (a field, slider, list
or box), `key` and `wait`, and a pointer in the page shows the user what they do.
This is how the agent tries the buttons of a page it wrote, and reads off a page
something else made.

`page` is an HTML file. It is opened beside the chat if it is not there yet, and again
when the file has changed since; otherwise it is kept from call to call. In the [desktop app](desktop.md#websites-beside-the-chat)
it can be a web address too, a website or a program that serves its interface on this
computer.

The window that shows the chat does the work, so no browser is started for it, and a
chat that no window has open cannot use pages. The frame stays closed off: the script
is sent into it and its answer comes back as a message. What it does are events made
by a script, which a page can tell from a user's own, so what a browser keeps for a
real click (a file dialog, the clipboard) does not happen.

## What the model sees

A picture is given to the model too, no longer than 1024 pixels on a side, so it
checks what it made instead of describing a figure it has not seen. `show` and
`plot_julia` take `view=False` for a picture the model does not need. Of the
figures of one `run_python` or `run_julia` call the model gets the first four,
and the paths of all of them. A page the agent shows comes back as a picture with the
errors its scripts reported, so a page that does not work is seen at once. A film is
shown to the user only.

### A link in the reply

When a turn ends, the pictures its replies link are copied into the session and
recorded with kind `linked`. The reply shows the picture from the file it
names, and from the copy once that file is gone; the transcript has the copy,
and the TUI lists it. A picture file a reply names in an ordinary link opens
in the side panel, from the same file.

## Where it shows

| Surface | A picture | A film | A page | An interactive view |
|---|---|---|---|---|
| Web UI | Small on the step of the call that made it, and in the conversation when the agent shows it; a click opens a viewer that steps through the chat's pictures, and "Open" moves one to the side panel | Played in the conversation | Pinned in the side panel, closed off | Pinned in the side panel, its still small on the step of its call |
| TUI | A line that opens the file | A line that opens the file | A line that opens the file | A window beside the terminal |
| Transcript | Inlined | A link to the file | A link to the file | Its still picture |
| `makker mcp serve` | In the tool's result, with the saved file's path | The saved file's path | The saved file's path | A link to the live page |

## Adding a way in

Save the file under the session's `artifacts/` and append the event; the helpers
are in `agent/pictures.py` (`save_picture` for bytes, `copy_to_show` and
`record_shown` for a file, `show_figures` for files a REPL wrote). A picture a
call made on the way is kind `step`, and `saved_note` is the line that tells
the model where it is; `kind="snapshot"` is for what the agent shows in the
conversation.
