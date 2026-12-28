"""Canaries over the private upstream surface Makker deliberately touches.

A failure here means an upstream bump moved something we compose with. Some
contacts degrade gracefully at runtime; others can break request construction.
These tests make the change fail loudly at test time, with a map of what to fix.
"""

from __future__ import annotations


def test_summarization_engine_private_methods_still_exist() -> None:
    from deepagents.middleware.summarization import SummarizationMiddleware

    from makker.agent.summarization import _ENGINE_METHODS, manual_compaction_available

    missing = [name for name in _ENGINE_METHODS if not hasattr(SummarizationMiddleware, name)]
    assert manual_compaction_available(), (
        f"deepagents no longer exposes {missing}; manual /compact degrades to "
        "'unavailable' at runtime. Recompose agent/summarization.py against the "
        "new engine."
    )


def test_deepagents_validate_path_still_patchable() -> None:
    import deepagents.backends.utils as backend_utils
    from deepagents.middleware import _skill_tools
    from deepagents.middleware import filesystem as fs_middleware

    for module in (backend_utils, fs_middleware, _skill_tools):
        assert callable(getattr(module, "validate_path", None)), (
            f"{module.__name__} no longer binds validate_path; the real-path shim in "
            "agent/real_paths.py misses it, and relative paths may land at '/'. "
            "Re-point the patch."
        )


def test_shell_guard_keeps_upstream_cancellation_cleanup() -> None:
    from deepagents.backends import LocalShellBackend

    from makker.agent.backend import WorkspaceShellBackend

    assert callable(getattr(LocalShellBackend, "_execute", None)), (
        "LocalShellBackend no longer routes commands through _execute; the shell "
        "julia guard in agent/backend.py no longer runs. Re-point it."
    )
    assert WorkspaceShellBackend.execute is LocalShellBackend.execute, (
        "Overriding execute makes LocalShellBackend skip killing a cancelled "
        "command; keep the guard on _execute."
    )


def test_the_shell_tool_still_starts_commands_with_popen() -> None:
    import inspect

    from deepagents.backends import local_shell

    assert "subprocess.Popen(" in inspect.getsource(local_shell.LocalShellBackend._execute), (
        "LocalShellBackend starts commands in another way; on Windows agent/backend.py "
        "no longer has their output read as UTF-8. Re-point it."
    )


def test_deepagents_harness_profile_resolver_still_exists() -> None:
    from deepagents.profiles.harness import harness_profiles

    assert hasattr(harness_profiles, "_harness_profile_for_model"), (
        "deepagents moved _harness_profile_for_model; tests/test_builder.py "
        "asserts profile resolution through it."
    )


def test_execute_description_still_says_sandbox() -> None:
    from makker.agent.builder import EXECUTE_ON_THE_MACHINE

    assert "isolated sandbox" not in EXECUTE_ON_THE_MACHINE, (
        "deepagents reworded execute's description; agent/builder.py replaces its "
        "'in an isolated sandbox' phrase and no longer finds it."
    )


def test_openrouter_message_serialization_hook_still_exists() -> None:
    from langchain_openrouter import ChatOpenRouter

    hook = getattr(ChatOpenRouter, "_create_message_dicts", None)
    assert callable(hook), "Update agent/openrouter.py against the new serialization path."


async def test_the_stream_has_the_parts_turns_reads_and_the_fakes_copy(tmp_path) -> None:
    from makker.agent.builder import build_agent
    from makker.lab import fakes
    from makker.session import Session

    async def observe(agent) -> list[tuple]:
        """The parts a turn reads (see ``_TurnReader``), without ids and extra metadata."""

        seen = []
        async for part in agent.astream(
            {"messages": [{"role": "user", "content": "go"}]},
            {"configurable": {"thread_id": "t"}},
            stream_mode=["messages", "custom", "values"],
            version="v2",
        ):
            data = part["data"]
            if part["type"] == "messages":
                message, metadata = data
                calls = [
                    (c["name"], c["id"], c["args"]) for c in getattr(message, "tool_calls", ())
                ]
                data = (type(message).__name__, message.content, calls, metadata["langgraph_node"])
            elif part["type"] == "values":
                data = [type(m).__name__ for m in data["messages"]], part["interrupts"]
            if (part["type"], data) not in seen:  # a step can leave the conversation as it was
                seen.append((part["type"], data))
        return seen

    args = {"code": "2 + 2"}
    ask = fakes.scripted_tool_call(tool_name="run_julia", args=args, tool_call_id="j1")
    session = Session.create(
        julia=fakes.FakeJulia(answers={"2 + 2": "4"}, stream_chunks=["progress\n"]),
        state_root=tmp_path,
    )
    try:
        model = fakes.make_scripted_model([ask, fakes.scripted_final("Done: 4")])
        agent, _ = build_agent(session, model=model)
        real = await observe(agent)
    finally:
        session.finalize()

    copied = fakes.tool_call_parts(
        tool_name="run_julia", tool_call_id="j1", args=args, output="4", final_text="Done: 4"
    )
    copied.insert(3, fakes.tool_part("delta", "run_julia", "j1", content="progress\n"))
    fake = await observe(fakes.ScriptedAgent(copied))
    # A turn begins with the conversation as it was, which the fakes leave out.
    assert real[0][1] == (["HumanMessage"], ())
    assert real[1:] == fake, (
        "The graph streams something else than agent/turns.py reads. Update its "
        "_TurnReader, then the parts lab/fakes.py makes."
    )


def test_a_subagents_run_still_names_its_task_call() -> None:
    import inspect

    from deepagents.middleware import subagents

    assert "lc_subagent_tool_call_id" in inspect.getsource(subagents), (
        "deepagents no longer puts the `task` call's id in a subagent's run config; what "
        "subagents do is recorded as the agent's own. Update trace/subagents.py::current_task."
    )
