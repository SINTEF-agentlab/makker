"""Tests for the markdown transcript renderer."""

from __future__ import annotations

from makker.lab.fakes import make_event
from makker.transcript import render_markdown


def test_render_full_turn(snapshot) -> None:
    events = [
        make_event(1, "session_start", {"session_id": "abc", "simulator": None}),
        make_event(2, "message_user", {"content": "what is 2+2?"}),
        make_event(3, "tool_call", {"name": "run_julia", "args": {"code": "2+2"}}),
        make_event(4, "tool_result", {"name": "run_julia", "content": "4"}),
        make_event(5, "message_assistant", {"content": "The answer is 4."}),
        make_event(6, "session_end", {"session_id": "abc"}),
    ]
    assert render_markdown(events) == snapshot


def test_render_skips_empty_assistant(snapshot) -> None:
    events = [
        make_event(1, "message_assistant", {"content": ""}),
        make_event(2, "message_assistant", {"content": "hello"}),
    ]
    md = render_markdown(events)
    assert md.count("## Assistant") == 1
    assert md == snapshot


def test_render_hitl_events(snapshot) -> None:
    events = [
        make_event(
            1,
            "hitl_request",
            {
                "interrupt_id": "abc",
                "value": {"action_requests": [{"name": "execute", "args": {"command": "ls -la"}}]},
            },
        ),
        make_event(
            2,
            "hitl_response",
            {
                "interrupt_id": "abc",
                "payload": {"decisions": [{"type": "approve"}]},
            },
        ),
    ]
    assert render_markdown(events) == snapshot


def test_render_artifact(snapshot) -> None:
    events = [
        make_event(
            1,
            "artifact",
            {
                "path": "artifacts/plot-abc.png",
                "mime": "image/png",
                "caption": "pressure",
            },
        ),
    ]
    assert render_markdown(events) == snapshot


def test_render_artifact_with_provenance(snapshot) -> None:
    events = [
        make_event(
            1,
            "artifact",
            {
                "path": "artifacts/comparison.png",
                "mime": "image/png",
                "caption": "Well rates",
                "slot": "comparison",
                "format": "png",
                "size_px": [900, 500],
                "source_code": "well_rates_figure(wd)",
            },
        ),
    ]
    assert render_markdown(events) == snapshot


def test_a_change_of_plugins_is_marked_and_the_header_names_the_list_at_the_end() -> None:
    from makker.transcript import render_html

    events = [
        make_event(1, "session_start", {"session_id": "abc", "plugins": ["pybamm"]}),
        make_event(2, "message_user", {"content": "run it in another simulator"}),
        make_event(
            3, "plugins", {"plugins": ["opm"], "added": "opm", "removed": None, "by": "user"}
        ),
    ]
    md = render_markdown(events)
    assert "- Plugins: `opm`" in md and "pybamm`" not in md
    assert "_Plugins: added opm by the user; now opm" in md
    html = render_html(events)
    assert "Session <code>abc</code> · opm ·" in html
    assert "Plugins: added opm by the user; now opm" in html
    assert "Raw payload" not in html


def test_a_subagents_steps_are_quoted_under_the_call_it_works_for() -> None:
    from makker.trace.schema import subagent_payload

    def did(second: int, task: str, code: str):
        call = {"id": code, "name": "run_julia", "args": {"code": code}}
        did = subagent_payload(task=task, kind="tool_call", payload=call)
        return make_event(second, "subagent", did)

    text = render_markdown(
        [
            make_event(1, "tool_call", {"id": "t1", "name": "task", "args": {"description": "A"}}),
            make_event(1, "tool_call", {"id": "t2", "name": "task", "args": {"description": "B"}}),
            did(2, "t2", "b"),
            did(3, "t1", "a"),
            make_event(4, "tool_result", {"tool_call_id": "t1", "name": "task", "content": "ok"}),
        ]
    )
    first, second = text.split("### Tool call · `task`")[1:]
    assert "> - `code` = 'a'" in first and "'b'" not in first
    assert "> - `code` = 'b'" in second
    assert "### Event" not in text


def test_a_result_with_a_fence_of_its_own_stays_in_its_block() -> None:
    from markdown_it import MarkdownIt

    text = "```julia\n1 + 1\n```\nand *more*"
    md = render_markdown([make_event(1, "tool_result", {"name": "read_file", "content": text})])
    (fence,) = [t for t in MarkdownIt().parse(md) if t.type == "fence"]
    assert fence.content == text + "\n"
