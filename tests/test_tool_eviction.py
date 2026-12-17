"""Large tool results are offloaded to the backend, not dumped into context.

The framework evicts an oversized tool result to ``/large_tool_results`` under
the backend's artifacts root and replaces it inline with a recoverable pointer.
That offload needs a writable artifacts root; this also guards that wiring,
which silently failed when it defaulted to the filesystem root ("/").
"""

from __future__ import annotations

import sys
from pathlib import Path

from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from makker.agent.builder import build_agent
from makker.julia.session import EvalResult
from makker.lab.fakes import (
    FakeJulia,
    make_scripted_model,
    scripted_final,
    scripted_tool_call,
)
from makker.python.session import PythonRepl
from makker.session import Session


async def test_large_tool_result_offloaded_to_backend(tmp_path: Path) -> None:
    # run_julia returns a result far above the ~80k-char eviction threshold.
    big = "x" * 120_000
    julia = FakeJulia(eval_handler=lambda code: EvalResult(output=big))
    session = Session.create(julia=julia, state_root=tmp_path)
    model = make_scripted_model(
        [
            scripted_tool_call(tool_name="run_julia", args={"code": "big()"}, tool_call_id="t1"),
            scripted_final("done"),
        ]
    )
    ckpt = session.state_dir / "checkpoints.sqlite"
    async with AsyncSqliteSaver.from_conn_string(str(ckpt)) as saver:
        agent, _ = build_agent(session, model=model, checkpointer=saver, approval_mode="auto")
        cfg = {"configurable": {"thread_id": session.session_id}}
        await agent.ainvoke({"messages": [HumanMessage(content="run it")]}, cfg)
        state = await agent.aget_state(cfg)

    results = [
        m for m in state.values["messages"] if isinstance(m, ToolMessage) and m.name == "run_julia"
    ]
    assert results
    inline = str(results[-1].content)
    # The dump is not inline; a recoverable pointer replaces it.
    assert len(inline) < len(big)
    assert "too large" in inline.lower()
    # The full result was written under the session's artifacts root.
    offloaded = list((session.state_dir / "large_tool_results").glob("*"))
    assert offloaded and any(big in p.read_text(encoding="utf-8") for p in offloaded)
    session.finalize()


_VERBOSE = """
class Verbose:
    def __repr__(self):
        rows = "\\n".join(f"row {i}" for i in range(1, 30_001))
        return f"Verbose result\\n{rows}\\nend of result"
Verbose()
"""


async def test_a_long_value_reaches_the_model_as_long_output_does(tmp_path: Path) -> None:
    # A call ending with a value that prints as about 300 KB: the model gets its
    # start and end, and the file holds all of it.
    repl = PythonRepl(tmp_path, prepare=lambda workspace: (Path(sys.executable), None))
    session = Session.create(julia=FakeJulia(), state_root=tmp_path / "state")
    session.python = repl
    model = make_scripted_model(
        [
            scripted_tool_call(tool_name="run_python", args={"code": _VERBOSE}, tool_call_id="t1"),
            scripted_final("done"),
        ]
    )
    ckpt = session.state_dir / "checkpoints.sqlite"
    try:
        async with AsyncSqliteSaver.from_conn_string(str(ckpt)) as saver:
            agent, _ = build_agent(session, model=model, checkpointer=saver, approval_mode="auto")
            cfg = {"configurable": {"thread_id": session.session_id}}
            await agent.ainvoke({"messages": [HumanMessage(content="run it")]}, cfg)
            state = await agent.aget_state(cfg)
    finally:
        await repl.aclose()

    inline = next(
        str(m.content)
        for m in state.values["messages"]
        if isinstance(m, ToolMessage) and m.name == "run_python"
    )
    assert len(inline) < 2_000
    assert "Verbose result" in inline and "end of result" in inline
    (saved,) = (session.state_dir / "large_tool_results").glob("*")
    assert str(saved.name) in inline
    text = saved.read_text(encoding="utf-8")
    assert "row 15000\n" in text and text.rstrip().endswith("row 30000\nend of result")
    session.finalize()
