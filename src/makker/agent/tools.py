"""Deep Agents tools that wrap Makker core operations.

Only tools that bridge something the stock deep-agents tools cannot do
live here. Generic file/shell access is handled by deep-agents'
``read_file`` / ``write_file`` / ``edit_file`` / ``execute`` against the
workspace backend.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from typing import Annotated, Any

from langchain_core.tools import BaseTool, InjectedToolCallId, ToolException, tool

from makker.agent.pictures import model_image_block, saved_note, show_figures
from makker.agent.plot_julia import (
    make_close_plots_tool,
    make_plot_julia_tool,
    make_recapture_tool,
)
from makker.agent.show import make_show_tool
from makker.agent.tool_output import error_reply_tool
from makker.kernel.result import OnChunk, OutputChunk
from makker.paths import resolve_agent_path, resolve_in_workspace, workspace_root
from makker.session import Session
from makker.surfaces import renders_in_browser
from makker.trace.schema import ARTIFACT, ATTEMPT, artifact_payload

# langgraph exposes the active tool call's output-delta writer only through this
# ContextVar. Reading it directly keeps the tool's plain ``code: str`` signature (a
# ``ToolRuntime`` parameter would break standalone tool calls in tests). Guarded so
# a langgraph internals change just disables streaming.
try:  # pragma: no cover - import guard
    from langgraph.pregel._tools import _tool_call_writer
except Exception:  # pragma: no cover - langgraph internals moved
    _tool_call_writer = None  # type: ignore[assignment]


# A front end that runs the tools outside a langgraph graph (the MCP server) sets
# this around a call to receive the same live output the graph would stream.
tool_output_writer: ContextVar[Callable[[str], None] | None] = ContextVar(
    "tool_output_writer", default=None
)


def live_output_writer() -> Callable[[str], None] | None:
    """Where the tool call in progress streams its live output; None when nobody does.

    Read in the tool's own context, where the caller set the ContextVar
    (``tool_output_writer``, else langgraph's), and valid from any task after.
    """
    writer = tool_output_writer.get()
    if writer is None and _tool_call_writer is not None:
        writer = _tool_call_writer.get()
    return writer


def _on_chunk(write: Callable[[str], None]) -> OnChunk:
    """An ``on_chunk`` that passes each fragment of kernel output to ``write``,
    raw (carriage returns and ANSI intact; the UI renders it)."""

    def on_chunk(chunk: OutputChunk) -> None:
        if chunk.text:
            write(chunk.text)

    return on_chunk


# Julia can't reload a module already loaded this session, so a new version only
# takes effect in a fresh process. This is the one case where a restart is unavoidable.
_STALE_LOAD_RE = re.compile(r"restart julia to access the new version", re.IGNORECASE)
_STALE_LOAD_HINT = (
    "\n\n[harness] The new version won't load until Julia restarts (`reset_julia`), "
    "which clears all REPL state, so do it only when you need the new version."
)

# A just-added package failing to precompile is usually the env holding it at an
# old version; re-resolving the whole env normally lifts that.
_PRECOMPILE_FAIL_RE = re.compile(r"failed to precompile", re.IGNORECASE)
_PRECOMPILE_FAIL_HINT = (
    "\n\n[harness] If you just added the package, run `Pkg.update()` to re-resolve "
    "the env to newer compatible versions and retry. Treat it as a real "
    "incompatibility only if it still fails after that."
)

# Pkg marks a package it took in an older version than the newest. For one the
# call itself added, that is worth saying: Pkg kept every version the
# environment had and took what fits them, which can be years old.
_PROJECT_CHANGES_RE = re.compile(
    r"Updating `[^`\n]*Project\.toml`\n((?:[^\n]*\[[0-9a-f]{8}\][^\n]*\n)+)"
)
_HELD_BACK_RE = re.compile(r"^\s*[⌃⌅] \[[0-9a-f]{8}\] \+ (\S+) v(\S+)", re.MULTILINE)


def _held_back_hint(text: str) -> str:
    held = [
        f"{name} v{version}"
        for block in _PROJECT_CHANGES_RE.findall(text)
        for name, version in _HELD_BACK_RE.findall(block)
    ]
    if not held:
        return ""
    return (
        f"\n\n[harness] Pkg added {', '.join(dict.fromkeys(held))}, which is not the "
        "newest version: it kept the versions already in the environment and took "
        "what fits them. `Pkg.status(outdated=true)` shows the newest; "
        "`Pkg.add(name=..., version=...)` asks for it, and what is in the way moves."
    )


# `PkgId(...) not found` means the session's loaded modules no longer match the
# env, typically after a mid-session package change.
_MODULE_DESYNC_RE = re.compile(r"PkgId\(.*?\) not found", re.IGNORECASE)
_MODULE_DESYNC_HINT = (
    "\n\n[harness] The session's loaded modules are out of sync with the "
    "environment, usually after a mid-session install/update. `reset_julia` gives "
    "a fresh session that loads cleanly from the manifest. Reset clears all REPL "
    "state, so use it deliberately."
)


# What a session on a machine without Julia answers a Julia call with, so the
# user hears what brings it, whether or not the model repeats the prompt's note.
NO_JULIA_REPLY = (
    "ERROR: this machine has no Julia, so this session has no Julia REPL. Tell the "
    "user: `makker setup`, run in a terminal, fetches Julia for Makker's own use and "
    "changes nothing else on the machine; a session started after it has Julia."
)


def make_no_julia_tool():
    @error_reply_tool
    async def run_julia(code: str, description: str = "") -> str:
        """Evaluate Julia code. This machine has no Julia: the reply says what
        the user can do to get it.

        Args:
            code: Julia code to evaluate.
            description: What this run does, in a few words.
        """
        return NO_JULIA_REPLY

    return run_julia


def make_run_julia_tool(session: Session):
    @error_reply_tool
    async def run_julia(
        code: str, tool_call_id: Annotated[str, InjectedToolCallId], description: str = ""
    ) -> str | list[dict[str, Any]]:
        """Evaluate Julia code in a persistent REPL session.

        State (variables, functions, loaded packages) persists across calls.
        Compilation cost is paid once per package per session.

        As in a notebook, a figure the code displays or ends with is saved as a
        still picture and given to you to look at.

        Args:
            code: Julia code to evaluate. Can be multi-line.
            description: What this run does, in a few words. The user sees it in
                place of the code.

        Returns:
            REPL-style output: printed output plus the return value, or an
            error description if the evaluation failed.
        """
        figures: list[Path] = []
        reply = partial(_repl_reply, session, "Julia", code, tool_call_id, figures)
        return await _repl_call(session, "run_julia", reply, figures)

    return run_julia


async def _repl_call(
    session: Session,
    tool: str,
    reply: Callable[[OnChunk | None], Awaitable[str]],
    figures: list[Path],
) -> str | list[dict[str, Any]]:
    """Make a REPL call; its reply, with the figures it made (``figures``,
    filled by ``reply``) to look at. Where the session keeps jobs with a
    bounded wait, a call still running after it becomes a job, and the reply
    says so: the job's result has the figures."""
    jobs = getattr(session, "jobs", None)
    if jobs is None or jobs.eval_wait is None:
        # The writer is taken here, in the tool's context, so it stays valid when
        # the kernel's pump task (a different task) calls it.
        writer = live_output_writer()
        on_chunk = _on_chunk(writer) if writer is not None else None
        return _with_figures(await reply(on_chunk), figures)
    from makker.agent.job_tools import still_running
    from makker.jobs.manager import StillRunning

    async def evaluate(sink: Callable[[str], None]) -> str | list[dict[str, Any]]:
        return _with_figures(await reply(_on_chunk(sink)), figures)

    try:
        return await jobs.run_eval(tool, evaluate, on_output=live_output_writer())
    except StillRunning as still:
        return still_running(still.job)


async def _repl_reply(
    session: Session,
    language: str,
    code: str,
    tool_call_id: str | None,
    figures: list[Path],
    on_chunk: OnChunk | None,
) -> str:
    """Evaluate ``code`` in the session's ``language`` REPL ("Julia" or
    "Python"); its reply, raised if it is an error.

    The figures the code made are kept beside the call and added to ``figures``.
    """
    julia = language == "Julia"
    repl = session.julia if julia else session.python
    try:
        result = await repl.eval(code, on_chunk=on_chunk)
    except Exception as exc:
        from makker.julia.env_setup import EnvSetupError
        from makker.julia.requirements import JuliaRequirementError

        if julia and isinstance(exc, (EnvSetupError, JuliaRequirementError)):
            # The project's Julia could not be made ready; the next call tries again.
            return f"ERROR: Julia could not be set up for this project: {exc}"
        # The environment could not be made, or the process died (killed or
        # crashed): a recoverable error rather than a raw traceback, with the
        # way out. The kernel explains what it can about the death; keep that
        # intact, since a crash and an out-of-memory kill call for different
        # next steps.
        return (
            f"ERROR: the {language} session is unavailable: {exc or type(exc).__name__}\n"
            f"Call `reset_{language.lower()}` to start a fresh session. A session that dies "
            "repeatedly on the same step is running out of memory or hitting a "
            "crash, so retrying it unchanged will not help."
        )
    text = result.output
    if result.error:
        # Keep anything the code printed before it threw, then the error.
        text = f"ERROR: {result.error}"
        if result.output.strip():
            text = f"{result.output}\n{text}"
    if julia:
        folder = getattr(session, "julia_figures", None)
        files = sorted(folder.glob("*.png")) if folder is not None and folder.is_dir() else []
    else:
        files = repl.take_figures()
    notes = _keep_figures(session, files, tool_call_id, figures)
    text = "\n".join([*([text] if text else []), *notes])
    # No model-facing truncation here: an oversized result is offloaded
    # recoverably by the context-editing middleware (the agent can re-read
    # it selectively), which beats destroying the middle of the output.
    # The kernel's own buffers bound what can arrive (see makker.kernel).
    if julia:
        text = _julia_hints(text)
    # Said once, by the call that made it: where the packages it adds go.
    text += _said_once(repl)
    if result.error:
        raise ToolException(text)
    return text


def _julia_hints(text: str) -> str:
    """``text``, a Julia reply, with the hints what it says calls for."""
    if _STALE_LOAD_RE.search(text):
        text += _STALE_LOAD_HINT
    if _PRECOMPILE_FAIL_RE.search(text):
        text += _PRECOMPILE_FAIL_HINT
    if _MODULE_DESYNC_RE.search(text):
        text += _MODULE_DESYNC_HINT
    return text + _held_back_hint(text)


def _said_once(repl: Any) -> str:
    """What making the REPL's environment had to say, as the end of a reply;
    nothing after the first time."""
    note = getattr(repl, "env_note", None)
    if not note:
        return ""
    repl.env_note = None
    return f"\n\n[harness] {note}"


async def _fresh(repl: Any, language: str) -> str | None:
    """Start ``repl`` again: the cheap cooperative reset, else, where the session
    is unresponsive or already gone (the process was killed, say), a full
    restart of the process, which does not depend on the old session at all.
    An error reply where neither works."""
    try:
        await repl.reset()
    except Exception:
        try:
            await repl.restart()
        except Exception as exc:
            return f"ERROR: failed to restart {language}: {exc}"
    return None


def _named_folder(name: str, session: Session) -> Path | None:
    """The folder a path from the agent names, where there is one."""
    folder = resolve_agent_path(name.strip(), workspace=session.workspace or workspace_root())
    return folder if folder is not None and folder.is_dir() else None


def _julia_environment(session: Session, name: str) -> str | Path | None:
    """The environment ``reset_julia(environment=name)`` names: ``None`` the
    project's, a plugin's name its own, else a folder. Raises ``ValueError``
    with what there is."""
    if name.strip().lower() == "project":
        return None
    own = session.julia.environments()
    if name in own:
        return name
    path = Path(name.strip())
    folder = _named_folder(str(path.parent if path.name == "Project.toml" else path), session)
    if folder is not None:
        return folder
    known = ", ".join(['"project"', *(f'"{each}"' for each in own)])
    raise ValueError(
        f"there is no environment {name!r}. Name one of {known}, or a folder "
        "with a Julia project in it."
    )


def make_reset_julia_tool(session: Session):
    @error_reply_tool
    async def reset_julia(environment: str = "") -> str:
        """Restart Julia with a fresh session, on its environment or on another.

        It clears ALL state you built (variables, your `using` imports, and anything
        like models or simulation results) and the next run pays compilation again.
        Use it deliberately: when a module must be reloaded (Julia can't swap a
        module already loaded this session, e.g. after installing or updating one),
        to recover when the session has died (a killed or crashed process), or to
        work in another Julia environment. Prefer installing packages before
        building up expensive state.

        Args:
            environment: Start Julia on another environment: "project" for the
                project's own, the name of a plugin that has an environment of its
                own, or a folder with a Julia project. Empty keeps the one it is on.

        Returns:
            Confirmation that the session was restarted, or an error description.
        """
        from makker.agent.job_tools import julia_jobs

        ended = [job.id for job in julia_jobs(session)]
        were = "was" if len(ended) == 1 else "were"
        note = f"\n\nThis stopped {' and '.join(ended)}, which {were} still running." * bool(ended)
        if environment:
            switched = await _switch_julia(session, environment)
            return switched if switched.startswith("ERROR") else switched + note
        if failed := await _fresh(session.julia, "Julia"):
            return failed
        session.forget_live_plots()
        return (
            "Julia restarted with a fresh session, set up as when this session "
            "started. Your variables, results and `using` imports were cleared: "
            "run the `using` lines you need again." + note
        )

    return reset_julia


async def _switch_julia(session: Session, environment: str) -> str:
    julia = session.julia
    if not hasattr(julia, "use"):
        return "ERROR: this session's Julia cannot be started on another environment."
    try:
        chosen = _julia_environment(session, environment)
        where = await julia.use(chosen)
    except Exception as exc:
        return f"ERROR: Julia was not started on {environment}: {exc}"
    session.forget_live_plots()
    return (
        f"Julia started again on the environment in {where}, with a fresh session. "
        "Your variables, results and `using` imports were cleared."
    ) + _said_once(julia)


# How many of one call's figures the model is given to look at.
_FIGURES_VIEWED = 4


def _keep_figures(
    session: Session, files: list[Path], tool_call_id: str | None, figures: list[Path]
) -> list[str]:
    """Keep the figure files a REPL call wrote beside the call, and add them to
    ``figures``. The lines of the reply that say where they are."""
    shown = show_figures(session, files, tool_call_id=tool_call_id)
    figures += [session.output_dir / rel for rel in shown]
    notes = [saved_note(session, rel, "figure") for rel in shown]
    if len(shown) > _FIGURES_VIEWED:
        notes.append(f"[you are given the first {_FIGURES_VIEWED} to look at]")
    return notes


def _with_figures(text: str, figures: list[Path]) -> str | list[dict[str, Any]]:
    """A REPL call's reply with the first of its figures for the model to look at."""
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for figure in figures[:_FIGURES_VIEWED]:
        with suppress(Exception):
            blocks.append(model_image_block(figure))
    return blocks if len(blocks) > 1 else text


def make_run_python_tool(session: Session):
    @error_reply_tool
    async def run_python(
        code: str, tool_call_id: Annotated[str, InjectedToolCallId], description: str = ""
    ) -> str | list[dict[str, Any]]:
        """Evaluate Python code in a persistent REPL session.

        State (variables, functions, imported modules) persists across calls. The
        value of the last expression is returned, as in a notebook cell.

        Figures work as in a notebook too: a matplotlib figure the code shows
        (`plt.show()`), leaves open or ends with is saved and given to you to
        look at, and is closed after.

        Install a package with a line `%pip install <name>`: it goes into the
        project's own Python environment and can be imported straight away.

        Args:
            code: Python code to evaluate. Can be multi-line.
            description: What this run does, in a few words. The user sees it in
                place of the code.

        Returns:
            REPL-style output: printed output plus the value of the last
            expression, or the traceback if the evaluation failed.
        """
        figures: list[Path] = []
        reply = partial(_repl_reply, session, "Python", code, tool_call_id, figures)
        return await _repl_call(session, "run_python", reply, figures)

    return run_python


def _python_environment(session: Session, name: str) -> Path | None:
    """The interpreter ``reset_python(environment=name)`` names: ``None`` the
    project's. Raises ``ValueError`` when there is none."""
    from makker.python.env import env_python

    if name.strip().lower() == "project":
        return None
    given = resolve_agent_path(name.strip(), workspace=session.workspace or workspace_root())
    if given is not None and given.is_dir():
        # A virtual environment's, or a Conda one's on Windows.
        for python in (env_python(given), given / "python.exe", given / "bin" / "python3"):
            if python.is_file():
                return python
    elif given is not None and given.is_file():
        return given
    raise ValueError(
        f'there is no Python in {name!r}. Name "project" for the project\'s '
        "environment, an environment's folder, or an interpreter."
    )


def make_reset_python_tool(session: Session):
    @error_reply_tool
    async def reset_python(environment: str = "") -> str:
        """Restart Python with a fresh session, on its environment or on another.

        It clears ALL state you built (variables, imports, results). Installed
        packages stay. Use it when a package that is already imported must be
        loaded again at another version, to recover when the session has died,
        or to work in another Python environment.

        Args:
            environment: Start Python on another environment: "project" for the
                project's own, the folder of a virtual or Conda environment, or an
                interpreter. Empty keeps the one it is on.

        Returns:
            Confirmation that the session was restarted, or an error description.
        """
        repl = session.python
        if environment:
            try:
                where = await repl.use(_python_environment(session, environment))
            except Exception as exc:
                return f"ERROR: Python was not started on {environment}: {exc}"
            return (
                f"Python started again with {where}, with a fresh session. Your "
                "variables, results and imports were cleared."
            )
        if failed := await _fresh(repl, "Python"):
            return failed
        return (
            "Python restarted with a fresh session. Your variables, results and "
            "imports were cleared: run the imports you need again."
        )

    return reset_python


def make_record_attempt_tool(session: Session):
    @tool
    async def record_attempt(
        rationale: str,
        metrics: dict[str, float] | None = None,
        parameters_changed: dict[str, Any] | None = None,
        parent_attempt_id: str | None = None,
        candidate_path: str | None = None,
        plot_artifact_path: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Log one step of an iterative investigation to the session trace.

        Call this once **per tried configuration**, not once at the end with
        everything bundled in. The baseline is itself an attempt (the
        "root"); each hypothesis you actually evaluate is its own call with
        the previous one as ``parent_attempt_id``.

        Pair every call with ``plot_julia`` and pass the resulting
        ``artifacts/<slot>.<format>`` path as ``plot_artifact_path`` so the
        report can embed one figure per attempt. See the
        ``investigation-loop`` skill.

        Args:
            rationale: Short reason for this step.
            metrics: Named scalar metrics (optional).
            parameters_changed: Mapping of param paths to new values or
                ``(old, new)`` pairs (optional).
            parent_attempt_id: Id returned by an earlier call. Omit for
                the root (baseline) attempt.
            candidate_path: Workspace path to the file being edited (optional).
            plot_artifact_path: Workspace-relative path of the comparison
                plot created with ``plot_julia`` for this attempt, usually
                ``artifacts/<slot>.png``.
            notes: Free-form short label (optional).

        Returns ``"attempt #N (parent #M) · key=value · id=<uuid>"``. The last
        token is the id to pass back as ``parent_attempt_id`` next time.
        """
        attempt_id = str(uuid.uuid4())
        # Numbered from 1 by the session's record, so the agent can speak of
        # "attempt #N": the tool is made again each time the agent is rebuilt.
        recorded = [event.payload.get("id") for event in session.trace.events_of(ATTEMPT)]
        index = len(recorded) + 1
        parent_index = (
            recorded.index(parent_attempt_id) + 1 if parent_attempt_id in recorded else None
        )

        session.trace.append(
            ATTEMPT,
            {
                "id": attempt_id,
                "parent_id": parent_attempt_id,
                "rationale": rationale,
                "parameters_changed": dict(parameters_changed or {}),
                "metrics": dict(metrics or {}),
                "candidate_path": candidate_path,
                "plot_artifact_path": plot_artifact_path,
                "notes": notes,
            },
        )

        metric_str = (
            ", ".join(f"{k}={_fmt_metric(v)}" for k, v in (metrics or {}).items()) or "no metrics"
        )
        parent_str = f" (parent #{parent_index})" if parent_index else ""
        return f"attempt #{index}{parent_str} · {metric_str} · id={attempt_id}"

    return record_attempt


def _fmt_metric(value: Any) -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{f:.4g}"


def make_write_report_tool(session: Session, *, surface: str | None = None):
    web = renders_in_browser(surface or session.surface)

    @tool
    async def write_report(
        narrative: str = "",
        title: str | None = None,
        blocks: list[dict] | None = None,
        custom_css: str = "",
        output_path: str | None = None,
    ) -> str:
        """Write an HTML report for the session and open it in the browser.

        Use this when the user asks for a written summary of an investigation.
        There are two ways to build the report; choose what fits the work.

        Simple (default): pass ``narrative``, the Markdown prose you write
        yourself. ``![caption](artifacts/plot.png)`` embeds a figure. Any
        attempts you logged with ``record_attempt`` are appended as a
        metric/exploration section. With nothing logged, the report is just your
        write-up.

        Composed: pass ``blocks``, an ordered list of typed building blocks you
        arrange yourself, with your own titles; nothing is auto-added. Types:
          - ``{"type": "prose", "markdown": "## Heading\\n..."}``
          - ``{"type": "figure", "path": "artifacts/x.png", "caption": "..."}``
          - ``{"type": "metrics", "title": "Best fit", "rows": {"RMSE (mV)": 15.9}}``
          - ``{"type": "table", "title": "...", "headers": [...], "rows": [[...]]}``
          - ``{"type": "exploration"}``: the attempt tree and metric chart, shown
            when you logged attempts.
          - ``{"type": "html", "html": "<div>...</div>"}``: raw HTML for a fully
            custom block; pair it with ``custom_css`` to style it.

        Args:
            narrative: Markdown prose for the simple layout (ignored if ``blocks``
                is given).
            title: Optional page title, shown as the page heading (defaults to
                what the session works with). Your first block need not repeat it.
            blocks: Optional ordered building blocks to compose the report body.
            custom_css: Optional extra CSS appended to the report's stylesheet,
                for restyling or styling your own ``html`` blocks.
            output_path: Where to write the HTML, inside the workspace. Defaults
                to the session output directory
                (``makker-output/sessions/<id>/report.html``), which is also
                used when the path would replace a file other than a report
                written earlier in this session.
        """
        from makker.open_file import open_path
        from makker.transcript.report import render_report

        note = ""
        # On the web surface the report is pinned into the app's canvas, so it
        # must live under the session's artifacts dir (where the server serves
        # it from) rather than open in a desktop browser.
        if web:
            out = session.output_dir / "artifacts" / "report.html"
            if output_path:
                note = " (shown in the app; the report lives in the session artifacts)"
        else:
            out = (
                resolve_in_workspace(output_path, workspace=session.workspace)
                if output_path
                else None
            )
            if out is None:
                out = session.output_dir / "report.html"
                if output_path:
                    note = (
                        f" (requested path {output_path!r} is outside the workspace; "
                        "wrote to the session output directory instead)"
                    )
            elif _replaces_other_files(out, session.reports):
                out = session.output_dir / "report.html"
                note = (
                    f" (writing to {output_path!r} would replace a file this session's "
                    "reports did not write; wrote to the session output directory instead)"
                )
        out.parent.mkdir(parents=True, exist_ok=True)

        ws = session.workspace or workspace_root()
        artifact_dirs = [
            ws,
            ws / "artifacts",
            session.output_dir / "artifacts",
            session.state_dir / "artifacts",
        ]

        render_report(
            session.trace.iter_events(),
            out,
            narrative_markdown=narrative,
            title=title,
            session_id=session.session_id,
            works_with=session.display_name,
            artifact_dirs=artifact_dirs,
            blocks=blocks,
            custom_css=custom_css,
        )
        session.note_report(out)
        if web:
            # Surface it to the app as a report view (pinned to the canvas) rather
            # than opening a desktop browser window the web user would never see.
            rel = out.relative_to(session.output_dir).as_posix()
            session.trace.append(
                ARTIFACT,
                artifact_payload(
                    path=rel,
                    mime="text/html",
                    caption=title or f"{session.display_name} report",
                    format="html",
                    kind="report",
                    slot="report",
                ),
            )
            return f"wrote the report and showed it in the app ({rel})" + note
        open_path(out)
        return str(out) + note

    return write_report


def _replaces_other_files(out: Path, reports: set[Path]) -> bool:
    """Whether a report at ``out`` would replace a file none of ``reports`` wrote.

    A report writes ``out`` and the transcript beside it; ``reports`` are the
    ones this session wrote.
    """
    from makker.transcript.report import TRANSCRIPT_FILENAME

    out = out.resolve()
    if out in reports:
        return False
    beside_a_report = any(report.parent == out.parent for report in reports)
    return out.exists() or (not beside_a_report and (out.parent / TRANSCRIPT_FILENAME).exists())


def session_tools(session: Session, *, surface: str | None = None) -> list[BaseTool]:
    """The REPL, plotting and record-keeping tools every front end offers.

    ``build_agent`` gives them to the agent, and a front end that exposes the
    session to someone else's agent (the MCP server) serves the same list, so the
    two cannot drift. ``surface`` defaults to ``session.surface``. Each REPL's
    tools are there when the session has that REPL.
    """
    surface = surface or session.surface
    python = [make_run_python_tool(session), make_reset_python_tool(session)]
    jobs: list[BaseTool] = []
    if getattr(session, "jobs", None) is not None:
        from makker.agent.job_tools import make_job_tools

        jobs = make_job_tools(session)
    plugins: list[BaseTool] = []
    if getattr(session, "plugin_control", None) is not None:
        from makker.agent.plugin_tools import make_plugin_tools

        plugins = make_plugin_tools(session)
    julia = session.julia is not None
    return [
        *(
            [make_run_julia_tool(session), make_reset_julia_tool(session)]
            if julia
            else [make_no_julia_tool()]
        ),
        *(python if getattr(session, "python", None) is not None else []),
        *(
            [
                make_plot_julia_tool(session, surface=surface),
                make_recapture_tool(session, surface=surface),
                make_close_plots_tool(session, surface=surface),
            ]
            if julia
            else []
        ),
        make_show_tool(session),
        make_record_attempt_tool(session),
        make_write_report_tool(session, surface=surface),
        *jobs,
        *plugins,
    ]
