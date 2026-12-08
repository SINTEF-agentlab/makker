"""Build the per-session system prompt.

Everything Makker adds to the model's system prompt is assembled here,
deterministically from the session's plugins, the REPLs it has and its display
capability; Deep Agents appends its built-in BASE prompt after it. The text is
put together from sections, each there when what it speaks of is there, and
none of them asks which plugin is special. Each behavioral rule is stated
exactly once; the per-provider ``HarnessProfile`` registered in
``agent.builder`` carries no prompt text, only the general-purpose-subagent
disable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from makker.plugins.base import Plugin, collect_skill_dirs


def assemble_session_prompt(
    plugins: Sequence[Plugin] = (),
    *,
    python: bool = False,
    julia: bool = False,
    open_windows: bool = True,
    resumed: bool = False,
    workspace: Path | None = None,
    package_sources: Mapping[str, str | Path] | None = None,
    apart: Mapping[str, Path] | None = None,
    surface: str = "tui",
    jobs: bool = True,
) -> str:
    """The session's system prompt.

    ``python`` and ``julia`` say which REPLs the session has, ``jobs`` whether
    it keeps jobs (``start_job``). ``package_sources`` is where each Julia
    package's source is, by package name, once Julia has said; ``apart`` the
    environment of each plugin that has one of its own, by plugin name.
    ``workspace`` is left out for the attribution hash, as are the paths, so
    that a per-session path does not move it.
    """
    repls = _repls(plugins, python=python, julia=julia)
    sections = []
    if workspace is not None:
        # The agent's real working directory. Stated up front so the file tools
        # (whose descriptions demand absolute paths), `execute`, and the REPLs all
        # build correct paths without a pwd/ls round-trip to discover it.
        places = _and(["the file tools", "`execute`", *(f"the {name} REPL" for name in repls)])
        sections.append(
            f"Working directory: {workspace}\nThis is the user's workspace and the "
            f"working directory for {places}."
        )
    sections += [
        _tool_guide(repls, plugins),
        _ground_rules(repls, jobs),
        _surface_note(surface, repls) if surface == "web" else _terminal_note(repls, open_windows),
    ]
    if not julia:
        sections.append(NO_JULIA)
    if resumed and repls:
        sections.append(_resume_note(_and(repls)))
    sections += plugin_sections(
        plugins, julia=julia, package_sources=package_sources or {}, apart=apart or {}
    )
    return "\n\n".join(section.strip("\n") for section in sections) + "\n"


def _repls(plugins: Sequence[Plugin], *, python: bool, julia: bool) -> list[str]:
    """The session's REPLs, the one its plugins bring packages for first."""
    order = ("Julia", "Python") if julia and _brings_julia(plugins) else ("Python", "Julia")
    there = {"Julia": julia, "Python": python}
    return [name for name in order if there[name]]


def _brings_julia(plugins: Sequence[Plugin]) -> bool:
    """Whether a plugin brings Julia packages for the session to load."""
    return any(p.julia is not None and p.julia.imports for p in plugins)


def plugin_section(
    plugin: Plugin,
    *,
    julia: bool = True,
    package_sources: Mapping[str, str | Path] | None = None,
    apart: Mapping[str, Path] | None = None,
) -> str:
    """A plugin's section of the prompt: what it is, where its Julia packages
    are, its hints and what it needs. Its title is the heading; ``""`` for a
    plugin with nothing to say."""
    parts = []
    if plugin.description:
        parts.append(plugin.description)
    from makker.plugins.folder import OWN_ENVIRONMENT

    packages = plugin.julia.imports if plugin.julia is not None else ()
    # Said among what it needs where they are missing.
    missing = any(need.startswith(f"{OWN_ENVIRONMENT}:") for need in plugin.needs)
    if julia and packages and not missing:
        named = f"Its Julia packages ({', '.join(packages)})"
        own = (apart or {}).get(plugin.name)
        if own is None:
            parts.append(f"{named} are in this session's Julia environment.")
        else:
            parts.append(
                f"{named} do not fit in the project's Julia environment, so they are in "
                f'one of their own at {own}: `reset_julia(environment="{plugin.name}")` '
                f"starts Julia on it, and `julia --project={own}` in a job runs a "
                "script there."
            )
        main = plugin.julia.package
        source = (package_sources or {}).get(main) if main else None
        if source is not None:
            # Stated so the agent reads it straight away instead of running
            # `using <Pkg>; pkgdir(<Pkg>)`, which loads the package (seconds, the
            # first time) only to find a path we already have.
            parts.append(
                f"{main}'s source is already on disk at:\n  {source}\n"
                "Read it directly with `read_file`, `glob`, and `grep` (its `src/`, "
                f"`examples/`, `docs/`). Do not run `using {main}` or `pkgdir({main})` "
                "just to find it — that loads the package (slow the first time) for a "
                "path you already have."
            )
    if plugin.hints.strip():
        parts.append(plugin.hints)
    if plugin.needs:
        lines = "\n".join(f"- {need}" for need in plugin.needs)
        head = "What it needs on this machine"
        # A program is named in backticks; one not found may be elsewhere here.
        if any(need.startswith("`") and ": missing" in need for need in plugin.needs):
            head += " (the user may have a missing program elsewhere: ask before installing one)"
        parts.append(f"{head}:\n{lines}")
    if not parts:
        return ""
    return "\n\n".join([f"## {plugin.title}", *parts] if plugin.title else parts)


def plugin_sections(
    plugins: Sequence[Plugin],
    *,
    julia: bool = True,
    package_sources: Mapping[str, str | Path] | None = None,
    apart: Mapping[str, Path] | None = None,
) -> list[str]:
    """The sections of the plugins that have something to say."""
    return [
        section
        for plugin in plugins
        if (
            section := plugin_section(
                plugin, julia=julia, package_sources=package_sources, apart=apart
            )
        )
    ]


def _and(names: Sequence[str]) -> str:
    """``a``, ``a and b``, ``a, b, and c``."""
    if len(names) < 3:
        return " and ".join(names)
    return ", ".join(names[:-1]) + f", and {names[-1]}"


NO_JULIA = (
    "Julia: this machine has none, so this session has no Julia REPL. `makker setup`, "
    "which the user runs in a terminal, fetches Julia for Makker's own use and changes "
    "nothing else on the machine; a session started after it has a Julia REPL."
)

# Working a plot the user sees without their hand on it
# (``julia_runtime/Makker/src/controls.jl``).
_PLOT_CONTROLS = (
    "A shown plot's sliders, menus, buttons and 3D camera can be set from `run_julia`: "
    '`figure_controls("<slot>")` lists them, `set_figure_control!` and '
    "`set_figure_view!` set them, and the user's view follows."
)


def _julia_base() -> str:
    """The packages every project's Julia environment has, as a phrase."""
    from makker.julia.prepared import base_packages

    return _and(base_packages())


def _python_base() -> str:
    """The packages a new Python environment starts with, as a phrase."""
    from makker.python.env import BASE_PACKAGES

    return ", ".join(BASE_PACKAGES[:-1]) + f" and {BASE_PACKAGES[-1]}"


def _tool_guide(repls: Sequence[str], plugins: Sequence[Plugin]) -> str:
    """What the session has to work with, and the ways to run code."""
    julia, python = "Julia" in repls, "Python" in repls
    files = (
        "The stock file/shell tools (`read_file`, `write_file`, `edit_file`, `glob`, "
        "`grep`, `execute`) work on the real filesystem from the workspace. Use them "
        "to create real files the user can inspect and edit, to read the "
        "documentation and source of what is installed, and to run programs."
    )
    if julia:
        files += (
            " Every Julia package the environment resolves has its source on disk at "
            "the path `pkgdir(<Package>)` returns (via `run_julia`); `read_file`, "
            "`glob`, and `grep` that path to study its `examples/`, `docs/`, and "
            "`src/`. Installed source is read-only (the shared depot); `Pkg.develop` a "
            "package to edit it. See the `workspace-and-source` skill."
        )
    opening = "You operate in the user's *workspace* (their current working directory)."
    if not repls:
        return (
            f"{opening} {files}\n"
            "Figures: save a figure as an image file in the workspace and `show` it: "
            "you get it back to check."
        )
    brought = _brings_julia(plugins)
    items = {
        "Julia": (
            "`run_julia` and `plot_julia` run code in a persistent Julia REPL. State "
            "persists across calls. Use the REPL for probing APIs (`@doc`, `methods`, "
            "`names`, `fieldnames`, `pkgdir`), running simulations, and including "
            "workspace scripts. Its environment is this project's own"
            + (
                f": the Julia packages of the plugins below, and {_julia_base()}"
                if brought
                else f", made at the first call, which starts with {_julia_base()}"
            )
            + "; add a package with `Pkg.add`."
        ),
        "Python": (
            "`run_python` runs code in a persistent Python REPL with an environment of "
            f"its own for this project, which starts with {_python_base()}. State "
            "persists across calls. Use it to compute, to read and analyse results, and "
            "to try an API before relying on it (`help`, `dir`, `inspect.signature`). "
            "Add a package with a `%pip install <name>` line."
        ),
    }
    families = ("Two", "Three")[len(repls) - 1]
    lines = [f"{opening} {families} tool families:"]
    lines += [f"  - {items[name]}" for name in repls]
    lines.append(f"  - {files}")
    if len(repls) > 1:
        lines.append(
            "The REPLs share the working directory but not their state: data passes "
            "between them through files."
        )
    lines += _two_ways(repls)
    figures = []
    if julia:
        figures.append(
            "Plots: build Julia figures with `plot_julia`, not `run_julia`, which keeps "
            "only a still picture of a figure the code displays or ends with. See the "
            "`plotting-basics` skill. Prefer a plugin's documented native plotters (its "
            "guides name them); you may also build a `Figure` inline, and you don't need "
            "to return it or avoid `display`. The tool selects WGLMakie for web plots "
            "and GLMakie for native plots; whether the user sees a live window, an "
            "in-app panel, or just the saved PNG depends on this session and is "
            "described below. Give related plots a stable `slot`: the same slot "
            "refreshes one plot in place, distinct slots are distinct plots, and "
            "`recapture_plot(slot=...)` / `close_plots(slot=...)` address that plot. "
            f"{_PLOT_CONTROLS}"
        )
    if python:
        figures.append(
            "A matplotlib figure that `run_python` shows or leaves open is saved, and "
            "you get it back to check."
        )
    figures.append(
        "Each picture comes back to you: check that it shows what you meant before "
        "you describe it or call it done. Don't repeat artifact paths in prose."
    )
    lines.append("\n".join(figures))
    return "\n".join(lines)


def _two_ways(repls: Sequence[str]) -> list[str]:
    """The two ways to run code: in the REPL directly, or from a file it runs."""
    if repls == ["Julia"]:
        return [
            "Two ways to run Julia, one shared REPL:",
            '    1. Direct: `run_julia("<code>")` for probes, quick computations, and '
            "building/solving inline.",
            "    2. From a file: for a real implementation the user can keep, "
            "`write_file` a `.jl` file in the workspace, then run it in the same REPL "
            "with `run_julia('include(\"candidate.jl\")')`. Edit the file with "
            "`edit_file` and re-`include` to re-run. The REPL keeps state, so loaded "
            "packages and earlier results survive across calls.",
            "Decision rule: real implementations → write a `.jl` file and `include` "
            "it; quick probes → `run_julia` directly.",
        ]
    if repls == ["Python"]:
        return [
            "Two ways to run Python, one shared REPL:",
            '    1. Direct: `run_python("<code>")` for probes and quick computations.',
            "    2. From a file: for a real implementation the user can keep, "
            "`write_file` a `.py` file in the workspace, then run it in the same REPL "
            "with a `%run candidate.py` line. Edit the file with `edit_file` and `%run` "
            "it again. The REPL keeps state, so imports and earlier results survive "
            "across calls.",
            "Decision rule: real implementations → write a `.py` file and `%run` it; "
            "quick probes → `run_python` directly.",
        ]
    direct = " or ".join(f'`run_{name.lower()}("<code>")`' for name in repls)
    run = {
        "Julia": "`run_julia('include(\"candidate.jl\")')`",
        "Python": "a `%run candidate.py` line in `run_python`",
    }
    return [
        "Two ways to run code, one shared REPL per language:",
        f"    1. Direct: {direct} for probes, quick computations, and building/solving inline.",
        "    2. From a file: for a real implementation the user can keep, `write_file` "
        f"a {' or '.join('`.jl`' if n == 'Julia' else '`.py`' for n in repls)} file in "
        f"the workspace, then run it in the same REPL: {', or '.join(run[n] for n in repls)}. "
        "Edit the file with `edit_file` and run it again. The REPL keeps state, so "
        "loaded packages and earlier results survive across calls.",
        "Decision rule: real implementations → write a file and run it from its REPL; "
        "quick probes → the REPL directly.",
    ]


def _ground_rules(repls: Sequence[str], jobs: bool = True) -> str:
    """House rules that hold for every plugin and every provider.

    Each rule is stated here and nowhere else; the tool guide above only
    orients (what exists and where it is).
    """
    julia, python = "Julia" in repls, "Python" in repls
    tools = _and(["the file tools", "`execute`", *(f"`run_{n.lower()}`" for n in repls)])
    example = "model.jl" if repls[:1] == ["Julia"] else "model.py"
    same = ", so the file you `write_file` is the file you " + (
        f'`include("{example}")`' if example.endswith(".jl") else f"`%run {example}`"
    )
    rules = [
        f"Paths are real and shared: {tools} all use the working directory above. "
        f"Name a workspace file by a relative path (`{example}`, `experiments/foo.csv`) "
        "or its absolute path under the working directory; both mean the same file in "
        f"every tool{same if repls else ''}. A bare leading slash is the machine root, "
        f"not the workspace: `/{example}` and `/workspace/...` do not exist, so don't "
        "invent them. Everything you touch (your files, installed package source, "
        "memory, added folders) is a real path that opens the same in every tool."
    ]
    if julia:
        rules.append(
            "Julia runs in the shared REPL: `run_julia`, or `plot_julia` for figures. "
            "Don't start `julia` through `execute`, since a fresh process shares no "
            "state, pays a full precompile, and needs approval; "
            + ("a long run goes to `start_job`, and " if jobs else "")
            + "`reset_julia(environment=...)` starts the REPL on another "
            "environment. Results that feed the task's conclusions (simulation "
            "outputs, quantities the user asked for) come from the session's REPLs"
            + (" and jobs" if jobs else "")
            + ", not recomputed elsewhere; `execute` covers ordinary shell work."
        )
    rules.append(
        "When a tool call fails, read the full error output, diagnose the root cause "
        "(wrong path, missing package or program, API mismatch, stale REPL state), and "
        "retry with a concrete fix rather than repeating the same failing call."
    )
    probes = [
        probe
        for there, probe in ((julia, "`@doc`, `methods`, `names`"), (python, "`help`, `dir`"))
        if there
    ]
    evidence = (
        "Prefer evidence over memory: read the documentation or installed source of what "
        "you use"
        + (" (a Julia package's is at `pkgdir(<Package>)`)" if julia else "")
        + (f", probe the REPL ({'; '.join(probes)})" if probes else ", try it out")
        + ", or consult the skills before guessing an API or a file format, and take "
        "every value you report or save from tool output, re-running or re-reading what "
        "is no longer in view rather than recalling it."
    )
    if repls:
        evidence += (
            " If a package is missing, check what the environment already provides, use "
            "a standard-library alternative, or add it when the task needs it."
        )
    rules.append(evidence)
    rules.append(
        "Folders the user adds to the session are available at their real absolute "
        "path in every tool."
    )
    return "Ground rules:\n" + "\n".join(f"  - {rule}" for rule in rules)


def _surface_note(surface: str, repls: Sequence[str]) -> str:
    """What the agent is told about the web application it drives.

    On the web the agent talks to an application that shows richer output and
    may expose interface controls (those arrive as plugin tools); the terminal
    has its own note (``_terminal_note``).
    """
    lines = [
        "Interface: you are driving a web application, not a terminal. Your replies, "
        "plots, and reports appear in that app, and the user reads them there; there "
        "is no desktop window."
    ]
    julia = "Julia" in repls
    if julia:
        lines.append(
            "Plots: make every Julia figure with `plot_julia`, preferring a plugin's "
            "native interactive plotters for standard views. The figure appears in a "
            "side panel the user can rotate, zoom, and pan, and it stays pinned there "
            "so you can refer back to it. The tool handles backend selection and "
            "display capture; call the native plotter normally, keeping its GUI "
            "controls. A figure that `run_julia` displays or ends with is kept only as "
            "a still picture beside that step — go through `plot_julia`."
        )
    lines += [
        f"{'Any other picture' if julia else 'A picture'} a call makes is small beside "
        "that step for the user, and you choose what they see large: link a picture in "
        "your reply where you discuss it, `![caption](path)`, or `show` a picture, a "
        "film or an HTML page in a file.",
        "Reports: `write_report` opens a written report with its figures in a side "
        "panel (not a desktop window); use it when the user wants a written summary.",
        "Some tools may update the application's interface directly; use them when the "
        "task calls for it.",
    ]
    return "\n".join(lines)


def _terminal_note(repls: Sequence[str], open_windows: bool) -> str:
    """What the agent is told in a terminal: whether a live plot window can
    appear, and how a picture or a report reaches the user.

    Without the first the agent can't know it's headless and will wrongly tell
    the user a window opened (e.g. after a native viewer call). When no window
    can show, steer it to ``plot_julia`` (which still renders a PNG) and away
    from claiming interactivity the user can't see.
    """
    lines = []
    if "Julia" in repls and open_windows:
        lines.append(
            "Display: live plot windows are available this session. `plot_julia` opens "
            "an interactive Makie window the user can rotate/zoom/step, and also saves "
            "a PNG."
        )
    elif "Julia" in repls:
        lines.append(
            "Display: this session is HEADLESS, so no on-screen window can appear. "
            "`plot_julia` still renders and saves a PNG (the user sees it in the "
            "transcript/report), so use it for every figure. A plugin's native "
            "interactive viewers called in `run_julia` draw to an offscreen virtual "
            "display and leave at most a still picture, so wrap such results in "
            "`plot_julia` instead. Never tell the user a window opened or that they "
            "can rotate/zoom/interact with a plot; they can't."
        )
    lines.append(
        "`show` hands the user a picture or a film in a file, and opens an HTML page "
        "beside the conversation. `write_report` puts text and figures in a report the "
        "user can open."
    )
    return "\n".join(lines)


def _resume_note(repl: str) -> str:
    """Tell the agent the conversation outlived the REPL's process.

    Without it the agent assumes variables and loaded packages from earlier
    turns still exist and walks into UndefVarErrors instead of re-running
    its setup.
    """

    return (
        "Session continuity: this conversation was resumed from an earlier "
        f"session. The chat history is restored, but the {repl} "
        f"REPL{'s' if ' and ' in repl else ''} restarted "
        "with the process: no variables, loaded packages, or in-memory results "
        "from earlier turns exist now. Re-run the necessary setup before "
        "building on earlier results. Files written to the workspace and "
        "earlier artifacts are still on disk."
    )


def assemble_mcp_instructions(*, workspace: Path, layers: Sequence[Plugin] = ()) -> str:
    """What another agent's model is told about Makker's MCP server.

    That agent has its own system prompt and its own file and shell tools, so this
    covers only what it cannot know: that the session's REPLs are shared and
    persistent, how long calls, jobs and figures are handled, what the folder's
    plugins (``layers``) say, as Makker's agent gets it, and the guides.
    """
    from makker.agent.skills import skill_sources, skills_in_use

    brought = _brings_julia(layers)
    packages = (
        f"the Julia packages of the plugins below and {_julia_base()}" if brought else _julia_base()
    )
    lines = [
        f"Makker runs one persistent session in {workspace}, and records what is run there.",
        "",
        "- Run Julia only through `run_julia`, never as a separate `julia` process, which "
        "shares no state and pays the full compile time again. State persists between "
        "calls. Julia has an environment of its own for this project, made at the first "
        f"call with {packages}; `Pkg.add` adds a package.",
        "- `run_python` is a persistent Python REPL with an environment of its own for "
        f"this project, which starts with {_python_base()}; a `%pip install <name>` line "
        "adds a package. The two REPLs share the folder, not their state.",
        "- Do not write an API from memory. Read the matching guide with `read_guide` "
        "first, and check details in the session (`@doc`, `methods`, `help`) or in the "
        "installed source (a Julia package's is at `pkgdir(<Package>)`).",
        "- A call that runs long answers 'still running'. `julia_wait` returns its result "
        "and `julia_interrupt` stops it. Long simulations are normal: wait for them, do "
        "not start them again.",
        "- A command that runs for minutes (a simulator's executable, a build) can run "
        "as a job: `start_job` returns at once, `wait_job` and `list_jobs` follow it, "
        "and its output goes to a log file.",
        "- Print summaries rather than whole arrays or logs. Long output reaches you as "
        "its start and end, and the result names a file holding all of it.",
        "- Build Julia figures only with `plot_julia`. Its result names the saved PNG and "
        "a link to the live, interactive figure: give the user that link, or open it in "
        "your own browser pane if you have one. Drawing again with the same `slot` "
        f"updates an open page. {_PLOT_CONTROLS}",
        "- `add_plugin` adds a plugin (a simulator, or the guides and requirements of "
        "another program) when the task needs one that is not here. Its description "
        "lists them.",
        "- The first Julia call can take a while: a plugin's Julia packages are loaded "
        "once per session, and a folder used for the first time has its Julia "
        "environment installed first, which takes several minutes.",
    ]
    for fragment in plugin_sections(layers):
        lines += ["", fragment.strip()]
    lines += ["", "Guides (`read_guide` with the name):"]
    sources = skill_sources(plugins=collect_skill_dirs(layers), workspace=workspace)
    guides = [skill for skill in skills_in_use(sources) if skill.model_invocable]
    lines += [f"- {skill.name}: {skill.description}" for skill in guides]
    return "\n".join(lines)
