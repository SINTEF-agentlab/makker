# Development

This page is the practical reference: setup, layout, tests, CI, policies.
The reasoning behind much of it, a codebase built with coding agents from
the start, is its own page: [agent-first development](agent-first.md).

## Setup

```sh
git clone <this-repo> && cd makker
uv sync
uv run pre-commit install
```

`uv sync` creates `.venv/` from `pyproject.toml` + `uv.lock`. Re-run it
when dependencies change. Inspect AI, which the bench runs on, is part of every
install. `uv run` also refreshes the checkout's installed version when its Git commit or
tags change; fetching a new release tag does not require a manual reinstall.

The web UI is not in git. To see it with `uv run makker`, build it first, with
[Node.js](https://nodejs.org/) 22.12 or newer:

```sh
cd src/makker/interfaces/server/webapp && npm ci && npm run build
```

`makker` says when it is missing or older than its source. The Python tests do
not need it.

## Repository layout

```
src/makker/
  paths.py         install / workspace / state-home anchors, path-resolution rule
  workspace.py     workspace config (.makker/config.toml), the project's env paths
  session.py       Session: the unit of one invocation
  session_host.py  the session bootstrap and turn loop behind every front end
  session_julia.py how a session's Julia comes up: environment, process, warm-up
  projects.py      the folders Makker has had sessions in
  models.py        provider metadata, model catalog
  credentials.py   user-global API-key storage
  settings_files.py  reading and changing the settings files in place
  mcp_servers.py   the MCP servers a user adds
  display.py       display detection, managed Xvfb for headless plotting
  agent/           deepagents wiring: builder, prompts, tools, turns, memory
  plugins/         the Plugin class, plugins as folders, the ones Makker ships (bundled/)
  skills/          the skills every session has
  julia/           Julia toolchain checks, Makker's own Julia, the environments
                   prepared on the machine and a project's copy, the Julia REPL
  python/          the Python REPL and the project's Python environment
  kernel/          the supervised REPL runtime (kernel.py + server.jl, server.py)
  julia_runtime/   the shared Makker Julia package, held once per machine
  python_runtime/  the figure backend on the Python REPL's import path
  jobs/            work that outlives one tool call
  trace/           append-only SQLite event log + recorder middleware
  transcript/      HTML / markdown / report renderers
  review/          session review (makker review)
  eval/            makker-bench: solver, scorers, runconfig, task suites
  lab/             fakes and the scripted-scenario lab
  interfaces/      cli/, tui/, server/ (web UI) and mcp/ (makker mcp serve)
desktop/           the desktop app: an Electron window on the web UI (its README)
tests/             default suite (integration/ needs Julia, live/ a provider key)
docs/              this documentation
```

## Tests

```sh
uv run pytest -m "not integration"   # the default suite: no Julia, no keys
uv run pytest -m integration         # the tests that need Julia
uv run pytest tests/live/            # one real-LLM smoke (needs a provider key)
uv run pytest --snapshot-update tests/test_transcript_html.py tests/test_transcript.py tests/test_report_renderer.py
```

The last line accepts changed renderer snapshots, deliberately.

How the tiers, gating, fakes, snapshots, and TUI pilot tests fit together
is its own page: [testing](testing.md).

## CI

The workflows in `.github/workflows/`:

- `ci.yml`, on every PR and push to main: lint (ruff check + format) and the default
  suite on Linux, macOS and Windows with Python 3.12, plus Linux on 3.14. Two
  pytest workers run test files in parallel; the workflow installs no Julia. A
  `web-ui` job typechecks and tests the web UI, then builds the package and
  serves the UI in it.
- `simulators.yml`, on every PR and push to main, weekly and by hand. A kernel
  job runs the live Julia kernel and whole eval samples on scripted models on
  Linux and Windows. A smoke job per plugin with a Julia environment
  (JutulDarcy, BattMo, Fimbul, Mocca) loads its packages; the JutulDarcy one
  also runs the plot and ensemble tests and an eval sample plotting on each
  surface. A `julia-base` job prepares the base packages every project's
  environment starts from and checks a project's copy of them. All run on
  Julia 1.13; the weekly and manual runs add 1.12 (kernel and smoke) and the
  oldest supported 1.10 (kernel), and build and test a sysimage. Every run
  resolves from `Project.toml` and `[sources]`, as a new project does; no
  Manifests are committed or cached.
- `deps-canary.yml`, weekly and by hand: resolves the newest Python stack,
  ignoring the `exclude-newer` pin, and runs the default suite. It fails when
  the suite does: a new install from PyPI ignores the lock and gets these
  versions.
- `install.yml`, when an install script, `hatch_build.py` or `makker setup`
  changes, and weekly: runs `docs/install.sh` and `docs/install.ps1` on Linux,
  macOS and Windows machines without uv, with Makker from the checkout
  (`MAKKER_PACKAGE`) and Julia left out.
- `desktop.yml`, when `desktop/` or what it relies on changes: tests the desktop app on
  the three systems, builds its installers, starts the packaged app with the checkout's
  Makker, has a chat in it on a stand-in for a model, installs it and has it update
  itself, and has it set Makker up where there is none. On Windows those tests click with
  the computer's own mouse.
  A run keeps the installers and the Makker they were tested with (`desktop-*` and
  `makker`), so a pull request's app can be tried before a release: set
  `MAKKER_PACKAGE` to the wheel's path, and the app sets that Makker up.
- `docs.yml` builds this site (below), and `release.yml` publishes a release
  (see [Releasing](#releasing)).

Each smoke job runs an explicit `Pkg.precompile()`, which throws if
a direct dependency fails to precompile. A bare `Pkg.instantiate()` only
auto-precompiles best-effort and exits 0, which can leave a lane green
while every env on the runner is broken.

Smoke jobs restore the latest Julia depot for their plugin, OS,
architecture, and exact Julia version, then instantiate and precompile normally.
`JULIA_CPU_TARGET=generic` makes compiled package images portable across runner
CPUs. After successful precompilation, the depot is saved under a key that hashes the
resolved Manifest and bundled Julia source. If that key was restored, nothing is
uploaded. Ordinary Python and docs changes therefore reuse the same archive; a
new upstream dependency or changed Julia source saves a new one. Main's caches are
available to PRs through GitHub's normal cache scoping.

The cache contains installed packages and compiled code, not the env's Manifest.
An upstream release can still trigger expensive precompilation, and an evicted
cache needs rebuilding. This preserves testing against current upstream without
lockfile updates, cache-specific dependency policies, or a cleanup workflow.

## The bench in the dev loop

Before and after a change to the prompt, a skill, or a tool, run the cheap
suites on the default model:

```sh
uv run makker eval canary guardrails
```

See [evaluation](evaluation.md) for scorers, RunConfig attribution, and
adding tasks.

## Dependency policy

Dependencies are locked (`uv.lock`) and resolution is pinned to a snapshot
date (`tool.uv.exclude-newer` in `pyproject.toml`). To move the whole stack
forward: bump that date, run `uv lock --upgrade`, run the suite, commit. Plain
`uv lock` keeps the versions already resolved, so it will not move anything.
To move one package, `uv lock --upgrade-package <name>`.

deepagents needs more care than the rest, because it owns the agent's tool
surface and the format of what those tools print. Stay on the stable line (not
the `aN` pre-releases), and check two things by hand on a bump, since neither
shows up as a failing import:

- The tool surface. The framework decides which file tools exist, so a bump can
  add one or stop installing one. `test_agent_tool_surface_is_pinned` pins the
  exact set and requires every mutating tool to be approval-gated.
- Tool output formats. Anything that parses what a tool prints is a contract the
  framework can change silently, so those tests build their input with the
  framework's own formatter rather than a hand-written sample.

Then run the live smoke, and in a real session try `/compact`, a streamed tool
and an approval.

The desktop app's packages are held by `desktop/package-lock.json`, and a monthly pull
request (`dependabot.yml`) moves them. Electron makes a new major version every eight weeks
and fixes the latest three, so take it in before a release.

## Releasing

The package version is derived from git tags by hatch-vcs, so a release is a
tag rather than a manual version bump. A tag `vX.Y.Z` builds as version
`X.Y.Z`; commits past it build as the next patch's `.devN` pre-release
(for example, two commits after `v0.2.0` build as `0.2.1.dev2+g<hash>`). The
runtime reads the version back through `importlib.metadata`
(`makker.__version__`), and the update checker compares it against the
latest release published on PyPI.

Publishing is automated by `.github/workflows/release.yml`, which runs when a
GitHub Release is published. One job builds the sdist and wheel, with the web UI,
and verifies the built version equals the release tag. A second one uploads them
to PyPI with trusted publishing (OIDC), so no API token is stored in the
repository. Trusted publishing is
configured once on PyPI (a publisher for owner `SINTEF-agentlab`, repository
`makker`, workflow `release.yml`, environment `pypi`) against a GitHub
Environment of the same name. When that is done, `desktop.yml` builds the desktop
app's installers and a last job puts them on the release, where
[the desktop app](desktop.md)'s download links and its own updates find them.

The installers are signed when these are set in the repository:

| Secret | What it is |
|---|---|
| `MAC_CERTIFICATE`, `MAC_CERTIFICATE_PASSWORD` | An Apple "Developer ID Application" certificate as a `.p12`, in base64, and its password |
| `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD`, `APPLE_TEAM_ID` | The account that has Apple notarize the app |
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | An application that may sign with [Azure Artifact Signing](https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart) (the role that signs with a certificate profile), and the variable `WINDOWS_SIGNING`: `{"publisherName", "endpoint", "codeSigningAccountName", "certificateProfileName"}` |

Without them macOS and Windows warn before the first start, and after an update macOS asks
again for the folders it guards, such as the Desktop, unless they were chosen in the app.

A release can be tried before it is made: a GitHub pre-release tagged `vX.Y.ZrcN` goes the
same way, to PyPI and with installers on its page. `uv` and the download links keep to
releases, and the app of a pre-release sets up the Makker that belongs to it.

Cutting a release:

1. Make sure `main` is at the commit to ship and CI is green.
2. Create a GitHub Release with the tag `vX.Y.Z` targeting `main` (the UI
   creates the tag), and write the release notes.
3. Publishing the release triggers the workflow, which builds and uploads to
   PyPI, then adds the desktop app's installers to the release. Until they are
   there the download links find nothing, so run a job that fails again.
4. Verify with `uv tool install --reinstall makker`, then check that
   `makker --version` reports `X.Y.Z` and the new release shows on the
   PyPI project page.

## The docs site

The documentation in `docs/` doubles as an MkDocs Material site
(`mkdocs.yml` at the repo root):

```sh
uv sync --group docs
uv run mkdocs serve     # live-preview at http://127.0.0.1:8000
uv run mkdocs build --strict
```

Install the `docs` group (it pulls in `mkdocs-material`), not bare `mkdocs`:
a plain `uv pip install mkdocs` lacks the Material theme and fails with
`cannot find module 'material.extensions.emoji'`. `uv run --group docs
mkdocs serve` also works without a prior `uv sync` if you prefer.

The `Docs` workflow checks the strict build on docs-touching pull requests
and deploys the site to GitHub Pages when docs change on main.

The architecture diagram (`docs/assets/architecture-light.svg` and
`architecture-dark.svg`) is drawn by a script, one layout in two palettes. To
change it, edit `docs/assets/architecture.py`, run it, look at both pictures
on the built site (`uv run mkdocs serve`), then commit the script and both
SVGs:

```sh
uv run python docs/assets/architecture.py
```
