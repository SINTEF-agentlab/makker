"""``makker plugins`` subcommand: what a project works with."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from makker.interfaces.cli._helpers import add_workspace_flags
from makker.paths import workspace_root
from makker.plugins import folder as plugin_folder
from makker.workspace import load_workspace_config, write_workspace_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="makker plugins",
        description=(
            "List this project's plugins and what each needs, or change them. An "
            "plugin is a simulator Makker ships, or a folder: one with an "
            f"{plugin_folder.MANIFEST}, or an agent plugin (skills/, .mcp.json) as it is."
        ),
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=("list", "add", "remove", "set"),
        default="list",
        help=(
            "list (default). add <name or folder>: use it in this project. "
            "remove <name or folder>. set <program> <path>: where a program an "
            "plugin needs is on this machine."
        ),
    )
    parser.add_argument("target", nargs="?", help="A plugin's name or folder, or a program.")
    parser.add_argument("value", nargs="?", help="For set: the program's path.")
    add_workspace_flags(parser)
    return parser


def _entry(target: str) -> str:
    """How a folder is written in the config: by its full path, home shortened."""
    if not plugin_folder.is_path(target) and not Path(target).is_dir():
        return target
    path = Path(target).expanduser().resolve()
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def _list(workspace: Path) -> int:
    from makker.simulators import registry

    config = load_workspace_config(workspace)
    simulators = set(registry.names())
    loaded = plugin_folder.load(config.plugins, workspace, skip=sorted(simulators))
    for entry in config.plugins:
        if entry in simulators:
            print(f"{entry}  {registry.get(entry).display_name}  [simulator]")
    for folder in loaded.folders:
        print(f"{folder.name}  {folder.description or folder.label}  [{folder.origin}]")
        for need in plugin_folder.requirements(
            folder, workspace, config.executables, julia=config.simulator is not None
        ):
            print(f"    {need.line()}")
        for name in folder.servers:
            print(f"    MCP server {name}")
        if folder.unused:
            print(f"    not used by Makker: {', '.join(folder.unused)}")
    for problem in loaded.problems:
        print(f"problem: {problem}")
    if not config.plugins:
        print("This project has no plugins yet.")
    used = {folder.name for folder in loaded.folders} | set(config.plugins)
    more = sorted((set(plugin_folder.available(workspace)) | simulators) - used)
    if more:
        print(f"\nCan be added: {', '.join(more)}")
    return 0


def run(args: argparse.Namespace) -> int:
    workspace = workspace_root()
    if args.action == "list":
        return _list(workspace)
    if not args.target:
        print(f"error: `makker plugins {args.action}` needs a name.")
        return 2
    config = load_workspace_config(workspace)
    if args.action == "set":
        if not args.value:
            print("error: `makker plugins set <program> <path>` needs the path.")
            return 2
        path = Path(args.value).expanduser().resolve()
        if not path.is_file():
            print(f"error: there is no file {path}.")
            return 2
        programs = {**config.executables, args.target: str(path)}
        write_workspace_config(replace(config, executables=programs), workspace=workspace)
        print(f"{args.target}: {path}")
        return 0
    entry = _entry(args.target)
    if args.action == "remove":
        kept = tuple(e for e in config.plugins if e not in (entry, args.target))
        if kept == config.plugins:
            print(f"error: `{args.target}` is not among this project's plugins.")
            return 2
        simulator = config.simulator if config.simulator in kept else None
        new = replace(config, plugins=kept, simulator=simulator)
        write_workspace_config(new, workspace=workspace)
        print(f"Removed {args.target}.")
        return 0
    from makker.simulators import registry

    if entry in config.plugins:
        print(f"{args.target} is already one of this project's plugins.")
        return 0
    if entry in registry.names():
        new = (
            replace(config, plugins=(*config.plugins, entry))
            if config.simulator
            else config.with_simulator(entry)
        )
        write_workspace_config(new, workspace=workspace)
        print(f"Added {entry}.")
        return 0
    try:
        folder = plugin_folder.find(entry, workspace)
    except plugin_folder.PluginError as exc:
        print(f"error: {exc}.")
        return 2
    write_workspace_config(replace(config, plugins=(*config.plugins, entry)), workspace=workspace)
    # Adding it is the user's yes to what the folder starts.
    from makker.mcp_servers import trust_server

    for server in plugin_folder.server_entries(folder, workspace):
        if not server.trusted:
            trust_server(workspace, server)
    print(f"Added {folder.name}" + (f": {folder.description}" if folder.description else "."))
    for need in plugin_folder.requirements(
        folder, workspace, config.executables, julia=config.simulator is not None
    ):
        print(f"    {need.line()}")
    return 0
