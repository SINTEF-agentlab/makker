"""``makker`` (or ``makker web``): run the HTTP + WebSocket server.

Front ends talk to this server to drive sessions; the wire contract is in
docs/server-interface.md. The web stack (FastAPI + uvicorn) ships in the core
install, so there is nothing extra to add.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from makker import __version__
from makker.interfaces.cli._helpers import (
    add_plugin_flags,
    add_session_flags,
    add_workspace_flags,
    named_plugins,
    put_named_plugins,
)

# How Makker exits under --until-stdin-closes when it is to be started again, on a new
# version. Its standard error stays open until the update is over.
RESTART_EXIT = 75
# The longest a server goes on once its standard input has closed.
_STOP_SECONDS = 30


def _origin(value: str) -> str:
    from makker.interfaces.server.access import normalize_origin

    try:
        return normalize_origin(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _can_open_browser() -> bool:
    """Whether a browser opened from here would land in front of the user: Makker
    was started from a terminal (not by a program that shows the UI itself), on
    this computer (not over SSH), with a desktop to show it on (a Linux box
    without one would get a text browser in the terminal), and opening is not
    turned off (``MAKKER_NO_OPEN``)."""
    from makker.display import has_display

    return (
        not os.environ.get("MAKKER_NO_OPEN")
        and sys.stdin.isatty()
        and sys.stderr.isatty()
        and not (os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"))
        and has_display()
    )


def _stop_with_stdin(stop: Callable[[], None]) -> None:
    """Call ``stop`` once standard input closes, which it also does when the
    program at its other end dies.

    The pipe is taken away from file descriptor 0 first, so that no command or
    REPL started from here waits on it.
    """
    pipe = os.dup(0)
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)

    def wait() -> None:
        with contextlib.suppress(OSError):
            while os.read(pipe, 1024):
                pass
        stop()
        # Nobody is left to press Ctrl+C at one that hangs: the sessions have closed
        # long before this, and what remains is a slow answer from the network.
        time.sleep(_STOP_SECONDS)
        os._exit(1)

    threading.Thread(target=wait, name="stdin", daemon=True).start()


def _prepare_julia() -> threading.Thread:
    """Compile Julia's base packages behind the window where that is not done, as
    `makker setup` does ahead. A session that needs them meanwhile waits for these,
    and one that comes after a failure tries again and says what is wrong."""

    def prepare() -> None:
        from makker.julia import prepared
        from makker.julia.requirements import julia_on_machine

        if not julia_on_machine() or prepared.ready():
            return
        print("Preparing Julia's base packages.", file=sys.stderr)
        try:
            prepared.prepare_base(quiet=True)
            print("Julia's base packages are prepared.", file=sys.stderr)
        except Exception as exc:
            print(f"Julia's base packages are not prepared: {exc}", file=sys.stderr)

    thread = threading.Thread(target=prepare, name="prepare-julia", daemon=True)
    thread.start()
    return thread


def _open_when_serving(server: Any, url: str) -> None:
    """Open ``url`` in the default browser once ``server`` takes connections, so
    the page loads straight away instead of failing to connect."""
    import webbrowser

    def wait() -> None:
        while not server.should_exit:
            if server.started:
                webbrowser.open(url)
                return
            time.sleep(0.1)

    threading.Thread(target=wait, name="open-browser", daemon=True).start()


def build_parser(prog: str = "makker web") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Run the Makker web UI (HTTP + WebSocket server + browser app). "
            "`makker` and `makker web` are the same command and take the same "
            "options."
        ),
    )

    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Address to bind (default 127.0.0.1, localhost only).",
    )
    parser.add_argument("--port", type=int, default=8742, help="Port to bind (default 8742).")
    parser.add_argument(
        "--allowed-origin",
        action="append",
        default=[],
        type=_origin,
        metavar="ORIGIN",
        help=(
            "Let pages from this origin (e.g. https://app.example.org) use the server too. "
            "Only its own pages may by default. Repeat for more."
        ),
    )
    parser.add_argument(
        "--base-path",
        default="",
        help=(
            "Public URL prefix the browser sees this server under (e.g. /restricted when "
            "an SSO wrapper reverse-proxies the UI). Empty means the server is at /. "
            "API routes still bind at /; generated browser URLs and Bonito proxy_url "
            "include the prefix."
        ),
    )
    add_plugin_flags(parser)
    parser.add_argument(
        "--approval-mode",
        choices=["ask", "workspace", "auto"],
        default=None,
        help=(
            "Default human-in-the-loop policy for new sessions: ask (default) prompts "
            "before shell and file edits; workspace auto-allows write_file/edit_file; "
            "auto allows all side-effecting tools. Change it per session in the UI "
            "with /approval-mode."
        ),
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Don't open the UI in a browser at start; just print its link.",
    )
    parser.add_argument(
        "--until-stdin-closes",
        action="store_true",
        help=(
            "Stop when standard input closes: for an application that starts Makker and "
            "shows the UI itself, as the desktop app does. After an update Makker exits "
            f"with code {RESTART_EXIT}, for that application to start it again."
        ),
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help=(
            "Start Makker so that it runs on by itself, or find the one that does, and print "
            "its port and token: what the desktop app runs on another machine, over SSH. It "
            "ends when nobody has used it for 16 hours and nothing runs."
        ),
    )
    parser.add_argument(
        "--stop", action="store_true", help="Stop the Makker that runs in the background."
    )
    parser.add_argument("--until-idle", action="store_true", help=argparse.SUPPRESS)
    # The same per-session knobs the TUI/run take; here they set the default for
    # every session this server creates (each is one folder bound to one env).
    add_session_flags(parser)
    add_workspace_flags(parser)
    return parser


def _background(args: argparse.Namespace) -> int:
    from makker.interfaces.server import background

    if os.name == "nt":
        print("error: Makker runs in the background on Linux and macOS only.", file=sys.stderr)
        return 2
    try:
        if args.stop:
            print("Stopped." if background.stop() else "No Makker runs in the background.")
        else:
            print(json.dumps(background.find_or_start(args.port)), flush=True)
    except (OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def run(args: argparse.Namespace) -> int:
    if args.background or args.stop:
        return _background(args)
    try:
        import uvicorn
    except ModuleNotFoundError:
        # uvicorn ships in the core install, so this only fires on a broken
        # environment; reinstalling restores the web stack.
        print(
            "error: the web stack (uvicorn/fastapi) is missing from this install. "
            "Reinstall Makker, or run `uv sync` from a checkout.",
            file=sys.stderr,
        )
        return 1

    from makker.interfaces.cli._helpers import apply_workspace_flags

    apply_workspace_flags(args)  # bind the server to its --workspace folder (or the cwd)

    from makker.interfaces.cli._helpers import not_a_project
    from makker.paths import workspace_root

    refusal = not_a_project(workspace_root())
    if refusal is not None and args.workspace is not None:
        print(f"error: {refusal}", file=sys.stderr)
        return 2
    # Started in the home folder: no project of its own. The window lists the
    # projects, and a session starts in one that is opened there.
    no_project = refusal is not None
    from makker.plugins import listing

    if named_plugins(args) and no_project:
        print(
            "note: --plugin is left out: the home folder is no project. A project's "
            "plugins are added in the window once it is open.",
            file=sys.stderr,
        )
    elif named_plugins(args) and not put_named_plugins(args, workspace_root()):
        return 2

    from makker.interfaces.cli._helpers import resolve_add_dirs
    from makker.interfaces.server.app import create_app, ui_note
    from makker.paths import workspace_root
    from makker.workspace import load_workspace_config

    ws = workspace_root()
    config = load_workspace_config(ws)
    plugins = "" if no_project else ", ".join(listing.project_list(ws, config))
    # Defaults for every session this server creates (same precedence as the
    # TUI/run: flag, then the folder's saved config). The UI can still change the
    # model and approval policy per session; the rest are fixed to the folder. The
    # approval policy is never the folder's: it comes from the flag or the UI.
    approval_mode = args.approval_mode
    model = args.model or config.model
    add_dirs = resolve_add_dirs(args.add_dir, ws)

    from makker.interfaces.server.access import is_loopback_host
    from makker.interfaces.server.updates import RESTARTED_ENV_VAR, Updater, restart_server

    restarted = os.environ.pop(RESTARTED_ENV_VAR, None) is not None
    if restarted:
        # Restarted by an update from the browser, which is waiting for this server:
        # start, and let the page report anything the update left to fix.
        print("Restarted after updating.", file=sys.stderr)
    else:
        from makker.update_check import notify_at_launch

        notify_at_launch()

    from makker.interfaces.server.access import server_token
    from makker.interfaces.server.urls import normalize_base_path

    token = server_token()
    if no_project:
        print("No project in this folder: open one in the window.", file=sys.stderr)
    print(
        f"makker {__version__.split('+')[0]} server on http://{args.host}:{args.port} "
        f"(plugins: {plugins or 'none'}"
        + (f", model: {model}" if model else "")
        + (f", approval: {approval_mode}" if approval_mode else "")
        + (f", +{len(add_dirs)} dir(s)" if add_dirs else "")
        + (", ephemeral memory" if args.ephemeral_memory else "")
        + ")",
        file=sys.stderr,
    )
    host = f"[{args.host}]" if ":" in args.host else args.host
    url = f"http://{host}:{args.port}/?token={token}"
    if args.base_path:
        link = f"{normalize_base_path(args.base_path)}/?token={token} at your proxy's address"
    else:
        link = url
    # Who else has started it has the token, and may keep a log.
    if not (args.until_stdin_closes or args.until_idle):
        print(f"Open {link}", file=sys.stderr)
    if note := ui_note():
        print(f"note: {note}", file=sys.stderr)
    # Serving this computer only: no reverse proxy in front (that would set
    # --base-path), and bound to a loopback address.
    local = is_loopback_host(args.host) and not args.base_path
    updater = Updater(ws, local=local, owned=args.until_stdin_closes)
    if restarted:
        updater.report_last_update()
    app = create_app(
        default_approval_mode=approval_mode,
        default_model=args.model,
        julia_project=args.julia_project,
        threads=args.threads,
        add_dirs=add_dirs,
        ephemeral_memory=args.ephemeral_memory,
        sysimage=args.sysimage,
        mcp=not args.no_mcp,
        mcp_config=args.mcp_config or (),
        base_path=args.base_path,
        updater=updater,
        local_only=local,
        allowed_origins=args.allowed_origin,
        token=token,
        restarted=restarted,
    )
    if args.until_idle:
        from makker.interfaces.server.background import UntilIdle

        manager = app.state.manager
        app = UntilIdle(app, manager.any_busy, lambda: setattr(server, "should_exit", True))
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=args.host,
            port=args.port,
            timeout_graceful_shutdown=5,
            access_log=not args.until_idle,  # it has the page's address, with the token
        )
    )
    updater.bind_server(lambda: setattr(server, "should_exit", True))
    if args.until_stdin_closes:
        _stop_with_stdin(lambda: setattr(server, "should_exit", True))
    if args.until_stdin_closes or args.until_idle:
        _prepare_julia()
    # A restart after an update keeps the page that is already open.
    elif local and not restarted and not args.no_browser and _can_open_browser():
        _open_when_serving(server, url)
    if hasattr(signal, "SIGHUP"):
        # A closed terminal shuts down like SIGTERM (which uvicorn handles), so
        # every session's kernel and Xvfb are stopped rather than left running.
        signal.signal(signal.SIGHUP, lambda *_: setattr(server, "should_exit", True))
    try:
        server.run()
    except KeyboardInterrupt:
        # Ctrl+C: uvicorn re-raises it once it has shut down. Stop here, as
        # uvicorn.run does, without a traceback or a restart; the clean exit also
        # lets the window an update opened for this server close.
        return 0
    if not server.started:  # the port was taken, say; uvicorn said why
        return 1
    if updater.owned and (updater.restart_requested or updater.handed_off):
        return RESTART_EXIT
    if updater.restart_requested:
        restart_server()
    if updater.handed_off:
        print(
            "Makker is updating in a separate window, and runs there after.",
            file=sys.stderr,
        )
    return 0
