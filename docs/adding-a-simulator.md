# Adding a simulator

A simulator that runs in Julia is a [plugin](plugins.md) that brings a Julia
environment of its own: a folder with a `plugin.toml`, the environment, and
skills. Nothing else changes, because Makker finds the folder and reads it
like any other plugin.

```
mysim/
  plugin.toml         # what it is, and what a session loads
  julia_env/          # Project.toml + MakkerMySim/ warm-up package
  skills/             # one folder per skill, each with a SKILL.md
```

The folder goes where plugins are found:

- **On your machine**, added to a project by its path (`makker plugins add
  ~/code/mysim`), or in `plugins/` in Makker's data folder, where every
  project finds it by name.
- **In your own Python package**, for others to install. The package ships the
  folder and publishes its path under an entry point. See
  [building your application](extending-for-your-application.md).
- **In this repository**, under `src/makker/plugins/bundled/<name>/`, to
  contribute it to Makker itself.

There is no list to edit and no core code to change.

## 1. `plugin.toml`

```toml
name = "mysim"
title = "MySim"
description = "Simulate X with MySim: the line a person choosing a plugin reads."
hints = """
What the simulator is for and how a model is set up, in a few lines. They go
into every session's instructions.
"""
example_prompts = ["Run a small case and show me the result."]

[julia]
imports = ["Jutul", "MySim"]
package = "MySim"
warm_package = "MakkerMySim"
```

`imports` is what the agent is told it can `using`. `package` is the plugin's
own package, the one `makker doctor` checks is resolved in the environment
(default: the last import). `example_prompts` are starter tasks the web UI
offers on its welcome screen (put a simulate-and-plot one first).
`review_hints`, also at the top, tells the [session reviewer](review.md) what
plausible values look like in this field.

The other keys of a plugin work here too: programs it needs, Python packages,
MCP servers, other plugins it brings ([plugins](plugins.md)).

## 2. The Julia packages

`julia_env/Project.toml` lists the packages a project gets. Makker resolves
them once per machine together with its base packages, and a project's Julia
environment is a copy of that, with the packages of the project's other
plugins added where they fit. Keep compat loose and do not commit a
`Manifest.toml`, so that the env resolves when it is prepared. Declare the
shared `Makker` package as a relative `[sources]` path
dependency (copy the entry from a plugin Makker ships, such as
`plugins/bundled/mocca/julia_env/Project.toml`). Its single source lives in
`src/makker/julia_runtime/`, and Makker puts it, and your warm package, at
one place on the machine that every environment names.

The kernel itself needs no dependency in the env. Its Julia server is
standard-library only.

## 3. The warm package

`julia_env/MakkerMySim/` is a small Julia package whose only job is
precompilation. Start from a shipped plugin's and adapt the workload:

- `@recompile_invalidations` around the imports, so the simulator and the
  plotting stack are compiled together.
- Every Makie backend a session can hold at once (`WGLMakie` as well as
  `GLMakie`), imported inside that block.
- The shared `Makker` package, imported inside that block too, and declared
  in the warm package's own `[deps]`. That makes it a dependency rather than a
  sibling, which is what lets a session load it by loading this one.
- A `_warm()` function running the smallest representative solve and the
  plotters your skills teach, each figure saved through GLMakie *and*
  CairoMakie (GLMakie writes the durable record and CairoMakie is its fallback,
  and neither rasterisation is warm from the other).
- A `@compile_workload` whose whole body is `try _warm() catch end`.

This is what makes the difference between a first solve in seconds and one in
minutes, and the same for the first plot. Name it as `warm_package` in
`plugin.toml`, and it is loaded in the background at session start. A plugin
works without one, with a slow first solve.

Three things are easy to get wrong here, and all of them fail silently:

- **Bake the plotter the skills teach, not a cheaper relative of it.** The
  workload only warms the call it actually makes. A skill that teaches an
  interactive explorer is not served by baking the plain mesh plotter
  underneath it.
- **Activate GLMakie before building a figure.** A Makie backend activates
  itself on load, so whichever you imported last is current, and the
  interactive plotters refuse to build under a non-interactive one.
- **Bake in the world the session runs in.** Loading a Makie backend
  invalidates code specialised against the backends already loaded, and that
  reaches well past plotting into the solver. A backend the session loads
  later than the warm package therefore discards part of the bake, solve
  included, so the warm package has to load them all up front.
- **Load the warm package first, not alongside.** A pkgimage is only valid for
  the world it was baked in, so the order the session loads packages in has to
  match the order they were built in, and the shared `Makker` package is
  built after the simulator's imports. Loading it ahead of the warm package
  instead invalidates whatever the bake inferred through a method it brings,
  which is then rebuilt at first use. Depending on it, so that one `using` pulls
  in both, makes the session's order the baked order by construction; getting
  this wrong is worth tens of seconds on the first solve and plot.

The `try` is required (a context-less precompile has no GL and must still bake
the solve), which is exactly why the workload lives in `_warm()`:
`tests/test_simulators_smoke.py` calls it directly, without the swallow, so a
workload that has stopped baking anything fails a test instead of quietly
making every first call slow again.

## 4. Skills

Add at least `skills/<name>-overview/SKILL.md`: what the package does, the
canonical entry points, the standard workflow, where the examples live. Write
for a model that reads the package source at its real `pkgdir` path and has a
live REPL. Point at things to read and probe rather than duplicating the
documentation. See [improving the agent](improving-the-agent.md) for how
skills are surfaced and when to use a skill versus the system prompt.

Frontmatter is YAML and must parse (quote a `description:` that contains a
colon). A repo test checks every skill, and a malformed one is skipped at
runtime with only a warning.

## 5. CI

For a plugin in this repository, add it to the matrix in
`.github/workflows/simulators.yml`. Its Julia environment and integration
smoke then run on every PR and push, plus the weekly and manual full runs. The
weekly run catches upstream releases that break the environment.

## Trying it

```sh
mkdir try-mysim && cd try-mysim
makker plugins add ~/code/mysim     # or `mysim`, for one found by name
makker plugins                      # what it needs, and whether it is here
makker
```

The first session compiles the environment, which takes minutes. For a plugin
found by name, `makker setup --with mysim` does that ahead. In a checkout of
this repository, run the commands with `uv run`.

To develop against a local checkout of the simulator package, name it in the
folder's `.makker/config.toml` and agree to it with `makker plugins trust mysim`;
the next session develops it into the folder's environment:

```toml
[plugin.mysim]
source_path = "/path/to/MySim.jl"
```

The checkout resolves at its real path (writable, since it is a dev checkout
rather than a shared-depot install), so the agent can read and edit the
package source itself.

## Trying a new simulator version

The `[compat]` of the plugin's `julia_env/Project.toml` names the simulator
versions the bundled skills were written for. A simulator developer can still
run Makker against a newer version, to check that the agent copes and to
update the skills before release:

- **A local checkout ahead of the registry.** `source_path` in the folder's
  config dev-links it, and the checkout's own `[compat]` replaces the prepared
  bounds on the simulator and on every package the checkout bounds itself. So
  an unreleased JutulDarcy that needs a newer Jutul resolves. It stays
  developed in when Makker renews the environment.
- **A release newer than the bound.** Widen the bound in the plugin's
  `julia_env/Project.toml` (in a plugin folder of your own, or a checkout of
  this repository). The machine prepares the plugin's packages again at the
  next session that uses it, or with `makker setup --with <name>`, and each
  project's environment follows. A bound widened only in a project's
  `.makker/julia-env/Project.toml` holds until the machine's packages are
  prepared again, which makes the environment anew from them.

Once the skills are updated, raise the bound in the plugin's
`julia_env/Project.toml`, so every project gets the version.
