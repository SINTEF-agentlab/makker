"""``makker plugins`` subcommand: what a project works with."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from makker.interfaces.cli._helpers import add_workspace_flags, typed_plugin
from makker.julia.requirements import julia_on_machine
from makker.paths import workspace_root
from makker.plugins import folder as plugin_folder
from makker.plugins import listing
from makker.workspace import agree_to_checkout, load_workspace_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="makker plugins",
        description=(
            "List this project's plugins and what each needs, or change them. A "
            "plugin is a folder: one Makker ships (a simulator with its guides, say), "
            f"one of your own with a {plugin_folder.MANIFEST}, or an agent plugin "
            "(skills/, .mcp.json) as it is."
        ),
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=("list", "add", "remove", "trust", "set", "unset"),
        default="list",
        help=(
            "list (default). add <name or folder>: use it in this project. "
            "remove <name or folder>. trust <name or folder>: agree to what a "
            "plugin that came with the project starts and installs. set "
            "<program> <path>: where a program a plugin needs is on this machine. "
            "unset <program>: find it on PATH again."
        ),
    )
    parser.add_argument("target", nargs="?", help="A plugin's name or folder, or a program.")
    parser.add_argument("value", nargs="?", help="For set: the program's path.")
    add_workspace_flags(parser)
    return parser


def _list(workspace: Path) -> int:
    config = load_workspace_config(workspace)
    entries = listing.project_list(workspace, config)
    loaded = plugin_folder.load(entries, workspace)
    julia = julia_on_machine()
    brought = {
        name: folder.name
        for folder in loaded.folders
        for name in folder.brings
        if name not in entries
    }
    for folder in loaded.folders:
        origin = folder.origin
        if folder.name in brought:
            origin += f", with {brought[folder.name]}"
        print(f"{folder.name}  {folder.description or folder.label}  [{origin}]")
        for need in plugin_folder.requirements(folder, workspace, config.executables, julia=julia):
            print(f"    {need.line()}")
        for server in plugin_folder.server_entries(folder, workspace):
            held = (
                ""
                if server.trusted
                else f" (started once the user agrees: `makker plugins trust {folder.name}`)"
            )
            print(f"    MCP server {server.name}{held}")
        if folder.unused:
            print(f"    not used by Makker: {', '.join(folder.unused)}")
    for problem in loaded.problems:
        print(f"problem: {problem}")
    if not entries:
        print("This project has no plugins yet.")
    used = {folder.name for folder in loaded.folders} | set(entries)
    more = sorted(set(plugin_folder.available(workspace)) - used)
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
    if args.action == "unset":
        from makker.user_config import load_user_config, write_user_config

        user = load_user_config()
        if args.target in user.executables:
            rest = {k: v for k, v in user.executables.items() if k != args.target}
            write_user_config(replace(user, executables=rest))
            print(f"Forgot the path of {args.target}.")
        else:
            print(f"No path is set for {args.target}.")
        if args.target in config.executables:
            print(f"This project's own setting still applies: {config.executables[args.target]}")
        return 0
    if args.action == "set":
        if not args.value:
            print("error: `makker plugins set <program> <path>` needs the path.")
            return 2
        path = Path(args.value).expanduser().resolve()
        if not path.is_file():
            print(f"error: there is no file {path}.")
            return 2
        # Where a program is belongs to the machine: every project finds it.
        from makker.user_config import load_user_config, write_user_config

        user = load_user_config()
        write_user_config(replace(user, executables={**user.executables, args.target: str(path)}))
        print(f"{args.target}: {path}")
        if args.target in config.executables:
            print(f"This project's own setting wins here: {config.executables[args.target]}")
        # Kept either way (a plugin may come later), but a misspelt name is said.
        listed = plugin_folder.load(listing.project_list(workspace, config), workspace).folders
        folders = (*plugin_folder.available(workspace).values(), *listed)
        if args.target not in {program.name for item in folders for program in item.executables}:
            print(f"No plugin here runs a program named `{args.target}`.")
        return 0
    # What the project's sessions start with: its list, or the plugin its own Julia
    # project uses.
    listed = listing.project_list(workspace, config)
    target = typed_plugin(args.target, workspace)
    if args.action == "remove":
        try:
            kept = listing.without_plugin(listed, target, workspace)
        except plugin_folder.PluginError as exc:
            print(f"error: {exc}.")
            return 2
        listing.save_project(workspace, kept)
        print(f"Removed {args.target}.")
        return 0
    if args.action == "trust":
        # One of the list, or one that a plugin of the list brings along.
        entry = listing.entry_of(listed, target, workspace)
        loaded = plugin_folder.load(listed, workspace).folders
        folder = next((item for item in loaded if item.name == args.target), None)
        if entry is None and folder is None:
            print(f"error: `{args.target}` is not among this project's plugins.")
            return 2
        try:
            folder = folder or plugin_folder.find(entry, workspace)
        except plugin_folder.PluginError as exc:
            print(f"error: {exc}.")
            return 2
        listing.agree(workspace, folder)
        # And to the checkout of its package the project's config names, where
        # it is: adding the plugin does not agree to that.
        agree_to_checkout(workspace, folder.name)
        print(f"Agreed to what {args.target} brings.")
        return 0
    entry = listing.entry_for(target, workspace)
    if entry in listed:
        print(f"{args.target} is already one of this project's plugins.")
        return 0
    try:
        # Adding it is the user's yes to what the folder starts.
        listing.put_on(workspace, [target])
    except plugin_folder.PluginError as exc:
        print(f"error: {exc}.")
        return 2
    folder = plugin_folder.find(entry, workspace)
    print(f"Added {folder.name}" + (f": {folder.description}" if folder.description else "."))
    julia = julia_on_machine()
    for need in plugin_folder.requirements(folder, workspace, config.executables, julia=julia):
        print(f"    {need.line()}")
    return 0
