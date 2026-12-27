"""CLI helpers shared across subcommands."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from makker.paths import set_state_home, set_workspace_root, workspace_root
from makker.plugins import environments, listing


def add_session_flags(parser: argparse.ArgumentParser) -> None:
    """Add the per-session config flags common to every interface.

    These select the model, Julia project/threads, extra readable folders, and
    throwaway memory. They mean the same thing whether a session is launched by
    ``run``/``tui`` (one session) or ``web`` (the default for the server's
    sessions), so they live here once rather than being duplicated per command.
    The plugin, resume/continue, and approval flags are command-specific and
    stay with their parsers.
    """
    from makker.models import DEFAULT_MODEL, MODEL_ENV_VAR

    parser.add_argument(
        "--model",
        default=None,
        help=(
            "LLM identifier (provider:model). Precedence: --model > workspace config "
            f"> user config > ${MODEL_ENV_VAR} > {DEFAULT_MODEL}."
        ),
    )
    parser.add_argument(
        "--add-dir",
        type=Path,
        action="append",
        default=None,
        metavar="DIR",
        dest="add_dir",
        help=(
            "Add an extra folder so the agent can read and edit it, alongside the "
            "workspace. Repeatable. Also available at runtime via /add-dir."
        ),
    )
    parser.add_argument(
        "--ephemeral-memory",
        action="store_true",
        help=(
            "Use a throwaway memory directory: nothing is persisted to workspace memory on disk."
        ),
    )
    parser.add_argument(
        "--mcp-config",
        type=Path,
        action="append",
        default=None,
        metavar="FILE",
        dest="mcp_config",
        help=(
            "Also start the MCP servers in FILE (JSON with mcpServers) for this launch. "
            "Repeatable; a later file wins for a server of the same name."
        ),
    )
    parser.add_argument(
        "--no-mcp", action="store_true", help="Start none of your MCP servers for this launch."
    )
    add_julia_flags(parser)


def add_julia_flags(parser: argparse.ArgumentParser) -> None:
    """Add the flags that set up a session's Julia: its project, threads and image."""
    from makker.julia.threads import THREADS_ENV_VAR

    parser.add_argument(
        "--julia-project",
        type=Path,
        default=None,
        help="Override the resolved workspace Julia project.",
    )
    parser.add_argument(
        "--threads",
        default=None,
        metavar="N",
        help=(
            "Julia compute threads: an integer, or 'auto' for all logical cores. "
            f"Precedence: --threads > ${THREADS_ENV_VAR} > the settings > default "
            "(physical cores minus one). The kernel adds two interactive threads on top."
        ),
    )
    add_sysimage_flags(parser)


def add_sysimage_flags(parser: argparse.ArgumentParser) -> None:
    """Add the ``--sysimage``/``--no-sysimage`` pair for one launch.

    Both default to ``None`` (not "off"), so the folder's ``[julia] sysimage``
    setting decides unless a flag is given. ``--no-sysimage`` is the escape
    hatch a refusal points at, so it has to be able to override a folder that
    turned the image on.
    """
    from makker.sysimage import SYSIMAGE_ENV_VAR

    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--sysimage",
        dest="sysimage",
        action="store_true",
        default=None,
        help=(
            "Start from this folder's Julia system image; Julia starts without it, "
            "and says why, when it is missing or out of date. Precedence: this flag > the folder's "
            f"[julia] sysimage > ${SYSIMAGE_ENV_VAR} > off."
        ),
    )
    group.add_argument(
        "--no-sysimage",
        dest="sysimage",
        action="store_false",
        default=None,
        help="Ignore the system image for this run and load packages normally.",
    )


def resolve_add_dirs(raw_dirs: Any, ws: Path) -> list[Path]:
    """Resolve ``--add-dir`` paths, warning on (and skipping) bad ones.

    One unreadable folder shouldn't abort startup, so invalid entries are
    reported and dropped; the session launches with whatever resolved cleanly.
    """
    from makker.agent.added_dirs import AddDirError, resolve_dir

    resolved: list[Path] = []
    for raw in raw_dirs or ():
        try:
            path = resolve_dir(raw, workspace=ws)
        except AddDirError as exc:
            print(f"warning: --add-dir {raw}: {exc}", file=sys.stderr)
            continue
        if path not in resolved:
            resolved.append(path)
    return resolved


def add_workspace_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Workspace directory (default: current working directory).",
    )
    parser.add_argument(
        "--state-home",
        type=Path,
        default=None,
        help=(
            "State home directory for sessions and traces. "
            "Default: $XDG_DATA_HOME/makker or ~/.local/share/makker."
        ),
    )


def apply_workspace_flags(args: argparse.Namespace) -> None:
    set_workspace_root(args.workspace)
    set_state_home(args.state_home)
    # State home is set, so the global .env (at its root) can be loaded now.
    from makker.credentials import load_user_credentials

    load_user_credentials()


# What `--plugin` means, said the same on every command that takes it.
PLUGIN_HELP = (
    "A plugin to put on the project's list, as `makker plugins add` does (e.g. "
    "jutuldarcy). Repeat it for more; `makker plugins` lists them."
)


def add_plugin_flags(parser: argparse.ArgumentParser, help: str = PLUGIN_HELP) -> None:
    """``--plugin NAME``, repeatable, into ``args.plugins``; ``--sim`` is its
    earlier name, kept working."""
    parser.add_argument(
        "--plugin", action="append", dest="plugins", default=None, metavar="NAME", help=help
    )
    parser.add_argument("--sim", action="append", dest="plugins", help=argparse.SUPPRESS)


def typed_plugin(typed: str, workspace: Path) -> str:
    """A plugin as it was typed on a command line. A folder is named from the
    shell's folder, not the workspace's, so it is given by its full path. A
    name that can be used in the project stays a name, also beside a folder
    called the same."""
    from makker.plugins.finding import available, is_path

    if is_path(typed) or (Path(typed).is_dir() and typed not in available(workspace)):
        return str(Path(typed).expanduser().resolve())
    return typed


def named_plugins(args: argparse.Namespace) -> list[str]:
    """The plugins ``--plugin`` named, each once, in order."""
    named = getattr(args, "plugins", None) or ()
    return list(dict.fromkeys(typed_plugin(n, workspace_root()) for n in named))


def put_named_plugins(args: argparse.Namespace, ws: Path) -> bool:
    """Put the plugins ``--plugin`` named on the project's list. ``False``,
    said on stderr, where one names nothing."""
    from makker.plugins.folder import PluginError

    try:
        listing.put_on(ws, named_plugins(args))
    except PluginError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return False
    return True


def not_a_project(ws: Path) -> str | None:
    """Why no session starts in ``ws``, or ``None`` when one does.

    Any folder starts a session, with or without a config. The home folder and
    the root of a drive are the exception: a terminal opens there, and a session
    there would have every file of the user as its workspace. One that was made
    a project on purpose (it has a config) is used like any other.
    """
    from makker.workspace import workspace_config_path

    folder = ws.resolve()
    if folder not in (Path.home().resolve(), Path(folder.anchor)):
        return None
    if workspace_config_path(folder).exists():
        return None
    where = "your home folder" if folder == Path.home().resolve() else f"{folder}"
    return (
        f"Makker works in a project folder, and {where} is not used as one. Start it "
        "in a folder of its own, or name one with `--workspace <folder>`."
    )


def env_plugins(ws: Path, entries: Sequence[str] | None = None) -> list:
    """The plugins whose Julia packages the environment of the project in
    ``ws`` is made with: the installed ones and those its list names
    (``entries``, else the project's)."""
    from makker.plugins.base import discover_plugins

    if entries is None:
        entries = listing.project_list(ws)
    return environments.of_project(entries, ws, discover_plugins())
