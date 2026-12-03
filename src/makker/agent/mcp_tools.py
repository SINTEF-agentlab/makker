"""The tools of the MCP servers a user added, for Makker's agent.

``McpHub`` holds one FastMCP client per server for the life of a session:
servers keep state per connection (a viewer remembers what it last showed), and
starting a program per call would be slow. Each server's tools become one
``Capability`` named ``mcp:<server>``, so they join the agent the way any other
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
import warnings
from collections.abc import Callable, Mapping, Sequence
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

from fastmcp import Client
from fastmcp.client.transports import SSETransport, StdioTransport, StreamableHttpTransport
from mcp import types as mcp_types

from makker import __version__
from makker.agent.capabilities import Capability
from makker.agent.pictures import model_image_block, save_picture
from makker.agent.tools import live_output_writer
from makker.mcp_servers import (
    CONNECTED,
    FAILED,
    NOT_CONFIGURED,
    ServerEntry,
    ServerStatus,
    expand,
    held_back,
    mcp_tool_name,
    safe_server_name,
    tool_filter,
    transport_of,
)
from makker.paths import workspace_root
from makker.session import Session

# FastMCP gives its own logger a terminal handler on import, which would write
# over the TUI. What a server says goes to its log file instead (``_log_to``).
_fastmcp_log = logging.getLogger("fastmcp")
_fastmcp_log.handlers.clear()
_fastmcp_log.addHandler(logging.NullHandler())
_fastmcp_log.propagate = False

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
                    calls = _LiveProgress(client)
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
                reason = f"no answer within {self._budget:.0f} s" if _timed_out(exc) else None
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

    def capabilities(self) -> list[Capability]:
        """One layer per connected server: its tools, and its instructions."""
        layers = []
        for server in self._servers:
            if server.status.state != CONNECTED:
                continue
            name = server.entry.name
            factories = tuple(_factory(base, name, tool) for tool, base in server.tools)
            fragment = ""
            if server.instructions:
                text = server.instructions
                if len(text) > INSTRUCTIONS_MAX:
                    text = text[:INSTRUCTIONS_MAX].rstrip() + " [...]"
                fragment = f"## {name} (MCP server)\n\n{text}"
            layers.append(Capability(name=f"mcp:{name}", tools=factories, prompt_fragment=fragment))
        return layers


def _factory(base: StructuredTool, server: str, tool: str) -> Callable[[Session], BaseTool]:
    return lambda session: bind_tool(base, server, tool, session)


def _schema_tokens(tools: Sequence[tuple[str, StructuredTool]]) -> int:
    """About how many tokens the tools' names, descriptions and arguments take."""
    text = sum(
        len(name) + len(base.description) + len(json.dumps(base.args_schema, default=str))
        for name, base in tools
    )
    return text // 4


class _LiveProgress:
    """The client as ``as_langchain_tool`` calls it, with each call's progress shown
    as that call's live output (a server reports it as it works)."""

    def __init__(self, client: Client) -> None:
        self._client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    async def __aenter__(self) -> _LiveProgress:
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._client.__aexit__(*exc)

    async def call_tool(self, name: str, arguments: Any = None, **kwargs: Any) -> Any:
        writer = live_output_writer()
        if writer is not None:
            kwargs.setdefault("progress_handler", _progress_to(writer))
        return await self._client.call_tool(name, arguments, **kwargs)


def _progress_to(writer: Callable[[str], None]) -> Callable[..., Any]:
    async def report(progress: float, total: float | None, message: str | None) -> None:
        done = f"{progress:g}/{total:g}" if total else f"{progress:g}"
        writer(f"{message} ({done})\n" if message else f"{done}\n")

    return report


def _replace(status: ServerStatus, **changes: Any) -> ServerStatus:
    return replace(status, **changes)


def _transport(entry: ServerEntry, config: Mapping[str, Any], log_file: Path | None) -> Transport:
    """The FastMCP transport for an expanded entry."""
    if "url" in config:
        url = str(config["url"])
        headers = {str(k): str(v) for k, v in (config.get("headers") or {}).items()}
        # A token; never FastMCP's "oauth", which would open a browser from inside
        # a session.
        auth = config.get("auth")
        auth = auth if isinstance(auth, str) and auth != "oauth" else None
        if transport_of(config) == "sse":
            return SSETransport(url, headers=headers, auth=auth)
        return StreamableHttpTransport(url, headers=headers, auth=auth)
    env = {str(k): str(v) for k, v in (config.get("env") or {}).items()}
    return StdioTransport(
        command=str(config["command"]),
        args=[str(a) for a in config.get("args") or ()],
        env=env or None,
        cwd=config.get("cwd"),
        keep_alive=True,
        log_file=log_file,
    )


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


def bind_tool(base: StructuredTool, server: str, tool: str, session: Session) -> BaseTool:
    """``base`` (from ``as_langchain_tool``) as the tool the model calls.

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
        name=mcp_tool_name(server, tool),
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
    where = _shown(session.output_dir / rel)
    if block.get("type") != "image" or not shown:
        return f"[{mime} file saved at {where}]"
    try:
        images.append(model_image_block(data))
    except Exception:
        return f"[picture saved at {where}; it could not be shown to you]"
    return f"[picture shown to the user, saved at {where}]"


def _shown(path: Path) -> str:
    try:
        return path.relative_to(workspace_root()).as_posix()
    except ValueError:
        return path.as_posix()
