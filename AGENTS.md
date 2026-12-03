# Makker

## Purpose

Makker is an AI agent for computational science, built on Deep Agents.
Simulators plug in as adapters. The ones it ships with today come from the Jutul
ecosystem and run in Julia.

## Working rules

- Prefer the live Julia session and simulator source code over model memory.
- Use the persistent Julia REPL incrementally. Run the smallest useful probe
  first, inspect the result, then extend.
- Treat the installed simulator packages as the source of truth for APIs and
  examples.
- Keep Julia execution serialized unless the runtime explicitly supports
  concurrency.
- Reuse a prepared Julia environment when its simulator and dependencies match;
  pass it with `--julia-project` instead of setting up a new env for each task.
  Refresh it when dependencies or the bundled Julia runtime change.
- Prefer Deep Agents memory and skills for reusable guidance; keep custom
  Python focused on Julia execution, simulator inspection, and trace capture.

## Validation

- Default suite (no Julia): `uv run pytest -q -m "not integration"`
- Integration suite (requires Julia + an instantiated env): `uv run pytest -q -m integration`.
  Envs instantiate from `Project.toml` + `[sources]`.
  `tests/test_simulators_smoke.py` loads each simulator with `using <Sim>`.
- Live LLM (humans only, needs API key): `uv run pytest tests/live/`
- Update transcript / report snapshots after renderer changes:
  `uv run pytest --snapshot-update tests/test_transcript_html.py tests/test_transcript.py tests/test_report_renderer.py`
- Python style (matches CI): `uv run ruff check .` then `uv run ruff format .`
- After editing Python, run `uv run ruff format` on touched paths (or rely on
  format-on-save / pre-commit if installed).
- Web UI (React + TypeScript in `interfaces/server/webapp`): `npm install`, then
  `npm test` (vitest) and `npm run typecheck`. It ships **pre-built** — after any
  change under `webapp/src`, run `npm run build` and commit the regenerated
  `interfaces/server/web_dist`. That committed bundle is what the server serves,
  so end users install with `uv`/`pip` and never need Node.

## Continuous integration

GitHub Actions workflows:

- `ci.yml`: every push/PR. `lint` (ruff); `test` across Linux/Windows/macOS
  on Python 3.12, plus Linux on 3.14, the newest Python `uv tool install` tends
  to pick (`pytest -m "not integration" -n 2 --dist loadfile`, no Julia);
  `web-ui` (`npm ci`, typecheck, tests, build, then fails if the committed
  `web_dist` differs from the build).
- `simulators.yml`: runs JuliaKernel (Linux and Windows on Julia 1.13), with
  whole eval samples on scripted models
  (`tests/integration/test_eval_end_to_end.py`), and all four simulator integration jobs
  on every PR and push to `main`, plus weekly Monday and manual runs. The
  JutulDarcy smoke job also runs real plot tests, and an eval sample plotting
  on each surface. The weekly and manual runs add Julia 1.12 (kernel and smoke
  jobs) and 1.10, the oldest supported (kernel). Each smoke job instantiates
  its env from current upstream, precompiles, and runs `test_simulators_smoke.py`.
  Depots are cached by Julia version, simulator, resolved dependencies, and Julia
  source; no Manifests are cached or committed for CI.
- `deps-canary.yml`: weekly and manual only. Resolves the newest stack,
  ignoring the pin, and reports to the run summary without ever marking a
  commit red. It is the early warning for when the pin can move.
- `docs.yml`: builds the MkDocs site on changes under `docs/`, publishing on
  `main`.
- `release.yml`: on a published GitHub release tagged `vX.Y.Z`, builds and
  uploads to PyPI. The tag is the only source of the version.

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
  (`.makker/config.toml`), simulator auto-detect, Julia-env bootstrap.
- `src/makker/session.py`: `Session`, the unit of work for one
  invocation.
- `src/makker/models.py`: provider metadata and the model catalog
  discovery. `src/makker/context_budget.py`: the context budget (a model's
  window, where it came from, its compaction point) that the agent build,
  tool-result offloading (`agent/offload.py`) and the context displays all read. `src/makker/display.py`: display detection and Xvfb
  management for headless plotting.
- `src/makker/agent/builder.py`: deepagents wiring (composite backend,
  HarnessProfile registration, `build_agent` entry point). Custom tools sit
  alongside (`tools.py`, `plot_julia.py`, `memory.py`, `approval.py`,
  `turns.py`, and `added_dirs.py`, which records `/add-dir` folders);
  `tool_labels.py` holds the one friendly name per tool shared by the TUI,
  approval prompt, and transcript, and what a run of calls did ("Read 4
  files, ran Julia"; the web UI keeps a copy in `webapp/src/steps.ts`). The Julia-side plot capture lives in the
  `julia_runtime/Makker` package. The full system prompt is assembled in
  `prompts.py` (each rule stated once).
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
  `plot_julia`).
- `src/makker/eval/skill_tests.py`: a skill's own tests, the Agent Skills
  files in its `evals/` folder (`eval_queries.json`, `evals.json`), as Inspect
  tasks, and runs with a skill and without (`makker skills test`,
  `makker eval --skill/--without-skill/--compare-skill`).
- `src/makker/simulators/`: the simulator registry, env bootstrap +
  launch-time preparation (`env_setup.prepare_workspace_env`), shared skills,
  and one folder per simulator (see below).
- `src/makker/julia/`: the `JuliaSession` Protocol (`session.py`), the
  Julia toolchain checks (`requirements.py`), and `run.py`, through which every
  one-shot `julia` runs (version probe, `Pkg` steps, image build).
- `src/makker/juliakernel/`: the backend, a self-contained, supervised
  runtime for a persistent code session (`kernel.py`, with a stdlib-only server
  per language: `server.jl` and `server.py`, same frames) with live output and
  SIGINT interrupt. Splittable into a standalone package.
- `src/makker/python/`: the Python REPL beside the Julia one: the project's
  `.makker/python-env` (`env.py`) and the session on it (`session.py`).
- `src/makker/jobs/`: work that outlives one tool call. `runner.py` (stdlib
  only) supervises one command in a process of its own and records how it
  ended under `.makker/jobs/<n>/`; `manager.py` starts, queues by cores, waits
  and stops, and turns a long REPL call into a job. The tools are in
  `agent/job_tools.py`, the overview in `makker jobs`. Behind `MAKKER_JOBS`.
- `src/makker/plugins/`: the `Plugin` class (`base.py`), one layer of a
  session: tools, skills, subagents, prompt text, and for a simulator its Julia
  packages and folder. Plugins as folders (`folder.py`): another agent's
  plugin as it is (the Agent Plugins standard's `plugin.json` and `mcp.json`,
  or Claude Code's layout), with a `plugin.toml` for what Makker adds; what
  each needs, its skills and its MCP servers. `bundled/` holds the ones Makker ships (OPM
  Flow); `examples/plugins/` two to copy (PyBaMM, a Python library; JUDI, a
  Julia package beside the project's simulator). The project's list is the
  `plugins` key of the workspace config (`makker plugins`).
- `src/makker/trace/`: SQLite event log and `TraceRecorder` middleware.
- `src/makker/transcript/`: renderers that consume a trace
  (HTML transcript, markdown transcript, investigation report).
- `src/makker/approval_preview.py`: the approval card body every surface
  renders for a pending tool call.
- `src/makker/session_host.py`: the one session bootstrap and turn-policy
  loop behind every front end.
- `src/makker/interfaces/`: `cli`, the Textual `tui`, and the `server`
  (FastAPI REST + per-session WebSocket). In `server/`, `app.py` has
  `create_app`, which composes the routers, the access guards (`access.py`) and
  the UI mount; `routes/` holds the REST routers by group (sessions, models,
  update, artifacts, skills, mcp); `stream.py` is the per-session turn WebSocket; `live.py`
  the live-plot proxy and popout routes; `replay.py` reads a recorded session
  back for the browser; `deps.py` holds the shared state routes read from
  `app.state`, and `urls.py` the base-path URL helpers. The browser UI is a
  React + TypeScript app in `server/webapp/` (see its README), built into
  `server/web_dist/` (committed and shipped, so an install needs no Node).
  `server/updates.py`
  runs an update started from the browser: `uv tool upgrade`, the env step of
  `makker upgrade`, then a restart of the server into the new version.
- `src/makker/interfaces/mcp/`: `makker mcp serve`, the session's tools for another
  agent over MCP. `server.py` is the protocol side; `runtime.py` the session,
  and the calls that outlast a client's time limit; `pages.py` the port behind
  the live-figure links; `specs.py` the tool list. A client gives a server
  seconds to answer, so the server starts without LangChain (`__main__.py`
  dispatches `mcp serve` before the CLI's commands load) and loads only the tools,
  not the agent stack, to list them.
- `tests/`: end-to-end, chat, CLI, and tool coverage. `tests/integration/`
  needs Julia; `tests/live/` needs an LLM provider key.

## Per-simulator layout

Each simulator lives under `src/makker/simulators/<name>/` and owns
exactly three things:

- `adapter.py`: constructs the `Plugin`. Set
  `module_dir = Path(__file__).resolve().parent` so the base class can
  derive `julia_env_template_path` and `skills_dir`.
- `julia_env/`: `Project.toml` declaring the deps the agent can `using`, plus a
  per-simulator `Makker<Sim>/` warm package (a local `[sources]` path dep whose
  `@recompile_invalidations` + `@compile_workload` bakes that simulator's
  GLMakie-aware solve/plot into the precompile cache, so the first solve is fast).
  The shared, sim-agnostic `Makker` package (figure capture, ensemble helpers,
  generic-Makie warm-up) has a single source in `src/makker/julia_runtime/` and
  is copied into the env at bootstrap (also a relative `[sources]` dep). The
  `Manifest.toml` is generated on instantiate (gitignored). The whole `julia_env/`
  folder is copied into a workspace on bootstrap, so the relative `[sources]` paths
  keep resolving. The warm package is an optimisation: when it cannot be
  precompiled the env records it (`.makker-warm-failed`) and sessions load
  without it (`simulators/warmup.py`, `WarmPackage`).
- `skills/<skill-name>/SKILL.md`: markdown skills surfaced via the
  deep-agents skill system.

Add a simulator by creating that folder and one entry in
`simulators/registry.py`. Custom subagent factories, when they land, go on
the adapter's `subagents` tuple.

## deepagents / langgraph private-surface contacts

We pin deepagents (see `[tool.uv] exclude-newer` in `pyproject.toml`) and
touch a few non-public surfaces. `tests/test_deepagents_canaries.py` asserts
each one still exists, so a bump fails at test time rather than degrading
silently at runtime. The contacts:

- `agent/tools.py`: reads `langgraph.pregel._tools._tool_call_writer`
  (ContextVar) to stream live Julia output as tool-output deltas.
  Import-guarded: if it moves, streaming silently disables.
- `agent/turns.py` + `makker/lab/fakes.py`: consume the v3
  `astream_events` typed projections (`run.messages` / `run.tool_calls` /
  `run.interrupts` / `run.output`), and most turn tests run on the fakes. A
  canary drives one tool call through the real graph and through the fakes
  and requires both to yield the shape `turns.py` reads. The tool-call
  projection hands over a result's text without its status, so `turns.py`
  reads whether a call failed from the trace (a test drives failing calls
  through the real graph); it announces a call (`composing`) from the first
  tool-call chunk that carries its id and name, and skips that if the chunk
  shape moves.
- `agent/summarization.py`: manual `/compact` composes the summarization
  middleware's private engine methods. Guarded by a `hasattr` sweep that
  degrades to a clear "unavailable" message.
- `agent/openrouter.py`: overrides `ChatOpenRouter._create_message_dicts` to
  serialize canonical tool images until upstream supports them, and to send
  a streamed reasoning detail's `format` once instead of concatenated. Tests exercise
  the real SDK with mocked HTTP for ordinary and streaming requests.
- `agent/ollama.py`: numbers Ollama's streamed tool calls, which arrive whole
  and without an index, so langchain-core's stream bridge
  (`language_models/_compat_bridge.py`) keeps parallel calls apart instead of
  joining them into one unparseable call. A canary in
  `tests/test_ollama_tool_calls.py` fails once the bridge does this itself.
- `agent/stream_usage.py`: replaces the same bridge's `_accumulate_usage`,
  which keeps the last chunk's usage details instead of adding them up. Gemini
  reports usage on several chunks, so its cache reads and thinking tokens were
  recorded as 0. A canary in `tests/test_stream_usage.py` fails once the bridge
  adds them up itself.
- `agent/backend.py`: subclasses `CompositeBackend` (overriding `glob` for
  Windows drive patterns) and `LocalShellBackend` (overriding `write`/`edit`/
  `delete` to refuse depot writes, and the private `_execute` to refuse shell
  `julia`, reading `cwd` to resolve relative paths). The guard is on `_execute`,
  not `execute`, because upstream only kills a cancelled command when `execute`
  is not overridden; a canary checks both. A subclass breaks loudly if a base
  method's signature moves, but a narrowed override degrades quietly, which is
  why `_execute` forwards `**kwargs`. After the real-paths refactor nothing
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
  `modify_request` on a copy of the state. It also quiets the stock loader's
  logger. `agent/skills.py` mirrors deepagents' `SKILL.md` parse rules.
  `tests/test_skills.py` checks both against the real middleware.
- `tests/test_builder.py`: imports
  `deepagents.profiles.harness.harness_profiles._harness_profile_for_model`
  to assert our profile resolves for built model instances. It also pins the
  exact tool set the framework installs, since a bump can add or drop one.

## MCP client beta-surface contacts

`langchain.mcp` is in beta and FastMCP's client moves fast.
`agent/mcp_tools.py` builds each tool with `langchain.mcp.as_langchain_tool`,
reads a failed call's text from `_MCPToolExecutionError.tool_content`, hands it
a client wrapper whose `call_tool` adds FastMCP's per-call `progress_handler`,
and signs in through FastMCP's `OAuth`, its `TokenStorageAdapter` and
`key_value`'s `FileTreeStore`. A session's `OAuth` overrides `async_auth_flow`
(cut short at the first refusal, before the SDK's discovery and client
registration), `_initialize` (the authorization server's metadata, the SDK's
`OAuthContext.oauth_metadata`, which `makker mcp login` stores beside the
tokens) and `redirect_handler`. FastMCP's import gives its logger a terminal
handler, which `mcp_tools` removes, with the SDK's `mcp.client.auth`. The MCP
client turns every HTTP error but 404 into one generic error, so a 401 is noted
by the request's own `httpx2.Auth` (`_NoteRefusal`). `test_beta_surfaces_we_rely_on`
in `tests/test_mcp_servers.py` checks each one.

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
