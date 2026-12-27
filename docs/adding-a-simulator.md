# Making a plugin

A [plugin](plugins.md) is a folder. This page goes through making one: guides
first, then what Makker should know about it, and for a simulator that runs in
Julia, a Julia environment of its own. Makker finds the folder and reads it;
there is no list to edit and no core code to change.

```
mysim/
  plugin.toml         # what it is, what it needs, and what a session loads
  skills/             # one folder per skill, each with a SKILL.md
  julia_env/          # optional: Project.toml + MakkerMySim/ warm-up package
```

The folder goes where plugins are found:

- On your machine, added to a project by its path (`makker plugins add
  ~/code/mysim`), or in `plugins/` in Makker's data folder, where every
  project finds it by name.
- In your own Python package, for others to install. The package ships the
  folder and publishes its path under an entry point. See
  [building your application](extending-for-your-application.md).
- In this repository, under `src/makker/plugins/bundled/<name>/`, to
  contribute it to Makker itself.

## 1. Skills

The guides are what the agent reads when a task needs them. Add at least
`skills/<name>-overview/SKILL.md`: what the package or program does, the
canonical entry points, the standard workflow, where the examples live. Write
for a model that can read the package's source and has a live REPL: point at
things to read and probe rather than repeating the documentation. See
[Skills](skills.md) for the format, and
[improving the agent](improving-the-agent.md) for when to use a skill and when
the system prompt.

Frontmatter is YAML and must parse (quote a `description:` that contains a
colon). A malformed skill is skipped at runtime with only a warning; in this
repository a test checks every skill.

A folder with only `skills/` is already a plugin.

## 2. `plugin.toml`

```toml
name = "mysim"
title = "MySim"
description = "Simulate X with MySim: the line a person choosing a plugin reads."
hints = """
What the simulator is for and how a model is set up, in a few lines. They go
into every session's instructions.
"""
example_prompts = ["Run a small case and show me the result."]
```

`example_prompts` are starter tasks the web UI offers on its welcome screen
(put a simulate-and-plot one first). `review_hints`, also at the top, tells
the [session reviewer](review.md) what plausible values look like in this
field.

A simulator that runs as a program names it under `[[executable]]`, and the
Python or Julia packages the agent works with under `[python]` and `[julia]`;
[Plugins](plugins.md#a-plugin-is-a-folder) lists those keys. The OPM Flow
plugin Makker ships is made this way, without a Julia environment of its own.

## 3. A Julia environment of its own

A simulator that runs in Julia brings its packages in `julia_env/`, so they
are resolved together, with their bounds, and compiled once per machine.
`plugin.toml` names what a session loads:

```toml
[julia]
imports = ["Jutul", "MySim"]
package = "MySim"
warm_package = "MakkerMySim"
```

`imports` is what the agent is told it can `using`, and is loaded at the
start of a session. `package` is the plugin's own package, the one
`makker doctor` checks is resolved in the environment (default: the last
import).

### The packages

`julia_env/Project.toml` lists the packages a project gets. Makker resolves
them once per machine together with its base packages, and a project's Julia
environment is a copy of that, with the packages of the project's other
plugins added where they fit. Keep compat loose and do not commit a
`Manifest.toml`, so that the environment resolves when it is prepared. Declare
the shared `Makker` package as a relative `[sources]` path dependency (copy
the entry from a plugin Makker ships, such as
`plugins/bundled/mocca/julia_env/Project.toml`). Its single source lives in
`src/makker/julia_runtime/`, and Makker puts it, and your warm package, at
one place on the machine that every environment names.

The REPL itself needs no dependency in the environment. Its Julia server is
standard-library only.

### The warm package

`julia_env/MakkerMySim/` is a small Julia package whose only job is
precompilation. Start from a shipped plugin's and adapt the workload:

- `@recompile_invalidations` around the imports, so the simulator and the
  plotting stack are compiled together.
- Every Makie backend a session can hold at once (`GLMakie`, `WGLMakie` and
  `CairoMakie`), imported inside that block.
- The shared `Makker` package, imported inside that block too, and declared
  in the warm package's own `[deps]`. That makes it a dependency rather than a
  sibling, which is what lets a session load it by loading this one.
- A `_warm()` function running the smallest representative solves and the
  plotters your skills teach. Build each figure under GLMakie and save it
  through GLMakie and CairoMakie, and build it once more with WGLMakie active
  (`Makker.warm_figure` and `Makker.warm_web_figure` do both). GLMakie writes the
  terminal's pictures, WGLMakie builds the web UI's live figures, GLMakie or CairoMakie
  draws their still pictures (`gl_draws` in `web_plots.jl`), and none of these is warm
  from another. `run_ensemble` knows a warm package by this function, and loads
  it on its workers too.
- A `@compile_workload` whose whole body is `try _warm() catch end`.

This is what makes the difference between a first solve in seconds and one in
minutes, and the same for the first plot. Name it as `warm_package` in
`plugin.toml`, and it is loaded in the background at session start. A plugin
works without one, with a slow first solve.

Five things are easy to get wrong here, and all of them fail silently:

- Bake the models people build. Julia compiles a solver for the types of a
  model, such as its fluid phases and its mesh, so a workload on another kind
  of model leaves the first solve slow. Run a tiny one of each common kind.
- Bake the plotter the skills teach, not a cheaper relative of it. The
  workload only warms the call it actually makes. A skill that teaches an
  interactive explorer is not served by baking the plain mesh plotter
  underneath it.
- Activate GLMakie before building a native figure. A Makie backend activates
  itself on load, so whichever you imported last is current, and the
  interactive plotters refuse to build under a non-interactive one.
- Bake in the world the session runs in. Loading a Makie backend invalidates
  code specialised against the backends already loaded, and that reaches well
  past plotting into the solver. A backend the session loads later than the
  warm package therefore discards part of the bake, solve included, so the
  warm package has to load them all up front.
- Load the warm package first, not alongside. A pkgimage is only valid for
  the world it was baked in, so the order the session loads packages in has
  to match the order they were built in, and the shared `Makker` package is
  built after the simulator's imports. Loading it ahead of the warm package
  instead invalidates whatever the bake inferred through a method it brings,
  which is then rebuilt at first use. Depending on it, so that one `using`
  pulls in both, makes the session's order the baked order by construction;
  getting this wrong costs tens of seconds on the first solve and plot.

The `try` is required (a precompile without a display has no GL and must still
bake the solve), which is why the workload lives in `_warm()`:
`tests/test_simulators_smoke.py` calls it directly, without the `try`, so a
workload that has stopped baking anything fails a test instead of quietly
making every first call slow again.

## 4. CI

For a plugin in this repository with a Julia environment, add it to the
matrix in `.github/workflows/simulators.yml`. Its environment and integration
smoke test then run on every PR and push, plus the weekly and manual full
runs. The weekly run catches upstream releases that break the environment.

## Trying it

```sh
mkdir try-mysim && cd try-mysim
makker plugins add ~/code/mysim     # or `mysim`, for one found by name
makker plugins                      # what it needs, and whether it is here
makker
```

Where the plugin has a Julia environment, the first session compiles it,
which takes minutes. For a plugin found by name, `makker setup --with mysim`
does that ahead. In a checkout of this repository, run the commands with
`uv run`.

To develop against a local checkout of the simulator package, name it in the
folder's `.makker/config.toml` and agree to it with `makker plugins trust mysim`;
the next session develops it into the folder's environment:

```toml
[plugin.mysim]
source_path = "/path/to/MySim.jl"
```

The checkout resolves at its real path, so the agent can read and edit the
package source itself.

## Trying a new simulator version

The `[compat]` of the plugin's `julia_env/Project.toml` names the simulator
versions the plugin's skills were written for. A simulator developer can still
run Makker against a newer version, to check that the agent copes and to
update the skills before release:

- A local checkout ahead of the registry: `source_path` in the folder's
  config develops it in, and the checkout's own `[compat]` replaces the
  prepared bounds on the simulator and on every package the checkout bounds
  itself. So an unreleased JutulDarcy that needs a newer Jutul resolves. It
  stays developed in when Makker renews the environment.
- A release newer than the bound: widen the bound in the plugin's
  `julia_env/Project.toml` (in a plugin folder of your own, or a checkout of
  this repository). The machine prepares the plugin's packages again at the
  next session that uses it, or with `makker setup --with <name>`, and each
  project's environment follows. A bound widened only in a project's
  `.makker/julia-env/Project.toml` holds until the machine's packages are
  prepared again, which makes the environment anew from them.

Once the skills are updated, raise the bound in the plugin's
`julia_env/Project.toml`, so every project gets the version.
