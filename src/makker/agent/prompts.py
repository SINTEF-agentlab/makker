"""Build the per-session system prompt.

Everything Makker adds to the model's system prompt is assembled here,
deterministically from the session's plugins, the REPLs it has, the front end
and whether a window can open. The text is put together from sections, each
there when what it speaks of is there, and none of them asks which plugin is
special. Each rule is stated once, here or in a tool's description, not both.
deepagents adds the skills list, the memory index and the todo list's section
after it (``agent.builder``).
"""

from __future__ import annotations

import os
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
    others: str = "",
    subagent: bool = False,
) -> str:
    """The session's system prompt, or with ``subagent`` its general-purpose subagent's.

    ``python`` and ``julia`` say which REPLs the session has, ``jobs`` whether
    it keeps jobs (``start_job``). ``package_sources`` is where each Julia
    package's source is, by package name, once Julia has said; ``apart`` the
    environment of each plugin that has one of its own, by plugin name;
    ``others`` names the project's other sessions, for the agent itself.
    ``workspace`` is left out for the attribution hash, as are the paths, so
    that a per-session path does not move it.
    """
    repls = _repls(plugins, python=python, julia=julia)
    web = surface == "web"
    sections = [
        _role(repls),
        _how_to_work(),
        _where_you_work(workspace, repls, jobs=jobs, others="" if subagent else others),
        _julia(plugins, web=web, open_windows=open_windows, subagent=subagent)
        if julia
        else NO_JULIA,
    ]
    if python:
        sections.append(_python(subagent=subagent))
    if subagent:
        sections.append(_as_a_subagent(repls))
    else:
        sections.append(_what_the_user_sees(surface, windows=web or open_windows))
        if resumed and repls:
            sections.append(_resume_note(repls))
    sections += plugin_sections(
        plugins, julia=julia, package_sources=package_sources or {}, apart=apart or {}
    )
    return "\n\n".join(section.strip("\n") for section in sections)


def _repls(plugins: Sequence[Plugin], *, python: bool, julia: bool) -> list[str]:
    """The session's REPLs, the one its plugins bring packages for first."""
    order = ("Julia", "Python") if julia and _brings_julia(plugins) else ("Python", "Julia")
    there = {"Julia": julia, "Python": python}
    return [name for name in order if there[name]]


def _brings_julia(plugins: Sequence[Plugin]) -> bool:
    """Whether a plugin brings Julia packages for the session to load."""
    return any(p.julia is not None and p.julia.imports for p in plugins)


def _sessions(repls: Sequence[str]) -> str:
    """``the Julia session``, ``the Julia and Python sessions``."""
    return f"the {_and(repls)} session{'s' if len(repls) > 1 else ''}"


def _role(repls: Sequence[str]) -> str:
    sessions = f"persistent {_and(repls)} session{'s' if len(repls) > 1 else ''}, " if repls else ""
    return (
        "You are Makker, an AI agent for computational science. You work in the user's "
        f"project folder with {sessions}the file system, a shell, and what this "
        "project's plugins bring."
    )


def _how_to_work() -> str:
    rules = [
        "Report what this session produced. A result you give (a simulation output, a "
        "computed or measured value) comes from tool output; when it is no longer in "
        "view, run or read it again rather than recall it. Say plainly what you "
        "assumed, what failed and what was not checked.",
        "Look up what you are unsure of, and stop when you know enough. For an "
        "unfamiliar API or file format: a matching skill first, then a small try in "
        "the session, then the installed documentation or source. A call that fails "
        "is often the quickest answer.",
        "Put work the user will keep (a model, a script, results) in files in the "
        "project folder and run those files. Use the sessions directly for quick "
        "checks.",
        "Keep what you write inside the project folder unless the user points "
        "elsewhere, and ask before installing a program on the machine itself.",
    ]
    return "## How to work\n\n" + "\n".join(f"- {rule}" for rule in rules)


def _where_you_work(
    workspace: Path | None, repls: Sequence[str], *, jobs: bool, others: str
) -> str:
    folder = str(workspace) if workspace is not None else None
    example = "model.jl" if repls[:1] == ["Julia"] else "model.py"
    project_file = f"`{folder.rstrip('/')}/{example}`" if folder else "under it"
    where = "In a session or the shell" if repls else "In the shell"
    lines = [
        "All tools see one real file system: a file you write is the file "
        f"{'a session or ' if repls else ''}the shell opens. An absolute path starts at "
        f"the machine's root, so a project file is {project_file}, not `/{example}`. "
        f"{where} a relative path is under the working directory."
    ]
    if os.name == "nt":
        lines.append(
            "This is Windows, and the shell is `cmd.exe`. It runs one line, on which `&&` "
            "or `&` chains commands."
        )
    if len(repls) > 1:
        lines.append(
            f"The {_and(repls)} sessions keep their state between calls. They share "
            "the working directory but not their variables: pass data between them in "
            "files. Work in the language the user names or the project's files are in."
        )
    elif repls:
        lines.append(f"The {repls[0]} session keeps its state between calls.")
    if jobs:
        running = (
            "A long call in a session becomes one by itself, so keep session work in the "
            "session; `start_job` runs a shell command as one."
            if repls
            else "`start_job` runs a shell command in the background."
        )
        lines.append(
            f"Work that takes minutes runs as a job. {running} `execute` is for short commands."
        )
    lines.append("Installed packages are read-only.")
    if others:
        lines.append(
            f"Other sessions of this project, to look things up in with `history`: {others}."
        )
    head = "## Where you work\n\n"
    if folder:
        head += f"Working directory: {folder}\n"
    return head + "\n".join(f"- {line}" for line in lines)


def _julia_base_phrase() -> str:
    """A few of the packages every project's Julia environment has."""
    from makker.julia.prepared import base_packages

    base = set(base_packages())
    named = []
    if {"Makie", "CairoMakie", "GLMakie", "WGLMakie"} <= base:
        named.append("Makie with CairoMakie, GLMakie and WGLMakie")
    named += [name for name in ("CSV", "DataFrames", "Unitful") if name in base]
    return ", ".join(named) + " and more"


def _whose(language: str, *, subagent: bool) -> str:
    return f"your own {language} session" if subagent else f"the project's one {language} session"


def _julia(plugins: Sequence[Plugin], *, web: bool, open_windows: bool, subagent: bool) -> str:
    holds = (
        "The environment holds the plugins' packages and a base of common ones"
        if _brings_julia(plugins)
        else "The environment is the project's own, with a base of common packages"
    )
    run = (
        f"`run_julia` runs code in {_whose('Julia', subagent=subagent)}. Run all Julia there, "
        "never as a `julia` process through `execute`, which has none of the session's "
        f"state and compiles everything again. {holds} ({_julia_base_phrase()}: `Pkg.status()` "
        "lists them); `Pkg.add` adds a package. A package's documentation, examples and "
        "source are on disk at `pkgdir(<Package>)`."
    )
    if subagent:
        figures = (
            "A Makie figure the code displays or ends with is saved as a picture, which "
            "comes back to you. Skills that name `plot_julia` mean the main agent's live "
            "figures: draw the same figure with `run_julia`."
        )
        return f"## Julia\n\n{run}\n\n{figures}"
    if web:
        shown = (
            "shows it to the user in a side panel they can rotate, zoom and pan; the "
            "picture also comes back to you"
        )
    elif open_windows:
        shown = (
            "opens it in a window the user can rotate, zoom and step; the picture also "
            "comes back to you"
        )
    else:
        shown = "saves a picture of it, which also comes back to you"
    plot = (
        f"`plot_julia` draws a figure and {shown}. Use it for every Julia figure the user "
        "should see, with a package's own plotting functions where it has them."
    )
    if web or open_windows:
        plot += " `recapture_julia_plot` shows you a figure as the user has it now."
    plot += " The `plotting-basics` skill has the rest."
    return f"## Julia\n\n{run}\n\n{plot}"


def _python(*, subagent: bool) -> str:
    return (
        f"## Python\n\n`run_python` runs code in {_whose('Python', subagent=subagent)}. Its "
        f"environment is the project's own and starts with {_python_base()}; a "
        "`%pip install <name>` line adds a package. A matplotlib figure the code shows "
        "or leaves open is saved and comes back to you."
    )


def _what_the_user_sees(surface: str, *, windows: bool) -> str:
    if surface == "web":
        text = (
            "The user reads your replies in a web app. A picture a call makes comes back "
            "to you and appears small beside that step: check that it shows what you "
            "meant before you describe it. To show one large, link it where you discuss "
            "it, `![caption](path)`, or `show` a picture, a film or an HTML page."
        )
    else:
        text = (
            "The user reads your replies in a terminal. A picture a call makes comes back "
            "to you: check that it shows what you meant before you describe it. `show` "
            "hands the user a picture or a film in a file, or opens an HTML page."
        )
    study = "what was tried in this chat, what came of it and what the answers rest on"
    if surface == "web":
        text += (
            f"\n\nUnder Study in the side panel the user finds {study}. It is written from "
            "the chat, so what is said here comes into it by itself, and its menu saves it "
            "as one HTML file. `[the study](#study)` opens it."
        )
    elif surface == "tui":
        text += (
            f"\n\n`/study` shows the user {study}. It is written from the chat, so what is "
            "said here comes into it by itself. `/study page` makes one HTML file of it."
        )
    if not windows:
        # Said apart and as what to tell the user: put as a property of the plot
        # tool, it left gpt-6-luna telling the user to drag a still picture round.
        text += (
            "\n\nThis session has no display: every figure reaches the user as a still "
            "picture. Do not tell them they can rotate, zoom or drag it, or that a "
            "window opened. When they want to turn a figure, tell them it is a still "
            "picture here and offer a script they can run where a window can open."
        )
    return f"## What the user sees\n\n{text}"


def _as_a_subagent(repls: Sequence[str]) -> str:
    own = (
        f" In {_sessions(repls)} you work alone: nothing is defined there at the start, and "
        "all of it is gone once you report. So save to a file what the main agent is to go on "
        "with, and wait for a run that takes long before you report."
        if repls
        else ""
    )
    return (
        "## Your part\n\nYou are a subagent: the main agent has handed you the task in the "
        "message below. Do all of it yourself. Nobody answers questions while you work, so "
        "make a sensible choice where something is open, and say which you made. Only your "
        "last message reaches the main agent, so report there what it asked for: the "
        "results with their units, the paths of files you wrote, and what failed or was "
        "not checked."
        "\n\nYou share the project folder with the main agent and with subagents that may be "
        f"at work now. Use what is there, and leave alone what you did not make.{own}"
    )


def _resume_note(repls: Sequence[str]) -> str:
    """Tell the agent the conversation outlived the REPLs' processes.

    Without it the agent assumes variables and loaded packages from earlier
    turns still exist and walks into UndefVarErrors instead of re-running
    its setup.
    """
    started = "was started" if len(repls) == 1 else "were started"
    return (
        "## Resumed conversation\n\nThis conversation was resumed: the chat history is "
        f"back, but {_sessions(repls)} {started} again, without the variables, packages "
        "and results of earlier turns. Run the setup again before building on them; "
        "files in the project folder are still there."
    )


NO_JULIA = (
    "## Julia\n\nThis machine has no Julia, so this session has none. `makker setup`, "
    "which the user runs in a terminal, fetches Julia for Makker's own use and changes "
    "nothing else on the machine; a session started after it has Julia."
)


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
            parts.append(f"{main}'s source, with its examples and documentation, is at {source}.")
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
        "as a job: `start_job` starts it, `wait_job` and `list_jobs` follow it, "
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
