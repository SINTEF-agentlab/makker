# Makker

## Purpose

Makker is an AI agent for computational science, built on Deep Agents.
What a session works with comes as plugins: folders with guides, what they
need, and for a simulator that runs in Julia its Julia environment. The
simulators it ships with today come from the Jutul ecosystem, with OPM Flow
beside them.

## Working rules

- Prefer the live REPLs (Julia and Python) and the installed packages' source
  over model memory.
- Use the persistent REPLs incrementally. Run the smallest useful probe first,
  inspect the result, then extend.
- Treat the installed packages and programs as the source of truth for APIs
  and examples.
- Keep Julia execution serialized unless the runtime explicitly supports
  concurrency.
- A new folder gets a copy of the Julia environment prepared on the machine;
  `makker setup --with <plugin>` prepares one ahead, `--force` again with
  today's versions. Use `--julia-project` only to run against another
  environment.
- Prefer Deep Agents memory and skills for reusable guidance; keep custom
  Python to what deepagents does not do: the REPLs, plugins, jobs, MCP,
  pictures and the trace.

## Validation

- Default suite (no Julia): `uv run pytest -q -m "not integration"`
- Integration suite (requires Julia + an instantiated env): `uv run pytest -q -m integration`.
  Envs instantiate from `Project.toml` + `[sources]`.
  `tests/test_simulators_smoke.py` loads each simulator with `using <Sim>`.
- Live LLM (humans only, needs an API key and Julia): `uv run pytest tests/live/`
- Update transcript snapshots after renderer changes:
  `uv run pytest --snapshot-update tests/test_transcript_html.py tests/test_transcript.py`
- Python style (matches CI): `uv run ruff check .` then `uv run ruff format .`
- After editing Python, run `uv run ruff format` on touched paths (or rely on
  format-on-save / pre-commit if installed).
- Web UI (React + TypeScript in `interfaces/server/webapp`): `npm ci`, then
  `npm test` (vitest) and `npm run typecheck`. The server serves what
  `npm run build` writes to `interfaces/server/web_dist`, which git ignores: build
  it in each checkout where you want to see the UI. `hatch_build.py` builds it into
  every wheel and sdist, so end users install with `uv`/`pip` and never need Node.
- Desktop app (`desktop/`): `npm ci`, then `MAKKER_COMMAND=../.venv/bin/makker npm test`.

## Continuous integration

GitHub Actions workflows:

- `ci.yml`: every PR and push to `main`. `lint` (ruff); `test` across Linux/Windows/macOS
  on Python 3.12, plus Linux on 3.14, the newest Python `uv tool install` tends
  to pick (`pytest -m "not integration" -n 2 --dist loadfile`, no Julia);
  `web-ui` (`npm ci`, typecheck, tests, then builds the package, serves the web
  UI in it, and runs the `pages` eval suite on a scripted model, with that UI in Chrome).
- `simulators.yml`: runs JuliaKernel (Linux and Windows on Julia 1.13), with
  live figures beside running code (`tests/test_live_figures.py`, on a stand-in for
  Makie) and whole eval samples on scripted models
  (`tests/integration/test_eval_end_to_end.py`), and all four simulator integration jobs
  on every PR and push to `main`, plus weekly Monday and manual runs. The
  JutulDarcy smoke job also runs real plot and ensemble tests, and an eval sample plotting
  on each surface. The weekly and manual runs add Julia 1.12 (kernel and smoke
  jobs) and 1.10, the oldest supported (kernel). Each smoke job instantiates
  its env from current upstream, precompiles, and runs `test_simulators_smoke.py`.
  A fifth job, `julia-base`, prepares the base packages every project's
  environment starts from and checks a project's copy of them
  (`tests/integration/test_julia_base.py`). The weekly and manual runs also
  build a JutulDarcy system image and start a kernel from it (`sysimage` job), and
  solve in a Julia task on macOS, where that has frozen Julia (`macos-threads`).
  Depots are cached by Julia version, simulator, resolved dependencies, and Julia
  source; no Manifests are cached or committed for CI.
- `deps-canary.yml`: weekly and manual only. Resolves the newest stack,
  ignoring the pin, and fails when the suite does. It is the early warning for
  when the pin can move, and for what a new install gets: PyPI installs ignore
  the lock.
- `install.yml`: when an install script (`docs/install.sh`, `docs/install.ps1`),
  `hatch_build.py` or `makker setup` changes, and weekly. Runs the script on Linux, macOS and
  Windows with Makker from the checkout (`MAKKER_PACKAGE`) and `--yes
  --no-julia`. The scripts only install uv and Makker; all else is `makker
  setup` (`interfaces/cli/setup.py`).
- `desktop.yml`: when `desktop/`, an install script or the server (its web UI too)
  changes, and weekly. On Linux, Windows and macOS: `npm test` in `desktop/`, the installers, and
  the packaged app with the Makker of the checkout. `release.yml` calls it too.
- `docs.yml`: builds the MkDocs site on changes under `docs/`, publishing on
  `main`.
- `release.yml`: on a published GitHub release tagged `vX.Y.Z`, builds and
  uploads to PyPI, in two jobs: npm packages run in the first, and only the second
  can upload. After that `desktop.yml` builds the desktop app's installers, and a last
  job puts them on the release. The tag is the only source of the version.

`dependabot.yml` opens one PR a month with the newest versions of the actions, and one
with those of the desktop app's packages, Electron first of all.
`release.yml` names them by commit, and CI does not run it: read what changed in
`upload-artifact` and `download-artifact` before merging one.

## Local git hooks

One-time per clone: `uv run pre-commit install`. Commits then run Ruff format
and check on staged `.py` files. To verify the whole tree like CI:
`uv run pre-commit run --all-files`.

## Important paths

- `src/makker/paths.py`: the three runtime anchors (`PACKAGE_ROOT`
  (install), `workspace_root()` (CWD), `state_home()` (sessions)) and the path
  rule (`resolve_agent_path`: absolute as itself, relative under the
  workspace), the one place that maps agent-visible paths to real files.
- `src/makker/workspace.py`: workspace config
  (`.makker/config.toml`: `plugins`, `[plugin.<name>]`, an older
  `[simulator.<name>]` read), the paths of a project's Julia environment.
- `src/makker/settings_files.py`: how every settings file (TOML or JSON) is read
  and changed: in place, comments kept, one change at a time
  (`file_lock.py`), and `SettingsFileError` for one that cannot be read.
- `src/makker/session.py`: `Session`, the unit of work for one
  invocation.
- `src/makker/message_queue.py`: `Session.queue`, what the user sends while a
  turn runs, for the TUI and the web UI alike: messages for the agent's next step
  (`agent/queued.py` adds them before a model call, and `Jobs.cut_short` ends a
  long wait for them) and messages and commands for when the turn has ended,
  which the front end takes up (`_go_on` in `server/stream.py` and `tui/app.py`).
- `src/makker/projects.py`: the folders Makker has had sessions in, which the
  web UI lists as projects. A session works in its own folder
  (`Session.workspace`), whatever folder the process was started in: code that
  serves a session takes the folder from it, not from `workspace_root()`.
- `src/makker/models.py`: provider metadata and the model catalog
  discovery. `src/makker/context_budget.py`: the context budget (a model's
  window, where it came from, its compaction point) that the agent build,
  tool-result offloading (`agent/offload.py`) and the context displays all read. `src/makker/display.py`: display detection and Xvfb
  management for headless plotting.
- `src/makker/agent/builder.py`: deepagents wiring (composite backend,
  HarnessProfile registration, `build_agent` entry point). Custom tools sit
  alongside (`tools.py`, `plot_julia.py`, `memory.py`, `approval.py`,
  `turns.py`, `tool_events.py`, which puts tool calls on the turn's stream,
  `call_controls.py`, by which the user stops one call and not the turn,
  `call_order.py`, which runs the calls of one message in its order unless they only read,
  `replies.py`, which keeps each reply in LangChain's standard blocks, and
  `added_dirs.py`, which records `/add-dir` folders). `recovery.py` asks again
  after a reply that was cut off or left a tool call broken, and `rate_limit.py`
  waits out a provider's rate limit;
  `src/makker/tool_labels.py` holds the one friendly name per tool shared by the TUI,
  approval prompt, and transcript, and what a run of calls did ("Read 4
  files, ran Julia"; the web UI keeps a copy in `webapp/src/steps.ts`). What `plot_julia` does in Julia lives in the
  `julia_runtime/Makker` package (`plots.jl` draws for the terminal, `web_plots.jl` sizes,
  serves and saves a figure for the browser), and `plot_julia_src.py` writes the calls to
  it; `controls.jl` there lists and sets a
  figure's sliders, menus, buttons and 3D camera for the agent, and `live.jl` keeps
  the live figures answering while the session's code computes (the design is in
  `docs/julia-kernel.md`); `julia_runtime/figures.jl`, which the
  session's Julia includes at its start, saves a still picture of what
  `run_julia` code displays or ends with. The full system prompt is assembled in
  `prompts.py`: one text for every session, from sections (how to work, where
  it works, Julia, Python, what the user sees, then one section of the same
  form per plugin; each rule stated once, there or in a tool's description).
- `src/makker/agent/subagents.py`: the subagents behind the `task` tool (the
  general-purpose one every session has, then the plugins') and the tool's
  text. What one does is recorded wrapped in `subagent` events by
  `trace/recorder.py`'s `SubagentRecorder`; `trace/subagents.py` says whose work
  is running and unwraps the events. A reader of the trace sees only the
  agent's own work unless it unwraps them. Front ends get them through
  `agent/turns.py` (`TurnSubagentEvent`).
- `src/makker/agent/subagent_repls.py`: the REPLs of the subagents at work, each
  subagent's own, made at their first use (`session_julia.py` starts the Julia ones)
  and ended with its `task` call. `session.julia` and `session.python` give whoever asks its own, so
  a tool that runs in a subagent must read them from the session at each call, not
  keep them. `julia/threads.py` says how many may have Julia at once.
- `src/makker/agent/skills.py`: where skills come from (bundled, then the
  user's `~/.agents/skills`, the state home's `skills/` and the workspace's
  `.agents/skills`; last wins), parsing a `SKILL.md` as deepagents does, and
  installing or removing one (`makker skills`, `interfaces/cli/skills.py`).
- `src/makker/mcp_servers.py`: the MCP servers a user adds (no FastMCP, like
  `agent/skills.py`): the files (the state home's `mcp.json`, the workspace's
  `.mcp.json`, `--mcp-config`; last wins), `${VAR}` expansion, checks, and the
  add/remove/enable/allow/trust edits behind `makker mcp`
  (`interfaces/cli/mcp.py`) and the web dialog (`server/routes/mcp.py`).
  `agent/mcp_tools.py` connects them for a session (`McpHub`: one FastMCP client
  per server, one `Plugin` named `mcp:<server>` each), shapes their results,
  and signs in (`makker mcp login`). `trust.py` keeps what the user agreed a
  folder may start, in the state home. `agent/pictures.py` saves a picture a
  tool returns as an artifact and shrinks the model's copy (shared with
  `plot_julia`); `agent/show.py` is the `show` tool, which does the same for a
  picture or a film any program wrote to a file, and pins an HTML page in the
  web UI's side panel, served closed off (`docs/pictures.md` is the contract). `pictures.py` also shows the figures a `run_python` call made
  and keeps a copy of the pictures a reply links. `agent/pages.py` is the `use_page`
  tool: the window that has the chat open runs a script on a page of the side panel
  (`Session.ask_window`, set by `server/stream.py`; the page's half is
  `webapp/src/canvas/pages.ts`), a website only in the desktop app.
- `src/makker/eval/skill_tests.py`: a skill's own tests, the Agent Skills
  files in its `evals/` folder (`eval_queries.json`, `evals.json`), as Inspect
  tasks, and runs with a skill and without (`makker skills test`,
  `makker eval --skill/--without-skill/--compare-skill`).
- `src/makker/skills/`: the skills every session has, whatever its plugins.
- `src/makker/julia/`: the `JuliaSession` Protocol (`session.py`), the
  Julia toolchain checks (`requirements.py`), the `Pkg` steps behind an
  environment (`env_setup.py`), the warm-up package (`warmup.py`),
  the cores and memory Makker may use (`machine.py`), and `run.py`, through which every one-shot `julia` runs (version probe, `Pkg`
  steps, image build). `fetch.py` is Makker's own Julia, which `makker setup`
  downloads for a machine without one (the version and its checksums are
  listed there) and which then comes first on the process's PATH.
  `prepared.py` holds what is prepared once per machine in the state home (the
  base packages of `base_env/Project.toml`, each plugin's Julia packages with
  them, and the runtime and warm-up packages at one place each) and makes
  every project's environment as a copy of it (`project_env`), with the Julia
  packages of each plugin on the list; a plugin whose packages do not fit
  gets one of its own at `.makker/julia-envs/<name>`. `repl.py` is the Julia
  REPL: made at its first call, or begun behind the session when a plugin
  brings Julia packages, and started again on another environment
  (`reset_julia(environment=...)`). `makker setup`
  (`interfaces/cli/setup.py`) fetches Julia where there is none and prepares
  the base ahead.
- `src/makker/kernel/`: the backend, a self-contained, supervised
  runtime for a persistent code session (`kernel.py`, with a stdlib-only server
  per language: `server.jl` and `server.py`, same frames) with live output and
  SIGINT interrupt, `work.py`, which tells how long it has computed nothing, and
  `lazy.py`, one started on its first call (what both REPLs are). Splittable into a
  standalone package.
- `src/makker/progress.py`: what a REPL is at while it gets ready (each REPL's
  `Progress`, each time a `Setup`), which any code on the way reports to with
  `progress.step`. `SessionHost._follow` records it and tells the front ends;
  `julia/progress.py` reads the steps and counts out of what Julia prints.
- `src/makker/python/`: the Python REPL beside the Julia one: the project's
  `.makker/python-env` (`env.py`) and the REPL on it (`repl.py`).
  `src/makker/python_runtime/` is on that session's import path, not Makker's:
  `makker_figures.py`, the matplotlib backend that hands a session's figures
  over (it runs in the project's Python, so standard library and matplotlib
  only), and `makker_session.py`, which the session runs at its start so that
  figures are handed over whatever backend the code picks.
- `src/makker/jobs/`: work that outlives one tool call. `runner.py` (stdlib
  only) supervises one command in a process of its own and records how it
  ended under `.makker/jobs/<n>/`; `manager.py` starts, queues by cores, waits
  and stops, and turns a long REPL call into a job. The tools are in
  `agent/job_tools.py`, the overview in `makker jobs`. `MAKKER_JOBS=0` turns them off.
- `src/makker/plugins/`: everything a session works with is a plugin, and a
  plugin is a folder (`folder.py`): another agent's plugin as it is (the Agent
  Plugins standard's `plugin.json` and `mcp.json`, or Claude Code's layout),
  with a `plugin.toml` for what Makker adds; what each needs, its skills, its
  MCP servers, the plugins it brings along, and for one with a `julia_env/` a
  Julia environment of its own. `finding.py` looks folders up by name, reads a
  list of them one way, and holds back the environment of a folder that came
  with the project until the user agrees (`trust.py`). `requirements.py` checks
  what each needs. `environments.py` finds the plugins with an
  environment, each as the `Plugin` the Julia code works with. `base.py` has
  that class, one layer of a session (tools, skills, subagents, prompt text),
  and what installed packages publish under the `makker.plugins` entry point:
  a plugin folder's path, or a `Plugin` made in Python. `bundled/` holds the
  ones Makker ships (see below). The project's list is the
  `plugins` key of the workspace config (`makker plugins`, `--plugin`), where
  a new session starts (`listing.project_list`). No plugin of a list is set
  apart: each is a layer of the session, and the order only decides which
  keeps the project's Julia environment when packages do not fit together. A
  session keeps its own list (`listing.py`), which
  `SessionHost.change_plugins` changes for the agent's `add_plugin` and
  `remove_plugin` (`agent/plugin_tools.py`), the TUI's `/plugins` and the web
  dialog (`server/routes/plugins.py`).
- `src/makker/trace/`: SQLite event log and `TraceRecorder` middleware. `steps.py` reads
  a trace as numbered steps (a message, or a call with its result and pictures; the
  number is the event's id) for all that looks back: `study.py`, `history`, a page's steps.
- `src/makker/study.py`: the study a session is, its questions with what was tried for
  each and what the answer rests on. The agent keeps no log for it: one call to the
  session's model writes it from the trace when somebody opens it or a reply sends the
  user there, and again after each turn while it is open (`SessionHost.write_study`;
  `server/routes/study.py`, `webapp/src/components/Study.tsx`; `/study` in the TUI). It
  lies beside the trace as `study.json`, and `study_page.py` makes one HTML file of it.
  `readable.py` writes the numbers of both.
- `src/makker/agent/history.py`: the `history` tool, a search in this session and the
  project's others, of which the prompt names the newest. `agent/evidence.py` puts the
  steps a page links (`#step-12`), with the session's own files they ran, in its file, when
  `show` is asked for them (`with_steps`).
  `agent/ask.py` is `ask_user`: a question pauses the turn as an approval does
  (`agent/approval.py`), and only where somebody is there to answer
  (`ApprovalPolicy.attended`); the front end leaves the answers in `Session.answers`.
  `agent/next_steps.py` writes the card after a turn from which something follows, where
  the work stands and what could be next, in a call of its own (`SessionHost.suggest_next`).
- `src/makker/transcript/`: renderers that consume a trace
  (HTML transcript, markdown transcript).
- `src/makker/approval_preview.py`: the approval card body every surface
  renders for a pending tool call.
- `src/makker/session_host.py`: the one session bootstrap and turn-policy
  loop behind every front end. `SessionHost.start(plugins=[...])` takes
  `Plugin` objects an application makes in Python, beside the installed ones
  and the project's list. `src/makker/session_julia.py` is how the session's
  Julia, and a subagent's, comes up each time its REPL asks: environment, process
  and warm-up.
- `src/makker/interfaces/`: `cli`, the Textual `tui` (`app.py`, with its slash
  commands in `command_handlers.py` and `/model` in `model_switch.py`), and the `server`
  (FastAPI REST + per-session WebSocket). In `server/`, `app.py` has
  `create_app`, which composes the routers, the access guards (`access.py`) and
  the UI mount, and serves the page while a thread imports what sessions are built
  from (`agent/stack.py`): no route the page needs before a session may import
  LangChain; `routes/` holds the REST routers by group (sessions, models, settings,
  update, artifacts, skills, plugins, projects, mcp, jobs); `stream.py` is the per-session turn WebSocket; `live.py`
  the live-plot proxy and popout routes; `replay.py` reads a recorded session
  back for the browser; `archive.py` streams a project or a session as one zip; `deps.py` holds the shared state routes read from
  `app.state`, and `urls.py` the base-path URL helpers. The browser UI is a
  React + TypeScript app in `server/webapp/` (see its README), built into
  `server/web_dist/` (in the package, not in git).
  `server/updates.py`
  runs an update started from the browser: `uv tool upgrade`, the env step of
  `makker upgrade`, then a restart of the server into the new version.
  `server/background.py` is the server that runs on by itself (`makker web
  --background`), which the desktop app reaches on another machine over SSH.
- `desktop/` (repository root): the desktop app, an Electron window on the web UI of the
  Makker installed on the computer. `src/makker.js` finds or installs that and runs it as
  a child, `makker web --until-stdin-closes` (`cli/web.py`): it stops when the app's end
  of the pipe closes, and exits with code 75 to be started again after an update.
  `src/remote.js` is the same for another machine, over the system's `ssh`. Each has a
  window of its own (`Place` in `src/main.js`). What a
  page can ask of the app is `window.makkerDesktop` (`src/preload.cjs`, read by
  `webapp/src/desktop.ts`). It also allows the web UI a `<webview>` for websites
  (`canvas/SitePanel.tsx`), in a session of their own with no permissions. It knows
  nothing else of Makker: what the web UI can do is done there, for the browser too.
- `src/makker/interfaces/mcp/`: `makker mcp serve`, the session's tools for another
  agent over MCP. `server.py` is the protocol side; `runtime.py` the session,
  and the calls that outlast a client's time limit; `pages.py` the port behind
  the live-figure links; `specs.py` the tool list, which is every tool a
  session can have (both REPLs, jobs, the plugin tools) in every folder. A
  session starts as Makker's own does there, whatever its plugins, and its
  guides follow its plugins. A client gives a server
  seconds to answer, so the server starts without LangChain (`__main__.py`
  dispatches `mcp serve` before the CLI's commands load) and loads only the tools,
  not the agent stack, to list them. Codex and Copilot CLI start a plugin's
  server in the plugin's own folder and say nothing of the user's, so a server
  started there asks the client's model for the folder (`open_folder`).
- `plugins/makker/` and `.claude-plugin/marketplace.json` (repository root):
  Makker as a plugin for other agents (the server and one skill), and the
  catalogue that Claude Code, Codex and Copilot CLI all read. Each folder it
  lists is written in both layouts (`plugin.json` and `mcp.json`;
  `.claude-plugin/plugin.json` and `.mcp.json`), which
  `tests/test_plugins_for_other_agents.py` keeps the same. Makker leaves its
  own server out when it reads such a folder (`plugins/folder.py`).
- `tests/`: end-to-end, chat, CLI, and tool coverage. `tests/integration/`
  needs Julia; `tests/live/` needs an LLM provider key and Julia.

## Shipped plugins

Each lives under `src/makker/plugins/bundled/<name>/`. JutulDarcy, BattMo,
Fimbul and Mocca bring a Julia environment; OPM Flow is a program with guides;
`reservoir` brings JutulDarcy and OPM Flow, with guides for the field; `ert`
brings OPM Flow, with guides for history matching. A plugin with an
environment owns three things:

- `plugin.toml`: name, title, description, the hints that go into the prompt,
  starter prompts, and under `[julia]` what a session loads (`imports`), the
  plugin's own package (`package`) and its warm-up package (`warm_package`).
- `julia_env/`: `Project.toml` declaring the deps the agent can `using`, plus a
  `Makker<Sim>/` warm package (a local `[sources]` path dep whose
  `@recompile_invalidations` + `@compile_workload` bakes that simulator's
  GLMakie-aware solve/plot into the precompile cache, so the first solve is fast).
  The shared `Makker` package (figure capture, ensemble helpers, generic-Makie
  warm-up) has a single source in `src/makker/julia_runtime/` (also a
  relative `[sources]` dep). `julia/prepared.py` resolves and compiles the
  list once per machine with the base packages, and holds `Makker` and each
  warm package at one place in the state home (`julia/runtime/Makker`, and
  `julia/runtime/<name>-<digest>` for a plugin's), where
  every prepared environment and every project's copy names it. No
  `Manifest.toml` is committed (gitignored). The warm package is an
  optimisation: when it cannot be precompiled the env records it
  (`.makker-warm-failed`) and sessions load without it (`julia/warmup.py`,
  `WarmPackage`).
- `skills/<skill-name>/SKILL.md`: markdown skills surfaced via the
  deep-agents skill system.

Each shipped folder is also written for other agents (`plugin.json`,
`mcp.json` and Claude Code's layout beside them) and listed in the catalogue
(see `plugins/makker/` above). Add one by creating the folder; nothing lists
them in code. A folder of the same shape outside the repository works the
same way (`docs/adding-a-simulator.md`).

`src/makker/plugins/computer_use/` has the same shape and is on no list: a guide and an
MCP server, Cua Driver, for the programs open on the user's computer. The user turns it
on in Settings (`computer_use` in the user config), and `listing.with_settings` puts it
in every session that has MCP servers.

## deepagents / langgraph private-surface contacts

We pin deepagents (see `[tool.uv] exclude-newer` in `pyproject.toml`) and
touch a few non-public surfaces. `tests/test_deepagents_canaries.py` asserts
each one still exists, so a bump fails at test time rather than degrading
silently at runtime. A langgraph or langchain deprecation fails the suite too
(`filterwarnings` in `pyproject.toml`): move off what is going, do not silence it.
The contacts:

- `agent/turns.py` + `makker/lab/fakes.py`: read the parts of the graph's public
  stream (`astream(version="v2")`). Not private, but the shape matters: a canary
  drives one tool call through the real graph and requires the parts the fakes
  make. Tool calls reach the stream from our own middleware
  (`agent/tool_events.py`), not from langgraph's tool events.
- `agent/replies.py`: converts each finished reply to LangChain's standard blocks
  and marks it `output_version: "v1"`, the mark LangChain's clients go by. The
  provider a model is comes from `_get_ls_params`. It hears the calls as they are
  written through a callback in the runnable config, to drop the ones that are not
  whole, which `astream` would run. `tests/test_streamed_replies.py`
  runs a chat on a stand-in of each provider's API and goes on with every other.
- `agent/summarization.py`: manual `/compact` composes the summarization
  middleware's private engine methods. Guarded by a `hasattr` sweep that
  degrades to a clear "unavailable" message.
- `agent/history.py`: wraps the summarization middleware's
  `_build_new_messages_with_path`, so that a compacted conversation says that `history`
  has the rest instead of naming deepagents' file. `tests/test_history.py` drives it.
- `agent/replies.py`: takes the provider a model is from `_get_ls_params`.
  `tests/test_switched_chats.py` sends a Claude reply through the real OpenAI client.
- `agent/openrouter.py`: overrides `ChatOpenRouter._create_message_dicts` to
  serialize canonical tool images until upstream supports them, and to send
  a streamed reasoning detail's `format` once instead of concatenated. Tests exercise
  the real SDK with mocked HTTP for ordinary and streaming requests.
- `agent/backend.py`: subclasses `CompositeBackend` (overriding `glob` for
  Windows drive patterns, and `write` so that a subagent's large results, which
  deepagents writes to `large_tool_results/`, get a folder of their own) and
  `LocalShellBackend` (overriding `write`/`edit`/`delete` to refuse depot
  writes, `read` to leave out the pictures encoded in a page, and the private `_execute` to refuse a plain
  `julia` (one without `--project`) and, in a session with a Python REPL, to make
  the project's Python environment for a bare `python` or `pip`, reading `cwd` to
  resolve relative paths). `_env`, which `_execute` reads for each command, is a
  property there, so that environment is on the path once it is made.
  The guard is on `_execute`, not `execute`, because upstream only kills a
  cancelled command when `execute` is not overridden; a canary checks both. A
  subclass breaks loudly if a base method's signature moves, but a narrowed override degrades quietly, which is
  why `_execute` forwards `**kwargs`. On Windows it also gives `deepagents.backends.local_shell` a
  `subprocess.Popen` that reads a command's output as UTF-8, which `in_shell` has it print, and ends all of a command that is cut short. After the real-paths refactor nothing
  routes through a mount, so `added_dirs.py` only records the added folders;
  every tool already reaches them by absolute path.
- `agent/real_paths.py`: wraps `deepagents.backends.utils.validate_path` (and
  the copies the filesystem middleware and skill loader import) so a relative
  path stays relative for the backend to resolve, instead of being rooted at
  `/`, and a Windows drive path is accepted. `tests/test_real_paths.py` drives
  the real file tools through it.
- `agent/skills_middleware.py`: subclasses `SkillsMiddleware` and takes its
  slot by name. It loads through a fresh stock instance over the folders that
  exist (a user skills folder often doesn't), drops turned-off skills, and hides
  `disable-model-invocation` skills from the prompt's list by overriding
  `modify_request` on a copy of the state. `abefore_model` lists the skills
  again when a message that joined the turn (`agent/queued.py`) asks for it. It
  also quiets the stock loader's logger. `agent/skills.py` mirrors deepagents' `SKILL.md` parse rules.
  `tests/test_skills.py` checks both against the real middleware.
- `agent/builder.py`: builds `execute`'s description from deepagents'
  `EXECUTE_TOOL_DESCRIPTION`, replacing its phrase "in an isolated sandbox"
  (Makker's shell is the user's machine); a canary fails when the phrase moves.
  `task`'s description is replaced whole (`agent/subagents.py`), keeping
  deepagents' `{available_agents}` field. The todo list is LangChain's
  `TodoListMiddleware` with its own tool text and
  its prompt section left out (`wrap_model_call` passes the request through).
- `trace/subagents.py`: reads `lc_subagent_tool_call_id`, which deepagents puts
  in a subagent's run config, to tell which `task` call a subagent works for. If
  it moves, a subagent's work is recorded as the agent's own; a canary checks it,
  and `tests/test_subagents.py` drives the real `task` tool.
- `tests/test_builder.py`: imports
  `deepagents.profiles.harness.harness_profiles._harness_profile_for_model`
  to assert our profile resolves for built model instances. It also pins the
  exact tool set the framework installs, since a bump can add or drop one.

## MCP client beta-surface contacts

`langchain.mcp` is in beta and FastMCP's client moves fast.
`agent/mcp_tools.py` builds each tool with `langchain.mcp.as_langchain_tool`,
reads a failed call's text from `_MCPToolError.tool_content`, hands it
a client wrapper whose `call_tool` adds FastMCP's per-call `progress_handler`
and which starts a stopped server again at the next call (told by the SDK's
`ConnectionClosedError`), and signs in through FastMCP's `OAuth`, its
`TokenStorageAdapter` and `key_value`'s `FileTreeStore`. A session's `OAuth` overrides `async_auth_flow`
(cut short at the first refusal, before the SDK's discovery and client
registration), `_initialize` (the authorization server's metadata, the SDK's
`OAuthContext.oauth_metadata`, which `makker mcp login` stores beside the
tokens) and `redirect_handler`. FastMCP's import gives its logger a terminal
handler, which `mcp_tools` removes, with the SDK's `mcp.client.auth`. The MCP
client turns every HTTP error but 404 into one generic error, so a 401 is noted
by the request's own `httpx2.Auth` (`_NoteRefusal`). `test_beta_surfaces_we_rely_on`
in `tests/test_mcp_servers.py` checks each one.

## Julia scheduler private-surface contacts

`kernel/server.jl` interrupts an eval that waits by reading a task's `queue` and
`Base.workqueue_for`. Its `KernelThreads` has a thread stand still with
`jl_set_task_tid`, `jl_task_get_next` and `jl_wakeup_thread`, and passes on a wakeup
meant for any interactive thread with `Base.checktaskempty` (Julia 1.13 wakes only
one); every session keeps its second interactive thread idle that way. The event loop
gets a thread of its own there with `Base.Experimental.make_io_thread` (Julia 1.12).
`julia_runtime/Makker/src/live.jl` gives the idle thread to the live figures, and
decides from the same run queue what runs next on the session's thread. To tell which
code uses figures it reads lowered code (`Base.uncompressed_ast`, where `Package.name`
is a `getproperty` call of its own), `Base._methods_by_ftype`, `Base.binding_module`,
`Base.get_extension` and `Base.identify_package`. It hears of HYPRE and Polyester being loaded from
`Base.package_callbacks`, and takes the worker Polyester has on that thread out of use
with `PolyesterWeave.request_threads`.
All of them are in Julia 1.12 and 1.13 as used, and those of
`KernelThreads` in 1.10 too; `tests/test_juliakernel.py` and
`tests/test_live_figures.py` drive them, and CI runs both on each supported Julia.

## Inspect AI private-surface contact

`eval/solver.py` imports `inspect_ai.model._model.record_and_check_model_usage`
to charge the calls of a session Makker runs on its own model to the sample, as
Inspect does for its own (usage, cost, token limit). Imported at module level,
so a move fails at import; `tests/integration/test_eval_end_to_end.py` checks
the usage and the limit.

## WGLMakie private-surface contacts

Live web plots render through `julia_runtime/Makker/src/web_views.jl`: a new
browser connection closes the figure's earlier view and drops WGLMakie's cached
render data, because WGLMakie 0.13 closes a shared scene when any view closes. It
calls `WGLMakie.render_with_init` and `delete_wgl_robj!`, reads `Screen.session`,
and deletes the `:glyph_data` plot attribute. It runs on WGLMakie 0.13.13 up to
0.14 and falls back to `WithConfig` elsewhere; `tests/integration/web_views.jl`
asserts CI's resolved version is in that range.

`MakkerWebViews.serve` hands Bonito's server a handler that runs
`Bonito.HTTPServer.delegate`, what the server does on its own, on the figures'
thread. Bonito takes one from 5.3 (`Bonito.Server.handler`); on older ones, live
figures wait for Julia as they did before. `show_labels` there takes hovers from
`Scene.data_inspector`'s `hover_channel` and calls `Makie.on_hover`, as Makie's own
task for them does on the session's thread; where the field is gone, hover labels wait
for Julia. `test_a_live_figure_opens_while_julia_computes` checks it.

WGLMakie takes no touch, so `add_touch!` there hands the figure's page `touch.js`,
which turns fingers into the mouse, wheel and key events WGLMakie listens to on its
canvas (`scene.screen.canvas`), and `touch_areas`, what lies where in the figure.

WGLMakie stores letters, colour maps and volumes as 32-bit float textures with linear
sampling, which iPhones cannot read: a figure there has no text. `float_textures.js`
wraps WebGL's `texStorage`/`texSubImage`, in the order three.js calls them. Where the
device lacks `OES_texture_float_linear` it keeps them as 16-bit floats, and data that
16 bits cannot tell apart as 32-bit ones without smoothing.

A click reaches a live figure that picks on it because `repair_picking!`
(`julia_runtime/Makker/src/web_plots.jl`) replaces `Makie.getscreen` and
`WGLMakie`'s `pick` once per session. A replacement that no longer applies is
printed as a warning, and `tests/integration/web_plots.jl` fails.

The web UI keeps the page of a figure whose tab is hidden. `rest.js` takes the canvas's
size and the drawing (`screen.canvas`, `renderer.render`, `picking_target`) from it until
it is shown again, or `toDataURL` asks for its picture, and draws it then with
`WGL.render_scene`. Without that each hidden figure holds hundreds of MB of graphics memory.

A film recorded while WGLMakie is active is drawn by CairoMakie:
`julia_runtime/Makker/src/plots.jl` adds `Makie.VideoStream` methods for each
type in `Makie.FigureLike` that `invoke` Makie's own method for the whole
union. Where that method is gone, they are not added and `record` is Makie's
alone; `tests/integration/test_julia_plot_integration.py` records one.
