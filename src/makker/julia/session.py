"""Backend-agnostic abstraction over a persistent Julia runtime.

The Protocol stays minimal: ``eval``, ``reset``, and ``restart`` plus the async
context-manager lifecycle. Add methods only when a concrete caller needs them.
"""

from __future__ import annotations

from typing import Protocol

# The canonical result type lives with the kernel that produces it; re-exported
# here so the protocol and every consumer share one ``EvalResult`` identity.
from makker.kernel.result import EvalResult, OnChunk
from makker.paths import PACKAGE_ROOT

__all__ = ["FIGURES_JL", "EvalResult", "JuliaSession", "OnChunk"]

# Included into a session's Julia when it starts: what its code displays or
# ends a call with is saved as a picture, into the folder MAKKER_FIGURES names.
FIGURES_JL = PACKAGE_ROOT / "julia_runtime" / "figures.jl"


class JuliaSession(Protocol):
    """A persistent Julia runtime accessible via async tool calls."""

    async def __aenter__(self) -> JuliaSession: ...

    async def __aexit__(self, *exc_info: object) -> None: ...

    async def eval(self, code: str, on_chunk: OnChunk | None = None) -> EvalResult:
        """Evaluate ``code`` and return its result.

        ``on_chunk`` (optional) receives output fragments live as the eval
        produces them, for callers that stream the output to a UI. The returned
        ``EvalResult`` still carries the full cleaned output regardless.
        """
        ...

    async def reset(self) -> EvalResult:
        """Respawn a fresh Julia worker, clearing all state.

        A cooperative reset that talks to the running runtime; backends that
        can't reset should still return an ``EvalResult`` rather than raising.
        """
        ...

    async def restart(self, reason: str = "it was restarted") -> None:
        """Force the runtime down and start fresh, without relying on it responding.

        The hard recovery for when an evaluation can't be interrupted and the
        runtime is wedged (the TUI's cancel path). Unlike ``reset``, it must not
        depend on the current session being responsive. ``reason`` completes
        "Julia restarted because ...".
        """
        ...
