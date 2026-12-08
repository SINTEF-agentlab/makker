# Building your application on Makker

You can build a complete application on top of Makker, with its own
simulator, skills, tools, and web front end, **without forking Makker or
editing any of its code**. Your project is a normal Python package that depends
on `makker` and registers what it adds through entry points. Upgrading
Makker then never costs you a merge.

There are three things you can contribute, independently or together:

| You want to add | Mechanism |
| --- | --- |
| Your own simulator (a plugin folder: skills, Julia env) | a `makker.plugins` entry point (the folder's path) |
| Tools, skills, subagents, or prompt text (per plugin and per interface) | a `makker.plugins` entry point (a `Plugin`) |
| A web app for your users | a front end over the documented WebSocket/REST protocol |

A skill on its own needs no package, and neither does a plugin folder: users
add their own as described in [Skills](skills.md) and [Plugins](plugins.md).

The rest of this page shows each one. The agent loop, the server, the Julia
kernel, and the wire protocol all stay in Makker; you only add data and
small pieces of glue.

## Add your own simulator

A simulator is a plugin folder with a `plugin.toml`, skill markdown, and its
Julia packages (see [adding a simulator](adding-a-simulator.md) for the
folder's contents). To ship one from your own package, put the folder inside
your package and publish its path under the `makker.plugins` entry-point group:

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
mysim`, `--plugin mysim`, the web UI's Plugins dialog). The `skills/` and
`julia_env/` are read from your package, so its build must include the folder's
files. The shared `Makker` Julia runtime comes from the Makker install
automatically, so your `julia_env/Project.toml` only needs your simulator's
packages plus the `[sources]` entries (copy them from a shipped plugin).

**Building on an existing simulator.** Because an installed plugin overrides a
shipped one of the same `name`, you can publish a customised `jutuldarcy` (your
own skills and Julia config, based on JutulDarcy) and it replaces the built-in
one. Or give it a new name to offer it alongside.

## Add tools, skills, subagents, and prompt text

How a simulator is used differs by interface: a web app might let the agent drive
controls or a diagram that a terminal never shows. So the unit of customization
is a `Plugin` (see [the server interface](server-interface.md#plugins)),
which can contribute tools, skill directories, subagents, and `hints` for the
system prompt, optionally scoped to a surface (`tui`, `web`, `cli`). It has the
same fields as a folder's `plugin.toml` (`title`, `description`, `hints`,
`example_prompts`, Julia packages as `julia=JuliaPackages(...)`), and what
only Python can give.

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

Installed plugins are discovered automatically and composed into the agent
alongside the base tools and the project's plugins. An application that starts
sessions itself passes its own as `SessionHost.start(plugins=[...])`. Further
options exist for specific needs:

- **UI-control tools** emit a `ui` command that your front end applies (move a
  slider, highlight a node, pan a map), and the front end sends `ui_event`s back
  that the agent reads. The envelope is generic; the actions are yours.
- **Declarative HTTP tools** let an application in any language expose its
  routines: send tool specs (name, description, schema, endpoint) when you create
  a session and the agent gets tools that call them. No Python plug-in needed.
- **Host context** tells the agent what your application currently has selected,
  so it can pass your identifiers to those tools instead of asking the user for
  them. Launch the UI with `?data=<base64 JSON>`, and `?apiurl=<base64 URL>` if
  your application has an API of its own; the bundled front end does the rest.
  Your plugin's tools read them from `session.host_context` and
  `session.host_api`. See [the server interface](server-interface.md#embedding-the-host-applications-selection)
  for how both are kept current across sessions and while one is open.
- **Branding** replaces what the bundled front ends call the session. Without it
  they name the project's plugins, which is the wrong name when the user opened
  your application. See below.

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

- **Use the bundled UI.** `makker --plugin mysim` serves a complete chat
  interface. Good for getting going and for internal tools.
- **Build your own.** Code against the protocol with whatever stack your app
  needs (React, Svelte, MapLibre, ...). The bundled UI and the `examples/`
  app are reference implementations to copy.

Interactive plots come back over the protocol as a `viz` (a self-contained
WebGL/WGLMakie HTML you embed) and as image artifacts; the agent builds the
figures, so they work for any simulator.

## What you never touch

You do not edit Makker's builder, prompts, server, or kernel.
Adding a simulator is an entry point and a folder; adding behavior is an entry
point and a `Plugin`; adding a UI is code against the protocol. That is the
seam, and it is the supported way to build a product on top of Makker.
