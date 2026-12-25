"""The MCP servers Makker's agent uses: where they are configured, and changing that.

One format everywhere, the one every server's README prints: a JSON object with
``mcpServers``, each entry either a program to start (``command``, ``args``,
``env``, ``cwd``) or a server to reach (``url``, ``headers``, optional ``type``).
Files, lowest precedence first: the user's (``state_home()/mcp.json``, written
by ``makker mcp add``), the folder's ``.mcp.json`` (shared with other agents,
used once the user trusts it, see ``makker.trust``), and ``--mcp-config`` for one
launch. A later file replaces a server of the same name whole. Which servers are
off is Makker's own setting, in the user ``config.toml``.

No FastMCP here: the CLI and a session's start read this without the client.
``agent/mcp_tools.py`` connects.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from makker.paths import state_home, write_json

USER_FILE = "mcp.json"
PROJECT_FILE = ".mcp.json"

# Where an entry came from. A plugin folder will add ``plugin:<name>``.
ORIGIN_USER = "user"
ORIGIN_PROJECT = "project"
ORIGIN_LAUNCH = "launch"
ORIGIN_PLUGIN = "plugin"  # brought by a plugin the user put in place

# A server's state once a session has tried it.
CONNECTED = "connected"
FAILED = "failed"
NOT_CONFIGURED = "not configured"  # a variable it needs is not set
OFF = "off"
NOT_TRUSTED = "not trusted"  # a folder's server the user has not agreed to

# The variable a server's entry can use for the folder Makker works in, so a
# server that reads files only where it is told can be told this one.
WORKSPACE_VARIABLE = "MAKKER_WORKSPACE"

_TRANSPORTS = {"stdio", "http", "streamable-http", "sse"}
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
# Provider limits on a tool name: OpenAI's pattern, and 64 characters.
_TOOL_NAME_MAX = 64
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
TOOL_PREFIX = "mcp__"
# The share of the context window past which the MCP tools earn a note at start.
TOOLS_SHARE = 5


class McpConfigError(ValueError):
    """A config file or entry Makker cannot use, with the reason."""


@dataclass(frozen=True)
class ServerEntry:
    """One configured server, as written, and where it came from."""

    name: str
    config: Mapping[str, Any]
    origin: str = ORIGIN_USER
    path: Path | None = None
    enabled: bool = True
    # Variables only this entry sees, such as the folder a plugin lives in.
    variables: Mapping[str, str] = field(default_factory=dict)
    # False for a folder's server the user has not agreed to (see ``makker.trust``).
    trusted: bool = True

    @property
    def transport(self) -> str:
        return transport_of(self.config)

    @property
    def digest(self) -> str:
        """A hash of the entry, so a trust answer covers this command and no other:
        with the folders its variables name, as ``${PLUGIN_ROOT}``."""
        return entry_digest(self.config, self.variables)


@dataclass(frozen=True)
class ServerStatus:
    """How one server fared in a session: what the status lists and the trace show."""

    name: str
    origin: str
    transport: str
    state: str
    detail: str = ""
    tools: tuple[str, ...] = ()
    server: str | None = None  # the name and version the server gave
    tokens: int = 0  # about how much of the context its tools' descriptions take
    digest: str = ""  # its entry's, so a session can tell the program changed

    def payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "origin": self.origin,
            "transport": self.transport,
            "state": self.state,
            "detail": self.detail,
            "tools": list(self.tools),
            "server": self.server,
            "tokens": self.tokens,
            "digest": self.digest,
        }

    @classmethod
    def from_payload(cls, data: Mapping[str, Any]) -> ServerStatus:
        return cls(
            name=str(data.get("name") or ""),
            origin=str(data.get("origin") or ""),
            transport=str(data.get("transport") or ""),
            state=str(data.get("state") or ""),
            detail=str(data.get("detail") or ""),
            tools=tuple(str(t) for t in data.get("tools") or ()),
            server=data.get("server") if isinstance(data.get("server"), str) else None,
            tokens=data.get("tokens") if isinstance(data.get("tokens"), int) else 0,
            digest=str(data.get("digest") or ""),
        )

    def line(self) -> str:
        """One line for a list or a note: name, state, and what follows from it."""
        if self.state == CONNECTED:
            count = len(self.tools)
            return f"{self.name}: {count} tool{'s' if count != 1 else ''}"
        return f"{self.name}: {self.state}" + (f" ({self.detail})" if self.detail else "")


def held_back(entry: ServerEntry) -> ServerStatus | None:
    """The status of a server that will not be started, and why; None for one that will."""
    status = ServerStatus(entry.name, entry.origin, entry.transport, FAILED, digest=entry.digest)
    if not entry.enabled:
        return replace(status, state=OFF)
    if not entry.trusted:
        detail = f"this folder brings it; `makker mcp trust {entry.name}`"
        return replace(status, state=NOT_TRUSTED, detail=detail)
    if problems := entry_problems(entry.config):
        return replace(status, detail="; ".join(problems))
    if not safe_server_name(entry.name):
        return replace(status, detail="its name has no letters or digits")
    return None


def lasting_allows(statuses: Iterable[ServerStatus]) -> list[str]:
    """The servers the user lets run unasked in every session, among the session's:
    only their own entries. A folder's server of the same name is another program."""
    from makker.user_config import load_user_config

    theirs = {s.name for s in statuses if s.origin != ORIGIN_PROJECT and s.state == CONNECTED}
    return [name for name in load_user_config().allowed_mcp_servers if name in theirs]


def start_notes(statuses: Iterable[ServerStatus], window: int | None = None) -> list[str]:
    """A line for each server that was meant to start and did not, and one when the
    servers' tools take more than a fifth of the model's context ``window``."""
    statuses = list(statuses)
    notes = [
        f"MCP server {status.line()}" for status in statuses if status.state not in (CONNECTED, OFF)
    ]
    tokens = sum(status.tokens for status in statuses if status.state == CONNECTED)
    if window and tokens * TOOLS_SHARE > window:
        notes.append(
            f"MCP tools take about {_thousands(tokens)} of the model's"
            f" {_thousands(window)}-token context. Turn off the servers you don't need, or"
            " list the tools you use in a server's `tools`."
        )
    return notes


def _thousands(tokens: int) -> str:
    return f"{tokens / 1000:.0f}k" if tokens >= 1000 else str(tokens)


# ---------------------------------------------------------------------------
# Files


def user_config_file() -> Path:
    return state_home() / USER_FILE


def sign_in_folder() -> Path:
    """Where ``makker mcp login`` keeps a server's sign-in (OAuth tokens)."""
    return state_home() / "mcp-auth"


def sign_in_hint(name: str, *, asked: bool = True) -> str:
    """What to tell the user when a server turns Makker away. ``asked``: it asked for
    a sign-in; otherwise it may want a key instead."""
    if asked:
        return f"it needs you to sign in: `makker mcp login {name}`"
    return f"it turned Makker away: give it a key in `headers`, or `makker mcp login {name}`"


def project_config_file(workspace: Path) -> Path:
    return workspace / PROJECT_FILE


def read_servers(path: Path) -> dict[str, dict[str, Any]]:
    """The ``mcpServers`` of a config file (empty when the file does not exist).

    A file with servers at its top level and no ``mcpServers`` key is read too,
    as FastMCP and some READMEs write it.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise McpConfigError(f"cannot read {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise McpConfigError(f"{path} is not UTF-8 text: {exc}") from exc
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise McpConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise McpConfigError(f"{path} must hold a JSON object")
    servers = data.get("mcpServers")
    if servers is None and any(
        isinstance(v, dict) and ("command" in v or "url" in v) for v in data.values()
    ):
        servers = data
    if servers is None:
        return {}
    if not isinstance(servers, dict):
        raise McpConfigError(f"{path}: mcpServers must be a JSON object")
    return {str(name): entry for name, entry in servers.items() if isinstance(entry, dict)}


def _write_servers(path: Path, servers: Mapping[str, Mapping[str, Any]]) -> None:
    """Write ``servers`` back, keeping whatever else the file holds."""
    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
        except ValueError as exc:
            raise McpConfigError(f"{path} is not valid JSON: {exc}") from exc
        if isinstance(loaded, dict):
            data = loaded
    data["mcpServers"] = dict(servers)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, data, indent=2)


def disabled_servers() -> frozenset[str]:
    from makker.user_config import load_user_config

    return frozenset(load_user_config().disabled_mcp_servers)


def load_servers(
    workspace: Path,
    *,
    launch: Sequence[Path] = (),
    project: bool = True,
    extra: Iterable[ServerEntry] | None = None,
    problems: list[str] | None = None,
) -> list[ServerEntry]:
    """Every configured server, merged by name, each saying where it came from.

    ``project=False`` leaves out what the folder brings: its ``.mcp.json`` and
    the servers of its plugins. ``extra`` entries stand in for the plugins'
    servers, which come after the user file and before the folder's ``.mcp.json``.
    Raises ``McpConfigError`` for a file that cannot be read, or, given
    ``problems``, adds why to it and goes on without that file. An entry that is
    malformed is still listed, and fails when it is started.
    """
    off = disabled_servers()
    if extra is None:
        extra = _plugin_servers(workspace) if project else ()
    merged: dict[str, ServerEntry] = {}

    def take(path: Path, origin: str) -> None:
        try:
            if origin == ORIGIN_LAUNCH and not path.exists():
                raise McpConfigError(f"no such MCP config file: {path}")
            servers = read_servers(path)
        except McpConfigError as exc:
            if problems is None:
                raise
            problems.append(str(exc))
            return
        for name, config in servers.items():
            if origin == ORIGIN_PROJECT and serves_makker(config):
                continue  # a folder's entry for other agents to reach Makker
            merged[name] = ServerEntry(
                name=name,
                config=config,
                origin=origin,
                path=path,
                enabled=name not in off,
                trusted=origin != ORIGIN_PROJECT or is_trusted(workspace, trust_item(name), config),
            )

    take(user_config_file(), ORIGIN_USER)
    for entry in extra:
        merged[entry.name] = replace(entry, enabled=entry.name not in off)
    if project:
        take(project_config_file(workspace), ORIGIN_PROJECT)
    for path in launch:
        take(path, ORIGIN_LAUNCH)
    return list(merged.values())


def serves_makker(config: Mapping[str, Any]) -> bool:
    """Whether an entry starts Makker's own server: ``makker mcp serve``, or
    ``makker mcp`` as it was before 0.6.0."""
    command, args = config.get("command"), config.get("args")
    return (
        isinstance(command, str)
        and Path(command).stem.lower() == "makker"
        and isinstance(args, list)
        and args[:1] == ["mcp"]
    )


def _plugin_servers(workspace: Path) -> list[ServerEntry]:
    from makker.plugins.folder import project_plugins, server_entries

    return [
        entry
        for folder in project_plugins(workspace).folders
        for entry in server_entries(folder, workspace)
    ]


def trust_item(name: str) -> str:
    """The item a folder's server is trusted as, in ``makker.trust``."""
    return f"mcp:{name}"


def is_trusted(workspace: Path, item: str, config: Mapping[str, Any]) -> bool:
    from makker.trust import is_trusted as trusted

    return trusted(workspace, item, entry_digest(config))


def trust_server(workspace: Path, entry: ServerEntry, trusted: bool = True) -> None:
    """Agree to a folder's server as it is now, or take that back."""
    from makker.trust import set_trusted

    set_trusted(workspace, trust_item(entry.name), entry.digest if trusted else None)


def add_server(name: str, config: Mapping[str, Any], *, path: Path | None = None) -> Path:
    """Add or replace a server in the user file (or ``path``). Returns the file."""
    check_name(name)
    problems = entry_problems(config)
    if problems:
        raise McpConfigError("; ".join(problems))
    target = path or user_config_file()
    servers = read_servers(target)
    if servers.get(name) != dict(config):
        _forget_allow(name, target)
    servers[name] = dict(config)
    _write_servers(target, servers)
    return target


def remove_server(name: str, *, path: Path | None = None) -> bool:
    """Remove a server from the user file (or ``path``). False when it was not there."""
    target = path or user_config_file()
    servers = read_servers(target)
    if name not in servers:
        return False
    del servers[name]
    _write_servers(target, servers)
    _forget_allow(name, target)
    return True


def _forget_allow(name: str, target: Path) -> None:
    """A lasting allow is for the program the user's entry names: it goes with it."""
    from makker.user_config import load_user_config

    if target == user_config_file() and name in load_user_config().allowed_mcp_servers:
        set_server_allowed(name, False)


def set_server_enabled(name: str, enabled: bool) -> None:
    """Turn a server on or off, wherever it is configured, in the user config."""
    from makker.user_config import editing_user_config, write_user_config

    with editing_user_config() as config:
        off = [n for n in config.disabled_mcp_servers if n != name]
        if not enabled:
            off.append(name)
        write_user_config(replace(config, disabled_mcp_servers=tuple(sorted(off))))


def set_server_allowed(name: str, allowed: bool) -> None:
    """Let a server's tools run without asking in every session, or ask again."""
    from makker.user_config import editing_user_config, write_user_config

    with editing_user_config() as config:
        names = [n for n in config.allowed_mcp_servers if n != name]
        if allowed:
            names.append(name)
        write_user_config(replace(config, allowed_mcp_servers=tuple(sorted(names))))


# ---------------------------------------------------------------------------
# Entries


def transport_of(config: Mapping[str, Any]) -> str:
    """``stdio``, ``http`` or ``sse``: what the entry says, else what its fields imply."""
    kind = config.get("type") or config.get("transport")
    if kind == "streamable-http":
        return "http"
    if isinstance(kind, str) and kind in _TRANSPORTS:
        return kind
    url = config.get("url")
    if isinstance(url, str):
        return "sse" if re.search(r"/sse(/|\?|&|$)", url.split("://", 1)[-1]) else "http"
    return "stdio"


def check_name(name: str) -> None:
    """A name ``makker mcp add`` accepts: one that is its own tool-name prefix."""
    if not name or safe_server_name(name) != name:
        raise McpConfigError(
            f"server name {name!r} can only have letters, digits, '-' and single '_'"
        )


def entry_problems(config: Any) -> list[str]:
    """What is wrong with an entry; empty when it can be started."""
    if not isinstance(config, Mapping):
        return ["an entry must be a JSON object"]
    problems: list[str] = []
    command, url = config.get("command"), config.get("url")
    kind = config.get("type") or config.get("transport")
    if kind is not None and kind not in _TRANSPORTS:
        problems.append(f"unknown type {kind!r} (stdio, http or sse)")
    if command is None and url is None:
        problems.append("needs a command to start or a url to reach")
    elif command is not None and url is not None:
        problems.append("has both a command and a url")
    elif command is not None and (not isinstance(command, str) or not command.strip()):
        problems.append("command must be a non-empty string")
    elif url is not None and not (isinstance(url, str) and re.match(r"https?://", url)):
        problems.append("url must start with http:// or https://")
    args = config.get("args")
    if args is not None and not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
        problems.append("args must be a list of strings")
    for key in ("env", "headers"):
        value = config.get(key)
        if value is not None and not (
            isinstance(value, dict)
            and all(isinstance(v, str | int | float | bool) for v in value.values())
        ):
            problems.append(f"{key} must map names to strings")
    cwd = config.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        problems.append("cwd must be a string")
    timeout = config.get("timeout")
    if timeout is not None and not (
        isinstance(timeout, int | float) and not isinstance(timeout, bool) and timeout >= 0
    ):
        problems.append("timeout must be a number of milliseconds")
    tools = config.get("tools")
    if tools is not None and not (
        isinstance(tools, list) and all(isinstance(t, str) for t in tools)
    ):
        problems.append('tools must be a list of tool names ("*" for all)')
    return problems


def tool_filter(config: Mapping[str, Any]) -> Callable[[str], bool]:
    """Whether the entry lets the agent have a tool: its ``tools`` list, or all."""
    tools = config.get("tools")
    if not isinstance(tools, list) or "*" in tools:
        return lambda name: True
    return set(tools).__contains__


def entry_digest(config: Mapping[str, Any], variables: Mapping[str, str] | None = None) -> str:
    hashed = [config, variables] if variables else config
    return hashlib.sha256(json.dumps(hashed, sort_keys=True).encode()).hexdigest()[:16]


class UnsetVariable(McpConfigError):
    def __init__(self, name: str) -> None:
        super().__init__(f"${{{name}}} is not set")
        self.variable = name


def expand(entry: ServerEntry, workspace: Path) -> dict[str, Any]:
    """The entry with ``${VAR}`` and ``${VAR:-default}`` filled in.

    In ``command``, ``args``, ``env``, ``cwd``, ``url`` and ``headers``, from the
    environment, ``MAKKER_WORKSPACE`` (the folder Makker works in) and the
    entry's own variables. A program starts in the workspace unless the entry
    says otherwise, as it would in another agent opened there. Raises
    ``UnsetVariable`` for a variable that is not set and has no default.
    """
    values = {**os.environ, WORKSPACE_VARIABLE: str(workspace), **entry.variables}

    def fill(text: str) -> str:
        def one(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            if name in values:
                return values[name]
            if default is not None:
                return default
            raise UnsetVariable(name)

        return _VARIABLE.sub(one, text)

    config = dict(entry.config)
    for key in ("command", "url", "cwd"):
        if isinstance(config.get(key), str):
            config[key] = fill(config[key])
    if isinstance(config.get("args"), list):
        config["args"] = [fill(a) if isinstance(a, str) else a for a in config["args"]]
    for key in ("env", "headers"):
        if isinstance(config.get(key), dict):
            config[key] = {k: fill(str(v)) for k, v in config[key].items()}
    if "command" in config:
        cwd = config.get("cwd")
        config["cwd"] = str(workspace / Path(cwd).expanduser()) if cwd else str(workspace)
    return config


# ---------------------------------------------------------------------------
# Tool names: ``mcp__<server>__<tool>``, which no native tool can collide with,
# and from which a label, an approval rule and a replayed transcript can read
# the server without a lookup table.


def safe_server_name(name: str) -> str:
    """``name`` as it appears in a tool name: no ``__``, so the parts split back."""
    return re.sub(r"_{2,}", "_", _UNSAFE.sub("_", name)).strip("_")[:32]


def mcp_tool_name(server: str, tool: str) -> str:
    """The name the model calls a server's tool by."""
    prefix = f"{TOOL_PREFIX}{safe_server_name(server)}__"
    name = prefix + _UNSAFE.sub("_", tool)
    if len(name) <= _TOOL_NAME_MAX:
        return name
    digest = hashlib.sha256(tool.encode()).hexdigest()[:8]
    return name[: _TOOL_NAME_MAX - len(digest) - 1] + "_" + digest


def split_tool_name(name: str) -> tuple[str, str] | None:
    """``(server, tool)`` for an MCP tool name, else None."""
    if not name.startswith(TOOL_PREFIX):
        return None
    server, sep, tool = name[len(TOOL_PREFIX) :].partition("__")
    if not sep or not server or not tool:
        return None
    return server, tool


def server_of(name: str) -> str | None:
    parts = split_tool_name(name)
    return parts[0] if parts else None
