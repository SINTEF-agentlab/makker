"""``makker`` (run / TUI / headless turn) subcommand."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
from typing import Any

from makker import __version__
from makker.interfaces.cli._helpers import (
    add_plugin_flags,
    add_session_flags,
    add_workspace_flags,
    named_plugins,
    not_a_project,
    put_named_plugins,
    resolve_add_dirs,
)
from makker.paths import workspace_root
from makker.plugins import environments, listing
from makker.session import (
    list_sessions,
    read_last_session,
    recorded_model,
    resolve_session_id,
    resumed_approval,
    session_dir,
    write_last_session,
)
from makker.workspace import (
    load_workspace_config,
    resolve_julia_project,
)


def build_parser(prog: str = "makker tui") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=("An AI agent for computational science."),
        epilog=(
            "Interfaces: `makker` (web UI, also `makker web`), `makker tui` "
            '(terminal), `makker run "<prompt>"` (one-shot). Setup: '
            "`makker setup`. Other commands: `plugins`, `doctor`, "
            "`upgrade`, `transcript [<id>]`, `sessions`, `review`, `eval`."
        ),
    )
    parser.add_argument("--version", action="version", version=f"makker {__version__}")
    add_plugin_flags(parser)
    add_session_flags(parser)
    add_workspace_flags(parser)
    parser.add_argument(
        "--continue",
        dest="continue_last",
        action="store_true",
        help="Continue the most recent session in this workspace.",
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const="",
        default=None,
        metavar="SESSION",
        help=(
            "Resume an earlier session by id (or unique prefix). With no "
            "value, pick from a list of recent sessions."
        ),
    )
    parser.add_argument(
        "--approval-mode",
        choices=["ask", "workspace", "auto"],
        default=None,
        help=(
            "Human-in-the-loop policy: ask (default) prompts before shell and "
            "file edits; workspace auto-allows write_file/edit_file; auto "
            "allows all side-effecting tools."
        ),
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        help="Prompt for a single headless turn (used by `makker run`).",
    )
    return parser


def dispatch(args: argparse.Namespace) -> int:

    from makker.update_check import notify_at_launch

    notify_at_launch()

    ws = workspace_root()
    refusal = not_a_project(ws)
    if refusal is not None:
        print(f"error: {refusal}", file=sys.stderr)
        return 2
    if named_plugins(args) and not put_named_plugins(args, ws):
        return 2
    config = load_workspace_config(ws)

    try:
        resume_id = _resolve_resume_id(args)
    except _ResumeCancelled:
        return 0
    except _ResumeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    # A resumed session keeps its own list: the plugins named go on it too.
    if resume_id and named_plugins(args):
        kept = listing.recorded(session_dir(resume_id))
        if kept is not None:
            for name in named_plugins(args):
                kept = listing.with_plugin(kept, name, ws)
            listing.record(session_dir(resume_id), kept)

    try:
        return asyncio.run(_run_session(args, config, resume_id=resume_id))
    except KeyboardInterrupt:
        # Ctrl+C during the synchronous startup (Julia kernel, env bootstrap,
        # warm-up), before the TUI takes over input. Exit cleanly instead of
        # dumping a traceback.
        print("\nStartup interrupted.", file=sys.stderr)
        return 130
    except asyncio.CancelledError:  # SIGTERM or SIGHUP; the session is closed
        return 1


class _ResumeError(Exception):
    """A --continue/--resume request that cannot be satisfied."""


class _ResumeCancelled(Exception):
    """The user declined to pick a session from the resume list."""


def _resolve_resume_id(args: argparse.Namespace) -> str | None:
    """The session id to resume, or ``None`` for a fresh session."""
    if args.continue_last and args.resume is not None:
        raise _ResumeError("--continue and --resume are mutually exclusive.")

    if args.continue_last:
        sid = read_last_session()
        if sid is None or not (session_dir(sid) / "trace.sqlite").exists():
            raise _ResumeError("no previous session found in this workspace.")
        return sid

    if args.resume is None:
        return None
    if args.resume:
        sid = resolve_session_id(args.resume)
        if sid is None:
            raise _ResumeError(
                f"no unique session matches {args.resume!r}. Run `makker sessions` to list them."
            )
        return sid
    return _pick_session()


def _pick_session(limit: int = 15) -> str:
    """Interactive resume picker: list recent sessions, read one choice."""
    from makker.interfaces.cli.sessions import format_session_line

    sessions = list_sessions()[:limit]
    if not sessions:
        raise _ResumeError("no previous sessions found in this workspace.")
    if not sys.stdin.isatty():
        raise _ResumeError("--resume needs a session id when stdin is not a terminal.")

    print("Recent sessions:", file=sys.stderr)
    for index, info in enumerate(sessions, start=1):
        print(f"  {index:2}. {format_session_line(info)}", file=sys.stderr)
    try:
        answer = input("Resume which session? [number, or Enter to cancel] ").strip()
    except (EOFError, KeyboardInterrupt):
        raise _ResumeCancelled() from None
    if not answer:
        raise _ResumeCancelled()
    try:
        index = int(answer)
    except ValueError:
        sid = resolve_session_id(answer)
        if sid is None:
            raise _ResumeError(f"no unique session matches {answer!r}.") from None
        return sid
    if not 1 <= index <= len(sessions):
        raise _ResumeError(f"pick a number between 1 and {len(sessions)}.")
    return sessions[index - 1].session_id


def _cancel_on_hangup() -> None:
    """Cancel the running task on SIGTERM or SIGHUP (its terminal closed, say).

    Either signal otherwise ends the process on the spot, skipping the cleanup
    that stops the Julia kernel and the session's Xvfb, which outlives us: an X
    server resets on SIGHUP rather than exiting. Cancelling runs that cleanup.
    """
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None and task is not None:
            with contextlib.suppress(NotImplementedError, RuntimeError):  # Windows
                loop.add_signal_handler(sig, task.cancel)


async def _run_session(
    args: argparse.Namespace,
    config: Any,
    *,
    resume_id: str | None = None,
) -> int:
    _cancel_on_hangup()
    from makker.agent.approval import parse_approval_mode
    from makker.credentials import missing_credential
    from makker.display import can_open_windows
    from makker.julia.threads import resolve_compute_threads
    from makker.models import resolve_model
    from makker.session_host import SessionHost
    from makker.user_config import load_user_config

    ws = workspace_root()
    julia_project = args.julia_project or resolve_julia_project(ws)
    if args.julia_project is not None and not (julia_project / "Project.toml").exists():
        # An explicit project override is used as-is; the user owns it.
        print(f"error: --julia-project {julia_project} has no Project.toml.", file=sys.stderr)
        return 2

    print(f"Workspace:     {ws}", file=sys.stderr)
    if resume_id:
        print(f"Resuming:      {resume_id}", file=sys.stderr)
    if args.julia_project or environments.wanted(listing.project_list(ws, config), ws):
        print(f"Julia project: {julia_project}", file=sys.stderr)
        print(
            f"Julia threads: {resolve_compute_threads(args.threads)} compute + 1 interactive",
            file=sys.stderr,
        )
        _warn_if_plotting_unavailable()

    headless = bool(args.prompt)
    # The model the session will run, as `SessionHost.start` resolves it.
    model = args.model or (recorded_model(session_dir(resume_id)) if resume_id else None)
    model_label = resolve_model(
        model, workspace_model=config.model, user_model=load_user_config().model
    )
    env_var = missing_credential(model_label)
    if headless and env_var is not None:
        print(
            f"error: {model_label} needs {env_var}, which isn't set. "
            "Set it (shell env, .env, or `makker key`) before a "
            "headless `--prompt` run.",
            file=sys.stderr,
        )
        return 1

    # The mode saved in the settings is for a session someone watches.
    saved_mode = None if headless else load_user_config().approval_mode
    mode = args.approval_mode or saved_mode
    if resume_id and not headless:
        mode = resumed_approval(mode, session_dir(resume_id))
    approval_mode = parse_approval_mode(mode)
    host = await SessionHost.start(
        surface="cli" if headless else "tui",
        model=args.model,
        session_id=resume_id,
        resume=bool(resume_id),
        approval_mode=approval_mode,
        julia_project=args.julia_project,
        threads=args.threads,
        add_dirs=resolve_add_dirs(args.add_dir, ws),
        ephemeral_memory=args.ephemeral_memory,
        open_windows=can_open_windows(interactive_session=not headless),
        allow_missing_credential=not headless,
        sysimage=args.sysimage,
        mcp=not args.no_mcp,
        mcp_config=tuple(args.mcp_config or ()),
    )

    try:
        write_last_session(host.session.session_id)
        if host.agent is None:
            # The provider key isn't set, so the host came up without a model.
            # The model selector collects the key (or a local model) and rebuilds.
            print(
                f"note: {host.model} needs {env_var}, which isn't set. "
                "Starting without a model. Open the selector with `/model` "
                "to enter the key or pick a local Ollama model.",
                file=sys.stderr,
            )
        if host.backend is not None:
            from makker.agent.added_dirs import added_dirs

            sources = host.package_sources
            if sources:
                writable = [src.name for src in sources if src.writable]
                summary = f"Packages: {len(sources)} installed (read-only source)"
                if writable:
                    summary += f"; writable dev checkout(s): {', '.join(writable)}"
                print(summary, file=sys.stderr)
            for entry in added_dirs(host.backend):
                print(f"Added folder:  {entry.path}", file=sys.stderr)

        if headless:
            for note in host.mcp_notes:
                print(f"note: {note}", file=sys.stderr)
            return await _headless_turn(host, args.prompt)

        from makker.interfaces.tui import TUIApp

        def build(model_id: str, dirs: Any) -> Any:
            # One rebuild path for every surface: the host carries the
            # checkpointer, session, added folders, and package sources.
            host.reconfigure(model=model_id)
            return host.agent, host.backend

        await TUIApp(
            agent=host.agent,
            session=host.session,
            backend=host.backend,
            model_label=host.model,
            approval_mode=approval_mode,
            warmup_task=host.warmup_task,
            agent_factory=build,
            # The real host, so the TUI sees the composed plugins (and what
            # they call the session) rather than a bare wrapper around the agent.
            host=host,
        ).run_async()
        # Review the whole session once, after the TUI exits (cheaper than
        # per-turn, and the natural "we finished" point).
        await _maybe_review(host.session)
        return 0
    finally:
        jobs = getattr(host.session, "jobs", None)
        kept = jobs.kept() if jobs is not None else []
        await host.aclose()
        if kept:
            names = ", ".join(f"{job.id} ({job.title})" if job.title else job.id for job in kept)
            print(f"Still running: {names}. `makker jobs` lists them.", file=sys.stderr)
        julia, task = getattr(host.session, "julia", None), asyncio.current_task()
        if task and task.cancelling():
            # A signal: whoever sent it wants the process gone, so a build that
            # is still going is ended with it.
            from makker.julia.run import stop_running

            stop_running()
        elif getattr(julia, "preparing", False):
            print(
                "Julia packages are still being compiled for this machine, and are kept "
                "for the next session. Ctrl-C stops that.",
                file=sys.stderr,
            )
            with contextlib.suppress(asyncio.CancelledError):
                await julia.prepared()


def _warn_if_plotting_unavailable() -> None:
    """One-line heads-up at launch when GLMakie has no display here.

    On headless Linux without ``xvfb-run`` (or with it opted out), the native
    plotters can't render and ``plot_julia`` errors at use-time; but simulation,
    eval, and the file tools all still work, so this is a warning, not a failure.
    Surfacing it at launch means the user learns before their first plot, not
    mid-session when a ``plot_reservoir`` call fails.
    """

    from makker.display import (
        plotting_display_available,
        xvfb_opted_out,
    )

    if plotting_display_available():
        return
    hint = (
        "unset MAKKER_NO_XVFB and install xvfb"
        if xvfb_opted_out()
        else "install xvfb (e.g. `sudo apt-get install -y xvfb`)"
    )
    print(
        "warning: no display and xvfb not available, so plotting (GLMakie) is "
        f"unavailable; simulation still works. To enable plots, {hint}. "
        "Run `makker doctor` for details.",
        file=sys.stderr,
    )


async def _headless_turn(host: Any, prompt: str) -> int:
    from makker.session_host import CALL_WAITS

    session = host.session
    session.adopt_title(prompt)
    # Only the answer is printed: a turn that first waits minutes for packages to
    # compile says so, or the terminal sits silent. They are compiled now only
    # behind a session whose plugins bring Julia packages; else at a first call.
    warming = host.warmup_task is not None and not host.warmup_task.done()
    with contextlib.suppress(Exception):
        if warming and (said := session.julia.waits_for()):
            print(f"note: {said.removesuffix(CALL_WAITS)}", file=sys.stderr)
    # Through the host, as every front end's turn: it knows a turn runs, tells
    # the agent of jobs that ended, and does the end-of-turn duties.
    try:
        result = await host.drive_turn(lambda: host.runner.run_prompt(prompt))
    except Exception as exc:
        # As the web UI ends a failed turn: what went wrong, not a traceback
        # (a wrong API key is the common case). The trace has the rest.
        print(f"error: {exc}", file=sys.stderr)
        print(f"\n[session {session.session_id}]", file=sys.stderr)
        return 1
    if result.interrupts:
        print(
            "error: this turn paused for approval, but headless mode can't prompt for it yet.\n"
            "       Re-run with `--approval-mode auto` to let the agent run tools without "
            "approval,\n"
            "       or start the web UI (`makker`) or the terminal UI (`makker tui`)\n"
            "       to approve steps as they come up.",
            file=sys.stderr,
        )
        print(f"\n[session {session.session_id}]", file=sys.stderr)
        return 3

    _print_final_message(result.messages)
    await _maybe_review(session)
    print(f"\n[session {session.session_id}]", file=sys.stderr)
    return 0


async def _maybe_review(session: Any) -> None:
    """Run the session reviewer when review mode is on (best-effort, dev-only)."""
    from makker.review import maybe_review_session, review_enabled

    if not review_enabled():
        return
    print("Reviewing the session…", file=sys.stderr)
    report = await maybe_review_session(session)
    if report is None:
        return
    n = len(report.findings)
    print(
        f"Review: {n} finding{'s' if n != 1 else ''}; see `makker review`.",
        file=sys.stderr,
    )


def _print_final_message(messages: list[Any]) -> None:
    from makker.agent.turns import ended_without_reply, final_assistant_text
    from makker.trace.schema import NO_REPLY_NOTE

    text = final_assistant_text(messages)
    if text:
        print(text)
    elif ended_without_reply(messages):
        print(NO_REPLY_NOTE, file=sys.stderr)
