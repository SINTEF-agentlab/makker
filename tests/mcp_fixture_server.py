"""A small MCP server for the tests: in-process (``build``) or over stdio (run it).

Run as a program (``python mcp_fixture_server.py``) it serves over stdin/stdout,
which is how Makker starts a user's server. ``FIXTURE_DELAY`` makes it wait that
many seconds before it starts, for the start budget; ``FIXTURE_PRINT`` is a line
it prints on stderr first, for the reason a failed start gives.
"""

from __future__ import annotations

import asyncio
import io
import os
import sys
import time

from mcp import MCPError
from mcp.server.mcpserver import Context, Image, MCPServer


def build() -> MCPServer:
    server = MCPServer("fixture", instructions="Use echo to repeat text.")

    @server.tool()
    def echo(text: str) -> str:
        """Repeat text."""
        return text

    @server.tool()
    def picture(width: int = 2000, height: int = 1000) -> Image:
        """A red picture."""
        from PIL import Image as Pil

        buf = io.BytesIO()
        Pil.new("RGB", (width, height), "red").save(buf, "PNG")
        return Image(data=buf.getvalue(), format="png")

    @server.tool()
    def broken() -> str:
        """Always fails."""
        raise ValueError("it broke")

    @server.tool()
    def refuses() -> str:
        """Answers with a protocol error."""
        raise MCPError(-32602, "unknown field: colour")

    @server.tool()
    def numbers() -> dict[str, int]:
        """Structured output."""
        return {"one": 1, "two": 2}

    @server.tool()
    async def slow(seconds: float) -> str:
        """Sleep, then answer."""
        await asyncio.sleep(seconds)
        return "slept"

    @server.tool()
    async def count(to: int, ctx: Context) -> str:
        """Count, reporting each step as progress."""
        for step in range(1, to + 1):
            await ctx.report_progress(step, to, f"step {step}")
        return "counted"

    @server.tool()
    def pid() -> int:
        """The server's process id."""
        return os.getpid()

    @server.tool()
    def crash() -> str:
        """End the program in the middle of a call."""
        print("out of memory", file=sys.stderr, flush=True)
        os._exit(3)

    @server.tool()
    def workdir() -> str:
        """Where the server runs."""
        return os.getcwd()

    @server.tool()
    def env(name: str) -> str:
        """An environment variable the server sees."""
        return os.environ.get(name, "<unset>")

    return server


if __name__ == "__main__":
    if note := os.environ.get("FIXTURE_PRINT"):
        print(note, file=sys.stderr, flush=True)
    if os.environ.get("FIXTURE_EXIT"):
        sys.exit(3)
    time.sleep(float(os.environ.get("FIXTURE_DELAY", "0")))
    build().run("stdio")
