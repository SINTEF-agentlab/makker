"""``makker mcp serve``: serve this folder's session to an MCP client over stdin/stdout.

The client starts this command itself, from an entry in its MCP configuration;
see docs/mcp.md. ``makker.__main__``
dispatches here before the CLI's commands load, because they import LangChain
and a client gives a server seconds to answer.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _seconds(text: str) -> float:
    value = float(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be more than 0")
    return value


def build_parser() -> argparse.ArgumentParser:
    from makker.interfaces.cli._helpers import (
        add_julia_flags,
        add_plugin_flags,
        add_workspace_flags,
    )
    from makker.interfaces.mcp.runtime import DEFAULT_WAIT

    parser = argparse.ArgumentParser(
        prog="makker mcp serve",
        description=(
            "Serve this folder's Makker session to another agent over the Model "
            "Context Protocol, on stdin/stdout. An MCP client starts it; it is not "
            "run by hand."
        ),
    )
    add_plugin_flags(parser)
    parser.add_argument(
        "--max-wait",
        type=_seconds,
        default=DEFAULT_WAIT,
        metavar="SECONDS",
        help=(
            "How long a call may run before it answers 'still running' "
            f"(default {DEFAULT_WAIT:.0f}). Keep it under your client's tool time limit."
        ),
    )
    add_workspace_flags(parser)
    add_julia_flags(parser)
    return parser


def _plugin_roots() -> list[Path]:
    """The folder of the plugin that named this server, as its client says it."""
    roots = (os.environ.get(name) for name in ("PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT"))
    return [Path(root).resolve() for root in roots if root]


def _a_plugins_own(folder: Path) -> bool:
    """Whether ``folder`` is the plugin's that named this server: some clients
    start a plugin's server there, not in the folder their user works in. A
    client that says so sets ``PLUGIN_ROOT``; for one that does not, a folder
    with a plugin's manifest whose own server list starts Makker is one too."""
    return folder in _plugin_roots() or _names_this_server(folder)


def _names_this_server(folder: Path) -> bool:
    """Whether ``folder`` is a plugin (a ``plugin.json`` with a name) whose server
    list starts Makker. A project whose ``.mcp.json`` starts Makker, with no
    plugin manifest, is where its user works."""
    import json

    from makker.mcp_servers import PROJECT_FILE, read_servers, serves_makker
    from makker.plugins.folder import CLAUDE_MANIFEST, STANDARD_MANIFEST, STANDARD_SERVERS
    from makker.settings_files import SettingsFileError

    def named(manifest: Path) -> bool:
        try:
            data = json.loads((folder / manifest).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and bool(data.get("name"))

    if not (named(CLAUDE_MANIFEST) or named(STANDARD_MANIFEST)):
        return False
    for listed in (PROJECT_FILE, STANDARD_SERVERS):
        try:
            servers = read_servers(folder / listed)
        except SettingsFileError:
            continue
        if any(serves_makker(config) for config in servers.values()):
            return True
    return False


def _named_plugin() -> str | None:
    """The plugin that named this server, where Makker has one of that name:
    the client's user installed it to work with it. Makker's own plugin for
    other agents is none."""
    from makker.plugins import finding
    from makker.plugins import folder as plugin_folder

    for root in _plugin_roots():
        try:
            name = plugin_folder.read_folder(root).name
        except plugin_folder.PluginError:
            continue
        if name in finding.available():
            return name
    return None


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)

    from makker.settings_files import SettingsFileError

    try:
        return _serve(args)
    except SettingsFileError as exc:
        # As the other commands say it: the client shows its user what a
        # server that did not start wrote here.
        print(f"error: {exc}.", file=sys.stderr)
        return 2


def _serve(args: argparse.Namespace) -> int:
    import anyio

    from makker.interfaces.cli._helpers import apply_workspace_flags, named_plugins
    from makker.interfaces.mcp.runtime import Launch
    from makker.interfaces.mcp.server import serve_stdio
    from makker.paths import workspace_root

    apply_workspace_flags(args)
    launch = Launch(
        workspace=workspace_root(),
        unplaced=args.workspace is None and _a_plugins_own(workspace_root()),
        plugins=tuple(named_plugins(args)),
        plugin=_named_plugin(),
        julia_project=args.julia_project,
        threads=args.threads,
        sysimage=args.sysimage,
        wait=args.max_wait,
    )
    anyio.run(serve_stdio, launch)
    return 0
