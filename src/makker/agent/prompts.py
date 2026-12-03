"""Build the per-session system prompt.

Everything Makker adds to the model's system prompt is assembled here,
deterministically from the ``Plugin`` and the session's display
capability; Deep Agents appends its built-in BASE prompt after it. Each
behavioral rule is stated exactly once; the per-provider ``HarnessProfile``
registered in ``agent.builder`` carries no prompt text, only the
general-purpose-subagent disable.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from makker.plugins.base import Plugin


def assemble_session_prompt(
    adapter: Plugin | None,
    *,
    open_windows: bool = True,
    resumed: bool = False,
    workspace: Path | None = None,
    primary_source: str | Path | None = None,
    surface: str = "tui",
    extra_fragments: Sequence[str] = (),
    python: bool = False,
) -> str:
    """The session's system prompt. ``adapter`` is the simulator that leads it;
    without one the session has no Julia, and ``python`` says whether it has a
    Python REPL. With a simulator the Python REPL is an extra fragment
    (``python_note``)."""
    if adapter is None:
        return _prompt_without_simulator(
            python=python,
            resumed=resumed,
            workspace=workspace,
            surface=surface,
            extra_fragments=extra_fragments,
        )
    sections = [
        f"Active simulator: {adapter.display_name} ({adapter.name}).",
        "Primary Julia packages: " + ", ".join(adapter.package_imports) + ".",
    ]
    if workspace is not None:
        # The agent's real working directory. Stated up front so the file tools
        # (whose descriptions demand absolute paths), `execute`, and the REPL all
        # build correct paths without a pwd/ls round-trip to discover it. Omitted
        # when assembling the prompt for the RunConfig hash (workspace=None) so a
        # per-session path does not destabilize the attribution hash.
        sections.append(
            f"Working directory: {workspace}\nThis is the user's workspace and the "
            "working directory for the file tools, `execute`, and the Julia REPL."
        )
    if primary_source is not None:
        # The simulator package's source path, already resolved at session start.
        # Stated so the agent reads it straight away instead of running
        # `using <Sim>; pkgdir(<Sim>)`, which loads the package (seconds, the first
        # time) only to discover a path we already have. Omitted for the attribution
        # hash (a per-install path would destabilize it).
        sections.append(_source_note(adapter, primary_source))
    sections += [_tool_guide(adapter), _ground_rules()]
    # The web surface renders plots/reports in the app, so its surface note is the
    # complete display guidance; the terminal display note would contradict it
    # (it forbids claiming interactivity, which the browser does provide).
    if surface == "web":
        sections.append(_surface_note(surface))
    else:
        sections.append(_display_note(open_windows))
    if resumed:
        sections.append(_resume_note("Julia"))
    hints = adapter.domain_hints.strip()
    if hints:
        sections.append("Simulator hints:\n" + hints)
    sections += [fragment.strip() for fragment in extra_fragments if fragment.strip()]
    return "\n\n".join(sections) + "\n"


def _prompt_without_simulator(
    *,
    python: bool,
    resumed: bool,
    workspace: Path | None,
    surface: str,
    extra_fragments: Sequence[str],
) -> str:
    """The prompt of a project with no simulator: the Python REPL when there is
    one, the file and shell tools, and what its plugins add."""
    sections = []
    if workspace is not None:
        tools = (
            "the file tools, `execute`, and the Python REPL"
            if python
            else "the file tools and `execute`"
        )
        sections.append(
            f"Working directory: {workspace}\nThis is the user's workspace and the "
            f"working directory for {tools}."
        )
    sections.append(_general_tool_guide(python))
    sections.append(_general_ground_rules(python))
    sections.append(_figures_note(surface))
    if resumed and python:
        sections.append(_resume_note("Python"))
    sections += [fragment.strip() for fragment in extra_fragments if fragment.strip()]
    return "\n\n".join(sections) + "\n"


def _general_tool_guide(python: bool) -> str:
    files = (
        "The stock file/shell tools (`read_file`, `write_file`, `edit_file`, `glob`, "
        "`grep`, `execute`) work on the real filesystem from the workspace. Use them "
        "to create real files the user can inspect and edit, to read the "
        "documentation and source of what is installed, and to run programs."
    )
    if not python:
        return "You operate in the user's *workspace* (their current working directory). " + files
    return (
        "You operate in the user's *workspace* (their current working "
        "directory). Two tool families:\n"
        "  - `run_python` runs code in a persistent Python REPL with an environment "
        "of its own for this project. State persists across calls. Use it to "
        "compute, to read and analyse results, and to try an API before relying on "
        "it (`help`, `dir`, `inspect.signature`). Add a package with a "
        "`%pip install <name>` line.\n"
        f"  - {files}\n"
        "Two ways to run Python, one shared REPL:\n"
        '    1. Direct: `run_python("<code>")` for probes and quick computations.\n'
        "    2. From a file: for a real implementation the user can keep, "
        "`write_file` a `.py` file in the workspace, then run it in the same REPL "
        "with a `%run candidate.py` line. Edit the file with `edit_file` and "
        "`%run` it again. The REPL keeps state, so imports and earlier results "
        "survive across calls.\n"
        "Decision rule: real implementations → write a `.py` file and `%run` it; "
        "quick probes → `run_python` directly."
    )


def _general_ground_rules(python: bool) -> str:
    """The house rules of ``_ground_rules``, for a session without Julia."""
    tools = (
        "the file tools, `execute`, and `run_python`" if python else "the file tools and `execute`"
    )
    return (
        "Ground rules:\n"
        f"  - Paths are real and shared: {tools} all use the working directory above. "
        "Name a workspace file by a relative path (`model.py`, "
        "`experiments/foo.csv`) or its absolute path under the working directory; "
        "both mean the same file in every tool. A bare leading slash is the machine "
        "root, not the workspace: `/model.py` and `/workspace/...` do not exist, so "
        "don't invent them. Everything you touch (your files, installed package "
        "source, memory, added folders) is a real path that opens the same in every "
        "tool.\n"
        "  - When a tool call fails, read the full error output, diagnose the root "
        "cause (wrong path, missing package or program, API mismatch, stale REPL "
        "state), and retry with a concrete fix rather than repeating the same "
        "failing call.\n"
        "  - Prefer evidence over memory: read the documentation or installed source "
        "of what you use, try it out, or consult the skills before guessing an API "
        "or a file format, and take every value you report or save from tool "
        "output, re-running or re-reading what is no longer in view rather than "
        "recalling it.\n"
        "  - Folders the user adds to the session are available at their real "
        f"absolute path in every tool: {tools}."
    )


def _figures_note(surface: str) -> str:
    """How a figure reaches the user in a session with no plot tool."""
    if surface == "web":
        return (
            "Interface: you are driving a web application, not a terminal. Your "
            "replies and reports appear in that app, and the user reads them there; "
            "there is no desktop window.\n"
            "Figures: save a figure as an image file in the workspace. "
            "`write_report` opens a written report with its figures in a side "
            "panel; use it when the user wants to see figures or a written summary.\n"
            "Some tools may update the application's interface directly; use them "
            "when the task calls for it."
        )
    return (
        "Figures: save a figure as an image file in the workspace and say where it "
        "is. `write_report` puts text and figures in a report the user can open."
    )


def python_note() -> str:
    """What a session with a Python REPL beside the Julia one is told about it."""
    return (
        "Python: this session also has a persistent Python REPL, `run_python`, with "
        "an environment of its own for this project. It shares the working "
        "directory with the other tools but not their state: data passes between "
        "the Julia REPL and the Python REPL through files. Add a package with a "
        "`%pip install <name>` line in `run_python`."
    )


def assemble_mcp_instructions(adapter: Plugin | None, *, workspace: Path) -> str:
    """What another agent's model is told about Makker's MCP server.

    That agent has its own system prompt and its own file and shell tools, so this
    covers only what it cannot know: that one Julia session is shared and
    persistent, how long calls and figures are handled, the simulator's own hints
    (as Makker's agent gets them), and the guides.
    """
    from makker.agent.skills import skill_index
    from makker.simulators import registry
    from makker.workspace import load_workspace_config

    if adapter is None and load_workspace_config(workspace).works_without_simulator:
        return (
            f"The Makker project in {workspace} has no simulator, and this server serves "
            "a simulator's Julia session, so its tools cannot start a session there. "
            "Run `makker` in that folder to work with the project in Makker itself, or "
            "add a simulator with `makker init --sim <name>` (known: "
            f"{', '.join(registry.names())})."
        )
    if adapter is None:
        return (
            f"Makker has no simulator set for {workspace}, so its tools cannot start a "
            f"session yet. Ask the user which simulator to use (known: "
            f"{', '.join(registry.names())}), then run `makker init --sim <name>` in that "
            "folder. The tools work from the next call."
        )
    imports = ", ".join(adapter.package_imports)
    lines = [
        f"Makker runs one persistent Julia session for {adapter.display_name} ({imports}) "
        f"in {workspace}, and records what is run there.",
        "",
        "- Run Julia only through `run_julia`, never as a separate `julia` process, which "
        "shares no state and pays the full compile time again. State persists between "
        "calls.",
        "- Do not write a simulator API from memory. Read the matching guide with "
        "`read_guide` first, and check details in the session (`@doc`, `methods`) or in "
        f"the installed source under `pkgdir({adapter.primary_package})`.",
        "- A call that runs long answers 'still running'. `julia_wait` returns its result "
        "and `julia_interrupt` stops it. Long simulations are normal: wait for them, do "
        "not start them again.",
        "- Print summaries rather than whole arrays or logs. Long output reaches you as "
        "its start and end, and the result names a file holding all of it.",
        "- Build figures only with `plot_julia`. Its result names the saved PNG and a "
        "link to the live, interactive figure: give the user that link, or open it in "
        "your own browser pane if you have one. Drawing again with the same `slot` "
        "updates an open page.",
        "- The first call can take a while: Julia loads the simulator once per session, "
        "and a folder used for the first time has its Julia environment installed "
        "first, which takes several minutes.",
    ]
    if hints := adapter.domain_hints.strip():
        lines += ["", "Simulator hints:", hints]
    lines += ["", "Guides (`read_guide` with the name):"]
    guides = [s for s in skill_index(adapter, workspace=workspace) if s.model_invocable]
    lines += [f"- {skill.name}: {skill.description}" for skill in guides]
    return "\n".join(lines)


def _surface_note(surface: str) -> str | None:
    """Tell the agent which front end it is driving, when that changes behaviour.

    The terminal is the default and needs no note. On the web the agent talks to
    an application that can show richer output and expose interface controls, so
    say so; the specific controls arrive as plugin tools.
    """

    if surface == "web":
        return (
            "Interface: you are driving a web application, not a terminal. Your "
            "replies, plots, and reports appear in that app, and the user reads them "
            "there; there is no desktop window.\n"
            "Plots: make every figure with `plot_julia`, preferring the simulator's "
            "native interactive plotters for standard views. The figure appears in a side panel "
            "the user can rotate, zoom, and pan, and it stays pinned there so you can "
            "refer back to it. The tool handles backend selection and display capture; "
            "call the native plotter normally, keeping its GUI controls. "
            "A figure built in `run_julia` is "
            "shown to no one — always go through `plot_julia`.\n"
            "Reports: `write_report` opens a written report in that same side panel "
            "(not a desktop window); use it when the user wants a written summary.\n"
            "Some tools may update the application's interface directly; use them when "
            "the task calls for it."
        )
    return None


def _resume_note(repl: str) -> str:
    """Tell the agent the conversation outlived the REPL's process.

    Without it the agent assumes variables and loaded packages from earlier
    turns still exist and walks into UndefVarErrors instead of re-running
    its setup.
    """

    return (
        "Session continuity: this conversation was resumed from an earlier "
        f"session. The chat history is restored, but the {repl} REPL restarted "
        "with the process: no variables, loaded packages, or in-memory results "
        "from earlier turns exist now. Re-run the necessary setup before "
        "building on earlier results. Files written to the workspace and "
        "earlier artifacts are still on disk."
    )


def _display_note(open_windows: bool) -> str:
    """Tell the agent, for *this* session, whether a live plot window can appear.

    Without it the agent can't know it's headless and will wrongly tell the user a
    window opened (e.g. after a native ``plot_well_results`` call). When no window
    can show, steer it to ``plot_julia`` (which still renders a PNG) and away from
    claiming interactivity the user can't see.
    """

    if open_windows:
        return (
            "Display: live plot windows are available this session. `plot_julia` "
            "opens an interactive Makie window the user can rotate/zoom/step, and "
            "also saves a PNG."
        )
    return (
        "Display: this session is HEADLESS, so no on-screen window can appear. "
        "`plot_julia` still renders and saves a PNG (the user sees it in the "
        "transcript/report), so use it for every figure. Native interactive viewers "
        "(`plot_well_results`, `plot_reservoir`, `plot_cell_data`, …) called in "
        "`run_julia` draw to an offscreen virtual display the user cannot see, so "
        "wrap such results in `plot_julia` instead. Never tell the user a window "
        "opened or that they can rotate/zoom/interact with a plot; they can't."
    )


def _source_note(adapter: Plugin, primary_source: str | Path) -> str:
    """State the simulator package's already-resolved source path.

    So the agent greps/reads it directly instead of paying ``using <Sim>`` just to
    call ``pkgdir`` for a path we already know; ``pkgdir`` stays the way to locate
    *other* packages' source.
    """
    primary = adapter.primary_package
    return (
        f"{adapter.display_name}'s package source is already on disk at:\n"
        f"  {primary_source}\n"
        f"Read it directly with `read_file`, `glob`, and `grep` (its `src/`, "
        f"`examples/`, `docs/`). Do not run `using {primary}` or `pkgdir({primary})` "
        f"just to find it — that loads the package (slow the first time) for a path "
        f"you already have. Use `pkgdir(<Package>)` in `run_julia` only to locate a "
        f"different package's source."
    )


def _tool_guide(adapter: Plugin) -> str:
    return (
        "You operate in the user's *workspace* (their current working "
        "directory). Two tool families:\n"
        "  - `run_julia` and `plot_julia` run code in a persistent Julia "
        "REPL. State persists across calls. Use the REPL for probing APIs "
        "(`@doc`, `methods`, `names`, `fieldnames`, `pkgdir`), running "
        "simulations, and including workspace scripts.\n"
        "  - The stock file/shell tools (`read_file`, `write_file`, "
        "`edit_file`, `glob`, `grep`, `execute`) work on the real filesystem "
        "from the workspace. Use them to create real implementation files the "
        "user can inspect and edit, and to read installed package source: every "
        "package the environment resolves has its source on disk at the path "
        "`pkgdir(<Package>)` returns (via `run_julia`); "
        "`read_file`, `glob`, and `grep` that path to study its "
        "`examples/`, `docs/`, and `src/`. Installed source is read-only (the "
        "shared depot); `Pkg.develop` a package to edit it. See the "
        "`workspace-and-source` skill.\n"
        "Two ways to run Julia, one shared REPL:\n"
        '    1. Direct: `run_julia("<code>")` for probes, quick computations, '
        "and building/solving inline.\n"
        "    2. From a file: for a real implementation the user can keep, "
        "`write_file` a `.jl` file in the workspace, then run it in the same REPL "
        "with `run_julia('include(\"candidate.jl\")')`. Edit the file with "
        "`edit_file` and re-`include` to re-run. The REPL keeps state, so loaded "
        "packages and earlier results survive across calls.\n"
        "Decision rule: real implementations → write a `.jl` file and `include` it; "
        "quick probes → `run_julia` directly.\n"
        "Plots: build figures only with `plot_julia`, never `run_julia`, which "
        "draws a figure nobody can see. See the `plotting-basics` skill. Prefer "
        "the simulator's documented native plotters (the per-simulator skill names "
        "them); you may also build a `Figure` inline, and you don't need to return "
        "it or avoid `display`. The tool selects WGLMakie for web plots and GLMakie "
        "for native plots; whether "
        "the user sees a live window, an in-app panel, or just the saved PNG depends "
        "on this session and is described below. "
        "Give related plots a stable `slot`: the same slot refreshes one plot "
        "in place, distinct slots are distinct plots, and "
        "`recapture_plot(slot=...)` / `close_plots(slot=...)` address that plot. "
        "Each plot's image comes back to you: check that it shows what you meant "
        "before you describe it or call it done. Don't repeat artifact paths in "
        "prose."
    )


def _ground_rules() -> str:
    """House rules that hold for every simulator and every provider.

    Each rule is stated here and nowhere else; the tool guide above only
    orients (what exists and where it is).
    """

    return (
        "Ground rules:\n"
        "  - Paths are real and shared: the file tools, `execute`, and `run_julia` "
        "all use the working directory above. Name a workspace file by a relative "
        "path (`model.jl`, `experiments/foo.csv`) or its absolute path under the "
        "working directory; both mean the same file in all three, so the file you "
        '`write_file` is the file you `include("model.jl")`. A bare leading slash is '
        "the machine root, not the workspace: `/model.jl` and `/workspace/...` do not "
        "exist, so don't invent them. Everything you touch (your files, installed "
        "package source, memory, added folders) is a real path that opens the same "
        "in every tool.\n"
        "  - Julia runs only in the shared REPL: `run_julia`, or `plot_julia` for "
        "figures. Never spawn `julia` (or `julia --project`, `julia -e`) through "
        "`execute`, since a fresh process shares no state, pays a full precompile, "
        "and needs approval. Results that feed the task's conclusions "
        "(simulation outputs, quantities the user asked for) come from the "
        "session REPL, not recomputed elsewhere; `execute` covers ordinary "
        "shell work.\n"
        "  - When a tool or Julia call fails, read the full error output, diagnose "
        "the root cause (wrong path, missing package, API mismatch, stale REPL "
        "state), and retry with a concrete fix rather than repeating the same "
        "failing call.\n"
        "  - Prefer evidence over memory: read installed package source (its path "
        "is `pkgdir(<Package>)`), probe the REPL (`@doc`, `methods`, `names`), or "
        "consult the skills before guessing an API, and take every value you report "
        "or save from tool output, re-running or re-reading what is no longer in "
        "view rather than recalling it. If a package is missing, check "
        "what the workspace env already provides, use a stdlib alternative, or "
        "`Pkg.add` it when the task needs it.\n"
        "  - Folders the user adds to the session are available at their real "
        "absolute path in every tool: the file tools, `execute`, and `run_julia`."
    )
