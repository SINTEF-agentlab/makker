"""Kernel edge cases: bounded eval buffers, capped tool results, discovery guards."""

from __future__ import annotations

import asyncio

from makker.kernel import JuliaKernel, KernelConfig
from makker.kernel.connection import (
    EVAL_BUFFER_HEAD,
    EVAL_BUFFER_TAIL,
    KernelConnection,
    PendingEval,
)


async def test_eval_output_buffer_keeps_head_and_tail() -> None:
    """A runaway print loop must not grow harness memory without bound."""
    conn = KernelConnection(asyncio.StreamReader(), asyncio.StreamReader())
    try:
        pending = conn.begin_eval(None)
        chunk = b"x" * (64 * 1024)
        total = 0
        for _ in range(12):  # 768 KiB, past the 512 KiB cap
            conn._route_output("stdout", chunk)
            total += len(chunk)
        assert len(pending.out) == EVAL_BUFFER_HEAD + EVAL_BUFFER_TAIL
        assert pending.omitted["stdout"] == total - (EVAL_BUFFER_HEAD + EVAL_BUFFER_TAIL)
        assert not pending.err  # the other stream is untouched
    finally:
        await conn.aclose()


async def test_build_result_notes_omitted_output() -> None:
    kernel = JuliaKernel(KernelConfig())
    loop = asyncio.get_running_loop()
    pending = PendingEval(1, loop.create_future(), loop.create_future())
    pending.out += b"the tail survived"
    pending.omitted["stdout"] = 12345

    result = kernel._build_result("ok", b"42", pending)

    assert "the tail survived" in result.output
    assert "12,345 bytes of stdout" in result.output
    assert "omitted" in result.output
