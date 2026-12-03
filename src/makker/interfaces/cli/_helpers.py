"""CLI helpers shared across subcommands."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from makker.paths import set_state_home, set_workspace_root
from makker.simulators import registry


def add_session_flags(parser: argparse.ArgumentParser) -> None:
    """Add the per-session config flags common to every interface.

    These select the model, Julia project/threads, extra readable folders, and
    throwaway memory. They mean the same thing whether a session is launched by
    ``run``/``tui`` (one session) or ``web`` (the default for the server's
    sessions), so they live here once rather than being duplicated per command.
    The simulator, resume/continue, and approval flags are command-specific and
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
            f"Precedence: --threads > ${THREADS_ENV_VAR} > default (physical cores "
            "minus one). The kernel adds one interactive thread on top."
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
            "Start from this folder's Julia system image, refusing to start if it "
            "is missing or out of date. Precedence: this flag > the folder's "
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


def known_packages_map() -> dict[str, str]:
    return {registry.get(name).primary_package: name for name in registry.names()}


def folder_simulator(name: str | None, ws: Path) -> str | None:
    """The simulator for folder ``ws``: ``name`` if one is asked for, else the
    folder's saved choice, else the one whose package its ``Project.toml`` uses."""
    from makker.workspace import auto_detect_simulator, load_workspace_config

    return (
        name
        or load_workspace_config(ws).simulator
        or auto_detect_simulator(known_packages_map(), ws)
    )


def works_without_simulator(ws: Path) -> bool:
    """Whether folder ``ws`` gives a session something to work with when it names
    no simulator: a plugin, or the Python REPL turned on."""
    from makker.workspace import load_workspace_config

    config = load_workspace_config(ws)
    return bool(config.plugins) or config.python is True


def not_set_up() -> str:
    """What a folder with neither a simulator nor anything else is told."""
    return (
        "this folder is not set up. Run `makker init --sim <name>` for a simulator "
        f"(known: {', '.join(registry.names())}), `makker plugins add <name>` for "
        "another tool, or `makker init --python` for Python alone."
    )


def remember_simulator(name: str, ws: Path) -> None:
    """Save ``name`` as folder ``ws``'s simulator, so a later launch there needs no flag."""
    import contextlib

    from makker.workspace import load_workspace_config, write_workspace_config

    config = load_workspace_config(ws)
    if config.simulator != name:
        with contextlib.suppress(OSError):
            write_workspace_config(config.with_simulator(name), workspace=ws)


def env_versions_ok(adapter: Any, ws: Path, julia_project: Path | None, sim: str) -> bool:
    """Refuse an outdated workspace env, offering to update it from a terminal.

    An env passed with ``--julia-project`` is the user's and is not checked. When
    the launch is interactive the user can update it in place and carry on;
    otherwise the error names the commands to run. An env newer than this install
    was made for runs, with a note.
    """
    if julia_project is not None:
        return True
    from makker.interfaces.cli.upgrade import _ask, decide_sysimage, upgrade_workspace
    from makker.simulators.env_setup import (
        EnvSetupError,
        check_env_versions,
        newer_simulator_note,
    )
    from makker.workspace import resolve_julia_project

    project = resolve_julia_project(ws)
    try:
        check_env_versions(adapter, ws, project, sim)
        note = newer_simulator_note(adapter, ws, project)
        if note:
            print(f"note: {note}", file=sys.stderr)
        return True
    except EnvSetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return False
    if not _ask("Update it now? This takes several minutes. [Y/n] "):
        return False
    rebuild_image = decide_sysimage(ws, interactive=True)
    return upgrade_workspace(adapter, ws, project, sim, sysimage=rebuild_image)
