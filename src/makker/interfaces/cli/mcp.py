"""``makker mcp``: the MCP servers Makker's agent uses.

What ``claude mcp``, ``codex mcp`` and ``copilot mcp`` do for theirs: add, list,
show, remove, and turn servers on and off. The files are described in
``makker.mcp_servers``. A change counts from the next session.

``makker mcp serve`` is the other direction, Makker as a server for another
agent; ``makker.__main__`` dispatches it before this module loads.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from makker.interfaces.cli._helpers import add_workspace_flags, apply_workspace_flags
from makker.mcp_servers import (
    ORIGIN_PROJECT,
    McpConfigError,
    ServerEntry,
    add_server,
    disabled_servers,
    load_servers,
    project_config_file,
    remove_server,
    set_server_enabled,
    transport_of,
    trust_server,
    user_config_file,
)
from makker.paths import workspace_root

EPILOG = """examples:
  makker mcp add viewer -- /path/to/server
  makker mcp add --transport http docs https://example.com/mcp
  makker mcp add -e API_KEY='${API_KEY}' search -- npx -y some-mcp-server
  makker mcp list
  makker mcp disable viewer
  makker mcp serve          (Makker itself as a server, for another agent)

A server entry can use ${VAR} and ${VAR:-default} from the environment, and
${MAKKER_WORKSPACE} for the folder Makker works in."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="makker mcp",
        description=(
            "The MCP servers Makker's agent can use: their tools join every session. "
            "Changes count from the next session."
        ),
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_workspace_flags(parser)
    # Before 0.6.0, `makker mcp [--sim S] [--max-wait N]` was the server another agent
    # starts; an agent set up then still runs it, and is told where it went.
    for old in ("--sim", "--max-wait"):
        parser.add_argument(old, dest="old_serve", help=argparse.SUPPRESS)
    verbs = parser.add_subparsers(dest="verb", metavar="<command>")

    add = verbs.add_parser(
        "add",
        help="add a server: a program to start, or a URL",
        description=(
            "Add a server to your own servers (every folder), or with --scope project to "
            "this folder's .mcp.json. A program goes after --; a URL needs --transport."
        ),
    )
    add.add_argument(
        "--transport",
        "-t",
        choices=("stdio", "http", "sse"),
        default="stdio",
        help="stdio (a program, the default), http or sse (a URL)",
    )
    add.add_argument(
        "--env", "-e", action="append", default=[], metavar="KEY=VALUE", help="for a program"
    )
    add.add_argument(
        "--header", "-H", action="append", default=[], metavar="'K: V'", help="for a URL"
    )
    _add_scope(add)
    add.add_argument("name")
    add.add_argument("target", metavar="command-or-url")
    add.add_argument("args", nargs=argparse.REMAINDER, help="the program's arguments")

    add_json = verbs.add_parser("add-json", help="add a server from a JSON entry")
    _add_scope(add_json)
    add_json.add_argument("name")
    add_json.add_argument("json", help="the entry, as a server's README prints it")

    listing = verbs.add_parser("list", help="list the servers and whether each starts")
    listing.add_argument(
        "--no-connect", action="store_true", help="only list them; do not start any"
    )

    get = verbs.add_parser("get", help="show one server's entry")
    get.add_argument("name")

    remove = verbs.add_parser("remove", help="remove a server")
    _add_scope(remove)
    remove.add_argument("name")

    for verb, what in (("enable", "turn a server on"), ("disable", "turn a server off")):
        toggle = verbs.add_parser(verb, help=f"{what} (wherever it is configured)")
        toggle.add_argument("name")

    for verb, what in (
        ("allow", "run a server's tools without asking, in every session"),
        ("ask", "ask before a server's tools run again (the default)"),
        ("trust", "start a server this folder's .mcp.json brings, as it is now"),
        ("untrust", "stop starting a server this folder's .mcp.json brings"),
        ("login", "sign in to a server reached by URL, in a browser"),
        ("logout", "forget a server's sign-in"),
    ):
        rule = verbs.add_parser(verb, help=what)
        rule.add_argument("name")

    verbs.add_parser("serve", help="serve Makker itself to another agent (see docs/mcp.md)")
    return parser


def _add_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--scope",
        "-s",
        choices=("user", "project"),
        default="user",
        help="user: your own, for every folder (default); project: this folder's .mcp.json",
    )


def main(argv: list[str]) -> int:
    if argv[:1] == ["serve"]:  # `makker.__main__` takes this first; tests come here
        from makker.interfaces.mcp.cli import main as serve

        return serve(argv[1:])
    args = build_parser().parse_args(argv)
    if args.verb == "serve":  # options before it: `makker mcp --workspace X serve`
        print("error: serve's options go after it: makker mcp serve [options]", file=sys.stderr)
        return 2
    if args.verb is None and (args.old_serve or not (sys.stdin and sys.stdin.isatty())):
        print(
            "error: Makker's own MCP server is `makker mcp serve` (an agent set up for "
            "Makker before 0.6.0 runs `makker mcp`); `makker mcp list` lists the servers "
            "Makker uses.",
            file=sys.stderr,
        )
        return 2
    apply_workspace_flags(args)
    ws = workspace_root()
    try:
        if args.verb in (None, "list"):
            return _list(ws, connect=not getattr(args, "no_connect", False))
        if args.verb == "add":
            return _add(args, ws)
        if args.verb == "add-json":
            return _add_json(args, ws)
        if args.verb == "get":
            return _get(args.name, ws)
        if args.verb == "remove":
            return _remove(args.name, _file(args.scope, ws))
        if args.verb in ("enable", "disable"):
            return _toggle(args.name, ws, enabled=args.verb == "enable")
        if args.verb in ("allow", "ask"):
            return _allow(args.name, ws, allow=args.verb == "allow")
        if args.verb in ("trust", "untrust"):
            return _trust(args.name, ws, trusted=args.verb == "trust")
        if args.verb in ("login", "logout"):
            return _sign_in(args.name, ws, sign_in=args.verb == "login")
    except McpConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


def _file(scope: str, ws: Path) -> Path:
    return project_config_file(ws) if scope == "project" else user_config_file()


def _pairs(items: list[str], sep: str, what: str) -> dict[str, str]:
    pairs = {}
    for item in items:
        key, found, value = item.partition(sep)
        if not found or not key.strip():
            raise McpConfigError(f"{what} {item!r} should look like KEY{sep}VALUE")
        pairs[key.strip()] = value.strip() if sep == ":" else value
    return pairs


def _add(args: argparse.Namespace, ws: Path) -> int:
    rest = list(args.args)
    if rest[:1] == ["--"]:
        rest = rest[1:]
    if args.transport == "stdio":
        if args.header:
            raise McpConfigError("--header is for a URL; use --transport http")
        if args.target.startswith(("http://", "https://")):
            raise McpConfigError(f"{args.target} is a URL: add --transport http (or sse)")
        config: dict[str, Any] = {"command": args.target, "args": rest}
        if args.env:
            config["env"] = _pairs(args.env, "=", "--env")
    else:
        if rest:
            raise McpConfigError("a URL takes no arguments")
        if args.env:
            raise McpConfigError("--env is for a program; a URL takes --header")
        # `type` is written out, so the file also loads in other agents.
        config = {"type": args.transport, "url": args.target}
        if args.header:
            config["headers"] = _pairs(args.header, ":", "--header")
    return _save(args.name, config, _file(args.scope, ws))


def _add_json(args: argparse.Namespace, ws: Path) -> int:
    try:
        config = json.loads(args.json)
    except ValueError as exc:
        raise McpConfigError(f"not valid JSON: {exc}") from exc
    if isinstance(config, dict) and isinstance(config.get("mcpServers"), dict):
        servers = config["mcpServers"]
        if args.name not in servers:
            raise McpConfigError(f"the JSON has no server named {args.name!r}")
        config = servers[args.name]
    if not isinstance(config, dict):
        raise McpConfigError("the entry must be a JSON object")
    return _save(args.name, config, _file(args.scope, ws))


def _save(name: str, config: dict[str, Any], path: Path) -> int:
    replaced = name in _servers_in(path)
    add_server(name, config, path=path)
    print(f"{'Replaced' if replaced else 'Added'} {name} in {_short(path)}.")
    if path.name == ".mcp.json":
        # You added it yourself, so it is trusted as it is; a change by anyone
        # else (a pull, say) asks again.
        trust_server(path.parent, ServerEntry(name, config))
        print("It belongs to this folder, and other agents that read .mcp.json use it too.")
    else:
        print("Makker starts it in every folder, from the next session.")
    if name in disabled_servers():
        print(f"It is turned off; `makker mcp enable {name}` turns it on.")
    return 0


def _servers_in(path: Path) -> dict[str, Any]:
    from makker.mcp_servers import read_servers

    return read_servers(path)


def _remove(name: str, path: Path) -> int:
    if not remove_server(name, path=path):
        print(f"error: {name} is not in {_short(path)}.", file=sys.stderr)
        return 1
    print(f"Removed {name} from {_short(path)}.")
    return 0


def _find(name: str, ws: Path) -> ServerEntry:
    for entry in load_servers(ws):
        if entry.name == name:
            return entry
    raise McpConfigError(f"no server named {name!r}; `makker mcp list` lists them")


def _toggle(name: str, ws: Path, *, enabled: bool) -> int:
    _find(name, ws)
    set_server_enabled(name, enabled)
    print(f"{name} is {'on' if enabled else 'off'}, from the next session.")
    return 0


def _allow(name: str, ws: Path, *, allow: bool) -> int:
    from makker.mcp_servers import set_server_allowed

    if allow and _find(name, ws).origin == ORIGIN_PROJECT:
        print(
            f"error: {name} is this folder's server. Another folder's {name} would be another"
            " program, so it can only be allowed for a session, from its approval card.",
            file=sys.stderr,
        )
        return 1
    _find(name, ws)
    set_server_allowed(name, allow)
    if allow:
        print(f"{name}'s tools run without asking, in every session from the next.")
    else:
        print(f"Makker asks before {name}'s tools run, from the next session.")
    return 0


def _trust(name: str, ws: Path, *, trusted: bool) -> int:
    entry = _find(name, ws)
    if entry.origin != ORIGIN_PROJECT:
        print(f"{name} is not from this folder's .mcp.json; only those need trusting.")
        return 0
    trust_server(ws, entry, trusted)
    if trusted:
        _get(name, ws)
        print(f"{name} starts in this folder from the next session, until its entry changes.")
    else:
        print(f"{name} no longer starts in this folder.")
    return 0


def _sign_in(name: str, ws: Path, *, sign_in: bool) -> int:
    from makker.agent import mcp_tools

    entry = _find(name, ws)
    if not sign_in:
        had = asyncio.run(mcp_tools.sign_out(entry, ws))
        print(f"Signed out of {name}." if had else f"{name} had no sign-in.")
        return 0
    try:
        tools = asyncio.run(mcp_tools.sign_in(entry, ws))
    except McpConfigError:
        raise
    except Exception as exc:
        print(f"error: could not sign in to {name}: {exc}", file=sys.stderr)
        return 1
    count = len(tools)
    print(f"Signed in to {name}: {count} tool{'s' if count != 1 else ''}, from the next session.")
    return 0


def _get(name: str, ws: Path) -> int:
    entry = _find(name, ws)
    print(f"{entry.name}  ({_where(entry)}, {transport_of(entry.config)})")
    if not entry.enabled:
        print("  off")
    print(json.dumps(dict(entry.config), indent=2))
    return 0


def _list(ws: Path, *, connect: bool) -> int:
    entries = load_servers(ws)
    if not entries:
        print(
            "No MCP servers yet. Add one with `makker mcp add <name> -- <command>`,\n"
            "or `makker mcp add --transport http <name> <url>`."
        )
        return 0
    statuses = {}
    if connect and any(e.enabled for e in entries):
        print("Starting each server to check it...", file=sys.stderr)
        statuses = {s.name: s for s in asyncio.run(check_servers(entries, ws))}
    width = max(len(e.name) for e in entries) + 2
    for entry in entries:
        status = statuses.get(entry.name)
        if not entry.enabled:
            state = "off"
        elif status is None:
            state = ""
        elif status.state == "connected":
            count = len(status.tools)
            state = f"{count} tool{'s' if count != 1 else ''}"
        else:
            state = status.state + (f": {status.detail}" if status.detail else "")
        target = entry.config.get("url") or " ".join(
            [str(entry.config.get("command", "")), *map(str, entry.config.get("args") or ())]
        )
        print(f"{entry.name:<{width}}{_where(entry):<9}{state}")
        print(f"{'':<{width}}{target}")
    return 0


async def check_servers(entries: list[ServerEntry], ws: Path) -> list[Any]:
    from makker.agent.mcp_tools import McpHub

    with tempfile.TemporaryDirectory() as logs:
        hub = McpHub(entries, workspace=ws, log_dir=Path(logs))
        try:
            return await hub.ready()
        finally:
            await hub.aclose()


def _where(entry: ServerEntry) -> str:
    if entry.origin == ORIGIN_PROJECT:
        return "project"
    return entry.origin


def _short(path: Path) -> str:
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)
