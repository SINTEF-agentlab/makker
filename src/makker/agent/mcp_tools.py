"""The tools of the MCP servers a user added, for Makker's agent.

``McpHub`` holds one FastMCP client per server for the life of a session:
servers keep state per connection (a viewer remembers what it last showed), and
starting a program per call would be slow. Each server's tools become one
``Plugin`` named ``mcp:<server>``, so they join the agent the way any other
layer's do and survive a model switch.

Every server starts at once, each in its own task with its own start budget,
and never takes the session down: one that fails is reported with its reason
and the session goes on without it.

Imported only when a server is configured: FastMCP and ``langchain.mcp`` take
about a second to import.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import warnings
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from langchain_core._api import LangChainBetaWarning
from langchain_core.tools import BaseTool, StructuredTool, ToolException

with warnings.catch_warnings():
    # `langchain.mcp` says it is in beta on import; that is for us, not the user.
    warnings.simplefilter("ignore", LangChainBetaWarning)
    from langchain.mcp import as_langchain_tool

import anyio
import httpx2
from fastmcp import Client
from fastmcp.client.auth import OAuth
from fastmcp.client.auth.oauth import TokenStorageAdapter
from fastmcp.client.transports import SSETransport, StdioTransport, StreamableHttpTransport
from mcp import MCPError
from mcp import types as mcp_types
from mcp.shared.auth import OAuthMetadata
from mcp.shared.exceptions import ConnectionClosedError

from makker import __version__
from makker.agent.pictures import agent_path, model_image_block, save_picture, saved_note
from makker.agent.tools import live_output_writer
from makker.mcp_servers import (
    CONNECTED,
    FAILED,
    NOT_CONFIGURED,
    McpConfigError,
    ServerEntry,
    ServerStatus,
    expand,
    held_back,
    mcp_tool_name,
    safe_server_name,
    sign_in_folder,
    sign_in_hint,
    tool_filter,
    transport_of,
)
from makker.paths import workspace_root
from makker.plugins.base import Plugin
from makker.session import Session

# FastMCP gives its own logger a terminal handler on import, and the MCP SDK's client
# logs a failed sign-in or a line that is no message (a server printing to stdout), with
# its traceback; either would write over the TUI. What a server says goes to its log file
# instead (``_log_to``).
for _quiet in ("fastmcp", "mcp.client"):
    _log = logging.getLogger(_quiet)
    _log.handlers.clear()
    _log.addHandler(logging.NullHandler())
    _log.propagate = False

# How long a server may take to start and list its tools.
START_BUDGET = 30.0
# A server's instructions join the system prompt; a long one would crowd it.
INSTRUCTIONS_MAX = 2000
# How long a server gets to stop at the end of a session before it is cut off.
_STOP_BUDGET = 5.0

# The id of the tool call in progress, for the artifact a picture is recorded as.
_CALL_ID: ContextVar[str | None] = ContextVar("mcp_tool_call_id", default=None)


@dataclass
class _Server:
    """One server's connection, its tools, and how it fared."""

    entry: ServerEntry
    status: ServerStatus
    client: Client | None = None
    tools: list[tuple[str, StructuredTool]] = field(default_factory=list)  # (tool, base)
    instructions: str = ""
    task: asyncio.Task[None] | None = None


Transport = Any
TransportFactory = Callable[[ServerEntry, Mapping[str, Any], Path], Transport]


class McpHub:
    """The session's MCP servers: connected together, closed together."""

    def __init__(
        self,
        entries: Sequence[ServerEntry],
        *,
        workspace: Path | None = None,
        log_dir: Path | None = None,
        budget: float = START_BUDGET,
        transport: TransportFactory | None = None,
    ) -> None:
        self._entries = list(entries)
        self._workspace = workspace or workspace_root()
        self._log_dir = log_dir
        self._budget = budget
        self._transport = transport or _transport
        self._servers: list[_Server] = []
        self._stop = asyncio.Event()
        self._started: asyncio.Task[None] | None = None

    # -- life ---------------------------------------------------------------

    def begin(self) -> None:
        """Start connecting every server in the background; ``ready`` waits for it."""
        if self._started is None:
            self._started = asyncio.create_task(self._start_all())

    async def ready(self) -> list[ServerStatus]:
        """Wait until every server has connected or failed; their statuses."""
        self.begin()
        assert self._started is not None
        await asyncio.shield(self._started)
        return self.statuses

    async def aclose(self) -> None:
        """Stop every server (a program the session started ends with it)."""
        self._stop.set()
        if self._started is not None and not self._started.done():
            self._started.cancel()
            with contextlib.suppress(BaseException):
                await self._started
        tasks = [s.task for s in self._servers if s.task is not None]
        if tasks:
            _, slow = await asyncio.wait(tasks, timeout=_STOP_BUDGET)
            for task in slow:
                task.cancel()
            if slow:
                await asyncio.wait(slow, timeout=_STOP_BUDGET)
        for server in self._servers:
            if server.client is not None:
                with contextlib.suppress(Exception):
                    await server.client.close()

    async def _start_all(self) -> None:
        taken: dict[str, str] = {}
        waiting = []
        for entry in self._entries:
            status = ServerStatus(
                name=entry.name,
                origin=entry.origin,
                transport=transport_of(entry.config),
                state=FAILED,
                digest=entry.digest,
            )
            server = _Server(entry=entry, status=status)
            self._servers.append(server)
            prefix = safe_server_name(entry.name)
            if (held := held_back(entry)) is not None:
                server.status = held
            elif prefix in taken:
                server.status = _replace(
                    status, detail=f"its tool names would clash with {taken[prefix]}'s"
                )
            else:
                taken[prefix] = entry.name
                ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                server.task = asyncio.create_task(self._run(server, ready))
                waiting.append(ready)
        if waiting:
            await asyncio.wait(waiting)

    async def _run(self, server: _Server, ready: asyncio.Future[None]) -> None:
        """Connect one server, hold it open until the session ends, then close it.

        Opened and closed in this one task, which is what FastMCP's client (and the
        cancel scopes under it) expects.
        """
        entry, status = server.entry, server.status
        log_file = self._log_file(entry.name)
        try:
            config = expand(entry, self._workspace)
        except Exception as exc:  # also a "~user" cwd that names no one
            server.status = _replace(status, state=NOT_CONFIGURED, detail=str(exc))
            ready.set_result(None)
            return
        try:
            config = await _with_sign_in(entry.name, config)
            timeout = config.get("timeout")
            client = Client(
                self._transport(entry, config, log_file),
                timeout=timeout / 1000 if timeout else None,
                init_timeout=self._budget,
                client_info=mcp_types.Implementation(name="makker", version=__version__),
                roots=[self._workspace.as_uri()],
                log_handler=_log_to(log_file),
            )
        except Exception as exc:
            server.status = _replace(status, detail=_reason(exc, log_file))
            ready.set_result(None)
            return
        server.client = client
        try:
            async with contextlib.AsyncExitStack() as stack:
                async with asyncio.timeout(self._budget):
                    await stack.enter_async_context(client)
                    wanted = tool_filter(config)
                    calls = _LiveClient(client, server, config.get("auth"), log_file, self._budget)
                    server.tools = [
                        (t.name, await as_langchain_tool(t, calls))
                        for t in await client.list_tools()
                        if wanted(t.name)
                    ]
                info = client.server_info
                server.instructions = (client.instructions or "").strip()
                server.status = _replace(
                    status,
                    state=CONNECTED,
                    tools=tuple(name for name, _ in server.tools),
                    server=" ".join(p for p in (info.name, info.version) if p) if info else None,
                    tokens=_schema_tokens(server.tools),
                )
                ready.set_result(None)
                await self._stop.wait()
        except asyncio.CancelledError:
            if not ready.done():
                server.status = _replace(status, detail="stopped before it started")
                ready.set_result(None)
            raise
        except Exception as exc:  # a server never takes the session down
            if not ready.done():
                reason = getattr(config.get("auth"), "refused", None)
                if not reason and _timed_out(exc):
                    reason = f"no answer within {self._budget:.0f} s"
                server.status = _replace(status, detail=reason or _reason(exc, log_file))
                ready.set_result(None)
        finally:
            with contextlib.suppress(Exception):
                await client.close()

    def _log_file(self, name: str) -> Path | None:
        if self._log_dir is None:
            return None
        with contextlib.suppress(OSError):
            self._log_dir.mkdir(parents=True, exist_ok=True)
            return self._log_dir / f"{safe_server_name(name) or 'server'}.log"
        return None

    # -- what the session gets ---------------------------------------------

    @property
    def statuses(self) -> list[ServerStatus]:
        return [s.status for s in self._servers]

    def plugins(self) -> list[Plugin]:
        """One layer per connected server: its tools, and its instructions."""
        layers = []
        for server in self._servers:
            if server.status.state != CONNECTED and not server.tools:
                continue  # one that stopped keeps its tools: the next call starts it
            name = server.entry.name
            tools = [tool for tool, _ in server.tools]
            factories = tuple(_factory(base, name, tool, tools) for tool, base in server.tools)
            fragment = ""
            if server.instructions:
                text = server.instructions
                if len(text) > INSTRUCTIONS_MAX:
                    text = text[:INSTRUCTIONS_MAX].rstrip() + " [...]"
                fragment = f"## {name} (MCP server)\n\n{text}"
            layers.append(Plugin(name=f"mcp:{name}", tools=factories, hints=fragment))
        return layers


def _factory(
    base: StructuredTool, server: str, tool: str, tools: Sequence[str]
) -> Callable[[Session], BaseTool]:
    return lambda session: bind_tool(base, server, tool, session, tools)


def _schema_tokens(tools: Sequence[tuple[str, StructuredTool]]) -> int:
    """About how many tokens the tools' names, descriptions and arguments take."""
    text = sum(
        len(name) + len(base.description) + len(json.dumps(base.args_schema, default=str))
        for name, base in tools
    )
    return text // 4


# How the MCP client says that the server is gone.
_GONE = (ConnectionClosedError, anyio.ClosedResourceError, anyio.BrokenResourceError)


class _LiveClient:
    """The client as ``as_langchain_tool`` calls it: a call's progress is shown as that
    call's live output (a server reports it as it works), and a server that stopped is
    started again by the next call. The call it stopped in is not repeated: it may have
    done part of its work."""

    def __init__(
        self, client: Client, server: _Server, auth: Any, log_file: Path | None, budget: float
    ) -> None:
        self._client = client
        self._server = server
        self._auth = auth
        self._log_file = log_file
        self._budget = budget
        self._opening = asyncio.Lock()
        # Its status before it stopped, while it is stopped.
        self._before: ServerStatus | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    async def __aenter__(self) -> _LiveClient:
        async with self._opening:
            if self._before is not None:
                await self._client.close()
                async with asyncio.timeout(self._budget):
                    await self._client.__aenter__()  # held open until the session ends
                self._server.status, self._before = self._before, None
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._client.__aexit__(*exc)

    async def call_tool(self, name: str, arguments: Any = None, **kwargs: Any) -> Any:
        writer = live_output_writer()
        if writer is not None:
            kwargs.setdefault("progress_handler", _progress_to(writer))
        try:
            return await self._client.call_tool(name, arguments, **kwargs)
        except Exception as exc:
            # Turned away mid-session (a sign-in that ran out): say what to run.
            if refused := getattr(self._auth, "refused", None):
                raise RuntimeError(refused) from None
            if not isinstance(exc, _GONE):
                raise
            why = f"the server stopped ({_reason(exc, self._log_file)})"
            if self._before is None:
                self._before = self._server.status
                self._server.status = _replace(self._before, state=FAILED, detail=why)
            raise RuntimeError(f"{why}; the next call starts it again") from exc


def _progress_to(writer: Callable[[str], None]) -> Callable[..., Any]:
    async def report(progress: float, total: float | None, message: str | None) -> None:
        done = f"{progress:g}/{total:g}" if total else f"{progress:g}"
        writer(f"{message} ({done})\n" if message else f"{done}\n")

    return report


def _replace(status: ServerStatus, **changes: Any) -> ServerStatus:
    return replace(status, **changes)


# What a program needs to find the user's desktop on Linux: a server that shows a
# window, or uses those of others.
_DESKTOP = (
    "DISPLAY",
    "XAUTHORITY",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
    "DBUS_SESSION_BUS_ADDRESS",
)


def _transport(entry: ServerEntry, config: Mapping[str, Any], log_file: Path | None) -> Transport:
    """The FastMCP transport for an expanded entry."""
    if "url" in config:
        url = str(config["url"])
        headers = {str(k): str(v) for k, v in (config.get("headers") or {}).items()}
        # A token, or the sign-in ``_with_sign_in`` set; never FastMCP's "oauth",
        # which would open a browser from inside a session.
        auth = config.get("auth")
        auth = auth if isinstance(auth, (str, httpx2.Auth)) and auth != "oauth" else None
        if transport_of(config) == "sse":
            return SSETransport(url, headers=headers, auth=auth)
        return StreamableHttpTransport(url, headers=headers, auth=auth)
    env = {name: os.environ[name] for name in _DESKTOP if name in os.environ}
    env |= {str(k): str(v) for k, v in (config.get("env") or {}).items()}
    return StdioTransport(
        command=str(config["command"]),
        args=[str(a) for a in config.get("args") or ()],
        env=env or None,
        cwd=config.get("cwd"),
        keep_alive=True,
        log_file=log_file,
    )


# ---------------------------------------------------------------------------
# Signing in


class SignInNeeded(Exception):
    """A server wants a new sign-in, which only ``makker mcp login`` starts."""


# Where ``makker mcp login`` keeps the authorization server it found, beside the
# tokens: FastMCP keeps only the tokens.
_METADATA = "makker-oauth-metadata"


def _refusal(response: httpx2.Response, name: str) -> str | None:
    """What to tell the user when a server turns Makker away; None when it did not.
    A Bearer challenge, or one for more scope, asks for a sign-in."""
    challenge = response.headers.get("www-authenticate", "").lower()
    if response.status_code == 401:
        return sign_in_hint(name, asked=challenge.startswith("bearer"))
    if response.status_code == 403 and "insufficient_scope" in challenge:
        return sign_in_hint(name)
    return None


class _NoteRefusal(httpx2.Auth):
    """No sign-in, but a note of a server that turned the session away: the MCP
    client reports any HTTP error alike, so it would be lost."""

    def __init__(self, name: str) -> None:
        self.refused: str | None = None
        self._name = name

    def auth_flow(self, request: httpx2.Request) -> Any:
        response = yield request
        self.refused = _refusal(response, self._name)


def _token_store() -> Any:
    from key_value.aio.stores.filetree import (
        FileTreeStore,
        FileTreeV1CollectionSanitizationStrategy,
        FileTreeV1KeySanitizationStrategy,
    )

    folder = sign_in_folder()
    folder.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        folder.chmod(0o700)  # the tokens are the user's alone
    return FileTreeStore(
        data_directory=folder,
        key_sanitization_strategy=FileTreeV1KeySanitizationStrategy(folder),
        collection_sanitization_strategy=FileTreeV1CollectionSanitizationStrategy(folder),
    )


class _StoredSignIn(OAuth):
    """A session's OAuth: the sign-in ``makker mcp login`` stored, renewed when it
    runs out. It never starts a new one. When the server turns a request away, it
    stops there, before discovery, client registration or a browser, and the
    server fails with the command that signs in again."""

    def __init__(self, url: str, name: str) -> None:
        self._store = _token_store()
        self._name = name
        self.refused: str | None = None
        super().__init__(url, client_name="Makker", token_storage=self._store)

    async def _initialize(self) -> None:
        await super()._initialize()
        # Renew at the authorization server the login found, not at the MCP
        # server's own /token.
        if self.context.oauth_metadata is None:
            self.context.oauth_metadata = await _load_metadata(self._store, self.mcp_url)

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        # Read the store again: another session may have renewed the sign-in.
        self._initialized = False
        async with contextlib.aclosing(super().async_auth_flow(request)) as flow:
            sent = await flow.asend(None)
            while True:
                response = yield sent
                if sent is request:
                    self.refused = _refusal(response, self._name)
                    if self.refused:
                        return
                try:
                    sent = await flow.asend(response)
                except StopAsyncIteration:
                    return

    async def redirect_handler(self, authorization_url: str) -> None:
        # Not reached, as the flow stops at the refusal; a session never opens a browser.
        raise SignInNeeded(sign_in_hint(self._name))


class _BrowserSignIn(OAuth):
    """``makker mcp login``'s OAuth: the sign-in page in a browser on this computer,
    its address printed too in case none opens."""

    async def redirect_handler(self, authorization_url: str) -> None:
        print(f"Sign in on this page (opening it in a browser):\n  {authorization_url}")
        await super().redirect_handler(authorization_url)


async def _with_sign_in(name: str, config: dict[str, Any]) -> dict[str, Any]:
    """A URL entry with no token of its own signs in as ``makker mcp login`` left it."""
    url = config.get("url")
    auth = config.get("auth")
    if not url or (auth is not None and auth != "oauth") or _has_authorization(config):
        return config
    # Stored as FastMCP's OAuth binds it: without a trailing "/".
    if await TokenStorageAdapter(_token_store(), str(url).rstrip("/")).get_tokens() is None:
        return {**config, "auth": _NoteRefusal(name)}
    return {**config, "auth": _StoredSignIn(str(url), name)}


def _has_authorization(config: Mapping[str, Any]) -> bool:
    return any(str(k).lower() == "authorization" for k in config.get("headers") or {})


async def _load_metadata(store: Any, url: str) -> OAuthMetadata | None:
    data = await store.get(key=url, collection=_METADATA)
    return OAuthMetadata.model_validate(data) if data else None


async def sign_in(entry: ServerEntry, workspace: Path) -> list[str]:
    """Sign in to a server reached by URL, in a browser; its tools once in. A sign-in
    from before is forgotten first, so this always signs in anew."""
    url = _url_of(entry, workspace)
    await sign_out(entry, workspace)
    store = _token_store()
    oauth = _BrowserSignIn(url, client_name="Makker", token_storage=store)
    config = {**expand(entry, workspace), "auth": oauth}
    async with Client(_transport(entry, config, None)) as client:
        tools = [tool.name for tool in await client.list_tools()]
    if (metadata := oauth.context.oauth_metadata) is not None:
        await store.put(key=url, value=metadata.model_dump(mode="json"), collection=_METADATA)
    return tools


async def sign_out(entry: ServerEntry, workspace: Path) -> bool:
    """Forget a server's sign-in; whether there was one."""
    url = _url_of(entry, workspace)
    store = _token_store()
    tokens = TokenStorageAdapter(store, url)
    had = await tokens.get_tokens() is not None
    await tokens.clear()
    await store.delete(key=url, collection=_METADATA)
    return had


def _url_of(entry: ServerEntry, workspace: Path) -> str:
    url = expand(entry, workspace).get("url")
    if not url:
        raise McpConfigError(
            f"{entry.name} is a program, not a URL: there is nothing to sign in to"
        )
    return str(url).rstrip("/")


def _log_to(log_file: Path | None) -> Callable[[Any], Any]:
    """A handler that appends what a server logs to its log file."""

    async def handle(message: Any) -> None:
        if log_file is None:
            return
        data = message.data
        text = data if isinstance(data, str) else json.dumps(data, default=str)
        with contextlib.suppress(OSError), log_file.open("a", encoding="utf-8") as out:
            out.write(f"[{message.level}] {text}\n")

    return handle


def _timed_out(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or "timed out" in str(exc).lower()


def _reason(exc: BaseException, log_file: Path | None) -> str:
    """Why a server failed, in a line: the error, and the last thing it printed."""
    if isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    text = " ".join(str(exc).split()) or type(exc).__name__
    if len(text) > 200:
        text = text[:199] + "…"
    last = _last_line(log_file)
    return f"{text}; it printed: {last}" if last and last not in text else text


def _last_line(log_file: Path | None) -> str:
    if log_file is None:
        return ""
    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    last = next((line.strip() for line in reversed(lines) if line.strip()), "")
    return last[:200]


# ---------------------------------------------------------------------------
# One tool


class McpTool(StructuredTool):
    """An MCP server's tool, bound to a session.

    Notes the id of the call in progress, so a picture the call returns is
    recorded against it (the transcript shows it under its call).
    """

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        call_id = input.get("id") if isinstance(input, dict) else None
        token = _CALL_ID.set(call_id if isinstance(call_id, str) else None)
        try:
            return await super().ainvoke(input, config, **kwargs)
        finally:
            _CALL_ID.reset(token)


def bind_tool(
    base: StructuredTool, server: str, tool: str, session: Session, tools: Sequence[str] = ()
) -> BaseTool:
    """``base`` (from ``as_langchain_tool``) as the tool the model calls, one of ``tools``.

    Named ``mcp__<server>__<tool>``. Its result is shaped for every model and
    surface: text alone is a string, so it can be moved out of the context like
    any other long result; a picture is saved for the user and shrunk for the
    model; a link becomes a line of text.
    """
    inner = base.coroutine
    assert inner is not None
    caption = f"{server}: {tool}"

    async def call(**arguments: Any) -> tuple[Any, Any]:
        try:
            blocks, artifact = await inner(**arguments)
            content = shape_result(
                blocks, artifact, session=session, caption=caption, tool_call_id=_CALL_ID.get()
            )
        except ToolException:
            raise
        except Exception as exc:
            # A transport failure or content that cannot be converted or saved: the
            # model sees it as a failed call and the turn goes on.
            raise ToolException(f"{caption} failed: {_reason(exc, None)}") from exc
        return content, artifact

    return McpTool(
        name=mcp_tool_name(server, tool, tools),
        description=base.description,
        args_schema=base.args_schema,
        coroutine=call,
        response_format="content_and_artifact",
        metadata=base.metadata,
        handle_tool_error=_tool_error,
    )


def _tool_error(error: ToolException) -> str:
    """A failed call as text: the server's own words, without picture data."""
    blocks = getattr(error, "tool_content", None)
    if blocks:
        text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        # A call the server refused (a wrong argument, say): LangChain names the code only.
        if isinstance(error.__cause__, MCPError) and (why := error.__cause__.error.message):
            text = f"{text} {why}".strip()
        if text:
            return text
    return str(error) or "The tool failed and said nothing more."


def shape_result(
    blocks: Sequence[Mapping[str, Any]],
    artifact: Mapping[str, Any] | None,
    *,
    session: Session,
    caption: str,
    tool_call_id: str | None,
) -> str | list[dict[str, Any]]:
    """An MCP result as the model sees it.

    Text only: a plain string. A picture: saved under the session's artifacts
    (every surface shows it), and a copy no larger than the model needs. A link
    or a file: a line saying what and where. No content at all: the structured
    result as JSON.
    """
    texts: list[str] = []
    images: list[dict[str, Any]] = []
    for block in blocks:
        kind = block.get("type")
        if kind == "text":
            texts.append(str(block.get("text") or ""))
        elif kind in ("image", "file") and block.get("base64"):
            texts.append(_keep(block, images, session, caption, tool_call_id))
        elif block.get("url"):
            mime = block.get("mime_type")
            texts.append(f"[{'picture' if kind == 'image' else 'resource'}: {block['url']}]")
            if mime:
                texts[-1] = texts[-1][:-1] + f" ({mime})]"
        else:
            texts.append(f"[a {kind or 'content'} block Makker cannot show]")
    if not blocks and artifact and artifact.get("structured_content") is not None:
        texts.append(json.dumps(artifact["structured_content"], ensure_ascii=False, indent=1))
    text = "\n".join(t for t in texts if t).strip()
    if not images:
        return text or "(The tool returned nothing.)"
    return [{"type": "text", "text": text}, *images] if text else images


# The pictures from a server that are shown. Anything else it sends, HTML and SVG
# among them, could run script in the web UI, so it is saved and not shown.
_SHOWN = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


def _keep(
    block: Mapping[str, Any],
    images: list[dict[str, Any]],
    session: Session,
    caption: str,
    tool_call_id: str | None,
) -> str:
    """Save a picture or file the server sent; the line the model reads about it."""
    import base64
    import binascii

    mime = str(block.get("mime_type") or "application/octet-stream")
    try:
        data = base64.b64decode(str(block["base64"]), validate=False)
    except (binascii.Error, ValueError):
        return "[a picture that could not be read]"
    shown = mime in _SHOWN
    try:
        rel = save_picture(
            session,
            data,
            mime=mime,
            caption=caption,
            tool_call_id=tool_call_id,
            stem="mcp",
            show=shown,
        )
    except OSError as exc:
        return f"[a {mime} file that could not be saved: {exc}]"
    where = agent_path(session, session.output_dir / rel)
    if block.get("type") != "image" or not shown:
        return f"[{mime} file saved at {where}]"
    try:
        images.append(model_image_block(data))
    except Exception:
        return f"[picture saved at {where}; it could not be shown to you]"
    return saved_note(session, rel)
