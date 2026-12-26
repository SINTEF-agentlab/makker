# Building your application on Makker

You can build an application on top of Makker, with its own plugins, tools
and web front end, without forking Makker or editing its code. Your project is
a normal Python package that depends on `makker` and registers what it adds
through entry points. Upgrading Makker then never costs you a merge.

There are three things you can contribute, independently or together:

| You want to add | Mechanism |
| --- | --- |
| A plugin folder (guides, programs it needs, a Julia environment) | a `makker.plugins` entry point (the folder's path) |
| Tools, skills, subagents, or prompt text (per plugin and per interface) | a `makker.plugins` entry point (a `Plugin`) |
| A web app for your users | a front end over the documented WebSocket/REST protocol |

A skill on its own needs no package, and neither does a plugin folder: users
add their own as described in [Skills](skills.md) and [Plugins](plugins.md).

The rest of this page shows each one. The agent loop, the server, the REPLs
and the wire protocol all stay in Makker; you only add data and small pieces
of glue.

## Ship a plugin folder

A plugin is a folder (see [Plugins](plugins.md), and
[making a plugin](adding-a-simulator.md) for one with a Julia environment).
To ship one from your own package, put the folder inside your package and
publish its path under the `makker.plugins` entry-point group:

```
mypackage/
  __init__.py         # MYSIM = Path(__file__).resolve().parent / "mysim"
  mysim/
    plugin.toml       # name = "mysim", title, hints, [julia] imports = ["MySim"]
    skills/           # your SKILL.md folders
    julia_env/        # Project.toml (+ optional warm package)
```

```toml
# in your pyproject.toml
[project.entry-points."makker.plugins"]
mysim = "mypackage:MYSIM"
```

The entry point resolves to the folder's `pathlib.Path`, or to a function
without arguments that returns it. Install your package alongside Makker and
`mysim` can be named everywhere the shipped ones can (`makker plugins add
mysim`, `--plugin mysim`, the web UI's Plugins dialog). The folder's files are
read from your package, so its build must include them. The shared `Makker`
Julia package comes from the Makker install, so your `julia_env/Project.toml`
only needs your own packages plus the `[sources]` entries (copy them from a
shipped plugin).

An installed plugin replaces a shipped one of the same `name`. So you can
publish your own `jutuldarcy`, with your own skills and Julia setup, and it
takes the place of the one Makker ships. Or give it a new name to offer it
alongside.

## Add tools, skills, subagents, and prompt text

How a plugin is used differs by interface: a web app might let the agent drive
controls or a diagram that a terminal never shows. So the unit of customization
is a `Plugin` (see [the server interface](server-interface.md#plugins)),
which can contribute tools, skill directories, subagents, and `hints` for the
system prompt, optionally scoped to a surface (`tui`, `web`, `cli`, `mcp`). It has the
same fields as a folder's `plugin.toml` (`title`, `description`, `hints`,
`example_prompts`, Julia packages as `julia=JuliaPackages(...)`), and what
only Python can give. [Subagents](subagents.md#adding-your-own) has an example of one.

Publish a `Plugin` (or a function returning one) under the
`makker.plugins` entry-point group:

```python
# mypackage/plugin.py
from makker.plugins.base import Plugin


def my_plugin() -> Plugin:
    return Plugin(
        name="mysim-web",
        tools=(make_my_tool,),  # factories taking the Session
        skill_dirs=(("/abs/path/skills", "MySim web"),),
        hints="How to use the app's controls...",
        surfaces=("web",),  # only on the web surface; omit for all
    )
```

```toml
[project.entry-points."makker.plugins"]
mysim_web = "mypackage.plugin:my_plugin"
```

An installed `Plugin` is in every session, beside the base tools and the
project's plugins; it needs no place on a project's list. An application that
starts sessions itself passes its own as `SessionHost.start(plugins=[...])`.

A few more pieces serve specific needs. A tool can emit a `ui` command that
your front end applies (move a slider, highlight a node, pan a map), and the
front end sends `ui_event`s back that the agent reads; the envelope is
generic, and the actions are yours. An application in any language can expose
its routines as declarative HTTP tools: it sends tool specs (name,
description, schema, endpoint) when it creates a session, and the agent gets
tools that call them, with no Python needed.

Host context tells the agent what your application has selected, so it can
pass your identifiers to those tools instead of asking the user for them.
Launch the UI with `?data=<base64 JSON>`, and `?apiurl=<base64 URL>` if your
application has an API of its own; the bundled front end does the rest. Your
plugin's tools read them from `session.host_context` and `session.host_api`.
See [the server interface](server-interface.md#embedding-the-host-applications-selection)
for how both are kept current across sessions and while one is open.

Branding replaces what the bundled front ends call the session. Without it
they name the project's plugins, which is the wrong name when the user opened
your application.

## Name the welcome screen after your application

By default the web welcome screen is named after the plugins the project lists
("What would you like to explore with JutulDarcy?") and offers their starter
prompts. Add a `Branding` to your plugin and it introduces your application and
your workflow instead:

```python
from makker.plugins.base import Branding, Plugin

Plugin(
    name="mysim-web",
    surfaces=("web", "tui"),
    branding=Branding(
        display_name="MyApp",
        tagline="Build a model from what the app has selected, then analyse it.",
        example_prompts=(
            "Build the model with default values and show me the result.",
            "What is in this dataset? List it before we build anything.",
        ),
    ),
)
```

Every field is optional and falls back on its own: an empty `display_name` keeps
the plugins' names, an empty `tagline` keeps the front end's standard blurb, and
empty `example_prompts` keeps the plugins'. The web UI reads it from
`GET /start` (top-level `branding`), before any session exists, so only
installed plugins can brand it; the tool specs and host context a request
carries describe one launch, not the product. When several layers declare
branding, later ones win field by field.

## Build your web app

The server exposes a stable HTTP + WebSocket contract (see
[the server interface](server-interface.md)). Your front end can be anything that
speaks it. Two starting points:

- Use the bundled UI. `makker --plugin mysim` serves a complete chat
  interface, which is enough to get going and for internal tools.
- Build your own against the protocol, with whatever stack your app needs
  (React, Svelte, MapLibre, ...). The bundled UI is the reference
  implementation. `examples/demo-app` shows the server side: a `Plugin` made
  in Python, two tools and a `ui` action, served with the bundled UI.

A plot comes back over the protocol as a `viz` message, the address of a live
view with a still picture as its `poster`, and as image artifacts. The agent
builds the figures, so a front end needs nothing for each plugin.

## What you never touch

You do not edit Makker's builder, prompts, server, or kernel. Adding a plugin
is an entry point and a folder; adding behavior is an entry point and a
`Plugin`; adding a UI is code against the protocol. That is the supported way
to build a product on top of Makker.
