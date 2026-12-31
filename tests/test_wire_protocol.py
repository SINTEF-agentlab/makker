"""Tests for the server wire protocol and the shared HITL decision helpers."""

from __future__ import annotations

from langchain_core.messages import AIMessage

from makker.agent.approval import (
    SUPPORTED_APPROVAL_DECISIONS,
    allowed_decisions_for_interrupt,
    build_resume_payload,
    pending_allowed_decisions,
)
from makker.agent.turns import (
    TurnCompaction,
    TurnInterrupt,
    TurnNote,
    TurnReasoningDelta,
    TurnTextDelta,
    TurnTextEnd,
    TurnToolEvent,
)
from makker.interfaces.server import protocol
from makker.tool_labels import tool_label

# --- to_wire: streamed events ---------------------------------------------


def test_text_chunk_wire() -> None:
    assert protocol.to_wire(TurnTextDelta(text="hello")) == {
        "type": "text",
        "text": "hello",
    }


def test_empty_text_chunk_is_skipped() -> None:
    assert protocol.to_wire(TurnTextDelta(text="")) is None
    assert protocol.to_wire(TurnTextEnd()) is None


def test_reasoning_delta_wire() -> None:
    assert protocol.to_wire(TurnReasoningDelta(text="thinking")) == {
        "type": "reasoning",
        "text": "thinking",
    }


def test_empty_reasoning_is_skipped() -> None:
    assert protocol.to_wire(TurnReasoningDelta(text="")) is None


def test_tool_event_wire() -> None:
    event = TurnToolEvent(
        event="finished",
        tool_name="run_julia",
        tool_call_id="abc",
        args={"code": "1+1"},
        content="2",
    )
    assert protocol.to_wire(event) == {
        "type": "tool",
        "event": "finished",
        "name": "run_julia",
        "label": "Julia",  # tool_label("run_julia")
        "tool_call_id": "abc",
        "args": {"code": "1+1"},
        "content": "2",
    }


def test_compaction_wire() -> None:
    payload = {"summarized": 16, "kept": 3, "offloaded": True, "manual": False, "cutoff": 16}
    note = TurnCompaction(text="Context compacted.", payload=payload)
    assert protocol.to_wire(note) == {"type": "compaction", "text": "Context compacted.", **payload}


def test_note_wire_and_replay() -> None:
    """A turn that ended with no reply shows the same line live and reopened."""
    from makker.interfaces.server.replay import replay_events
    from makker.lab.fakes import make_event
    from makker.trace import schema

    live = protocol.to_wire(TurnNote(text=schema.NO_REPLY_NOTE))
    assert live == {"type": "note", "text": schema.NO_REPLY_NOTE}
    assert replay_events([make_event(1, schema.TURN_NO_REPLY, {})], "s1") == [live]


def test_where_a_repl_began_anew_is_replayed_as_it_was_sent_live() -> None:
    from makker.interfaces.server.replay import replay_events
    from makker.lab.fakes import make_event
    from makker.trace import schema

    live = protocol.repl_start_to_wire("Julia")
    assert live == {"type": "repl_start", "name": "Julia"}
    events = [
        make_event(1, schema.REPL_RESTART, {"name": "Julia"}),
        # A session opened again from disk: both REPLs begin anew.
        make_event(2, schema.SESSION_RESUME, {"session_id": "s1", "plugins": []}),
    ]
    one, every = replay_events(events, "s1")
    assert one.pop("at") > 0 and every.pop("at") > 0
    assert one == live and every == {"type": "repl_start", "name": None}


def test_a_note_said_for_the_user_is_not_replayed_as_theirs() -> None:
    from makker.interfaces.server.replay import replay_events
    from makker.lab.fakes import make_event
    from makker.trace import schema

    events = [
        make_event(1, schema.MESSAGE_USER, {"content": "Plot it."}),
        make_event(2, schema.MESSAGE_USER, {"content": "[harness] Jobs that ended", "note": True}),
    ]
    assert [m["text"] for m in replay_events(events, "s1")] == ["Plot it."]


def test_unknown_event_is_none() -> None:
    assert protocol.to_wire(object()) is None


# --- end-of-turn / out-of-band serializers --------------------------------


def test_interrupt_wire() -> None:
    value = {
        "action_requests": [
            {"name": "execute", "args": {"command": "ls"}, "description": "run ls"},
        ],
        "review_configs": [
            {"action_name": "execute", "allowed_decisions": ["approve", "reject"]},
        ],
    }
    wire = protocol.interrupt_to_wire(TurnInterrupt(interrupt_id="i1", value=value))
    body = wire["actions"][0].pop("body")
    assert "```" in body and "ls" in body  # the TUI card body rides along per action
    assert wire == {
        "type": "interrupt",
        "interrupt_id": "i1",
        "actions": [
            {
                "name": "execute",
                "label": tool_label("execute"),
                "args": {"command": "ls"},
                "description": "run ls",
            }
        ],
        "allowed_decisions": ["approve", "reject"],
        "allowlist": [],  # shell approvals are one-off — no "always allow"
        "questions": [],
    }


def test_interrupt_wire_carries_what_the_policy_offers_to_always_allow() -> None:
    # The session's policy decides the offer (file edits in the workspace); the
    # wire carries it so a front end can show the button.
    value = {
        "action_requests": [{"name": "write_file", "args": {"file_path": "a.jl"}}],
        "review_configs": [
            {"action_name": "write_file", "allowed_decisions": ["approve", "reject"]}
        ],
    }
    interrupt = TurnInterrupt(interrupt_id="i2", value=value)
    assert protocol.interrupt_to_wire(interrupt)["allowlist"] == []
    wire = protocol.interrupt_to_wire(interrupt, always_allow=frozenset({"file_edits"}))
    assert wire["allowlist"] == ["file_edits"]


def test_context_wire_carries_the_meter() -> None:
    meter = {"used": 24, "window": 1000, "compact_at": 850, "estimated": False}
    assert protocol.context_to_wire(meter) == {"type": "context", **meter}
    assert protocol.context_to_wire(None) == {"type": "context"}


def test_turn_end_wire() -> None:
    assert protocol.turn_end_to_wire([AIMessage(content="done")]) == {
        "type": "turn_end",
        "text": "done",
    }


def test_artifact_wire() -> None:
    payload = {
        "mime": "image/png",
        "caption": "fig",
        "slot": "s",
        "format": "png",
        "path": "artifacts/x.png",
        "tool_call_id": "call-1",
        "kind": "snapshot",
        "linked_from": "/work/x.png",
    }
    assert protocol.artifact_to_wire(payload, url="/sessions/1/artifacts/x.png") == {
        "type": "artifact",
        "url": "/sessions/1/artifacts/x.png",
        "mime": "image/png",
        "kind": "snapshot",
        "source": "/work/x.png",
        "caption": "fig",
        "slot": "s",
        "format": "png",
        "tool_call_id": "call-1",
    }


def test_viz_and_ui_wire() -> None:
    assert protocol.viz_to_wire("http://x/viz", title="T") == {
        "type": "viz",
        "url": "http://x/viz",
        "title": "T",
        "kind": "plot",
        "poster": None,
        "slot": None,
        "live": False,
        "record": None,
        "width": None,
        "height": None,
        "tool_call_id": None,
    }
    assert protocol.viz_to_wire(
        "http://x/r.html",
        title="R",
        kind="report",
        poster="http://x/p.png",
        slot="report",
        live=True,
        record="artifacts/r.png",
        width=1600,
        height=900,
    ) == {
        "type": "viz",
        "url": "http://x/r.html",
        "title": "R",
        "kind": "report",
        "poster": "http://x/p.png",
        "slot": "report",
        "live": True,
        "record": "artifacts/r.png",
        "width": 1600,
        "height": 900,
        "tool_call_id": None,
    }
    assert protocol.popout_ready_to_wire("artifacts/r.png", "/live/s/viz/r--pop1") == {
        "type": "popout_ready",
        "record": "artifacts/r.png",
        "url": "/live/s/viz/r--pop1",
        "error": None,
    }
    assert protocol.ui_command("set_param", {"p": 2}) == {
        "type": "ui",
        "action": "set_param",
        "payload": {"p": 2},
    }
    assert protocol.ui_command("noop") == {"type": "ui", "action": "noop", "payload": {}}


# --- shared HITL helpers (now in agent.approval) ---------------------------


def _interrupt(value: dict) -> TurnInterrupt:
    return TurnInterrupt(interrupt_id="i", value=value)


def test_allowed_decisions_intersect_across_actions() -> None:
    value = {
        "action_requests": [{"name": "execute"}, {"name": "write_file"}],
        "review_configs": [
            {"action_name": "execute", "allowed_decisions": ["approve", "reject"]},
            {
                "action_name": "write_file",
                "allowed_decisions": ["approve", "reject", "respond"],
            },
        ],
    }
    assert allowed_decisions_for_interrupt(value) == frozenset({"approve", "reject"})


def test_allowed_decisions_default_for_malformed() -> None:
    assert allowed_decisions_for_interrupt(None) == SUPPORTED_APPROVAL_DECISIONS


def test_pending_allowed_decisions_empty() -> None:
    assert pending_allowed_decisions([]) == frozenset()


def test_pending_allowed_decisions_intersect_across_interrupts() -> None:
    a = _interrupt(
        {
            "action_requests": [{"name": "execute"}],
            "review_configs": [
                {"action_name": "execute", "allowed_decisions": ["approve", "reject"]}
            ],
        }
    )
    b = _interrupt(
        {
            "action_requests": [{"name": "write_file"}],
            "review_configs": [{"action_name": "write_file", "allowed_decisions": ["approve"]}],
        }
    )
    assert pending_allowed_decisions([a, b]) == frozenset({"approve"})


def test_build_resume_payload_one_decision_per_action() -> None:
    interrupt = TurnInterrupt(
        interrupt_id="i9",
        value={"action_requests": [{"name": "execute"}, {"name": "execute"}]},
    )
    assert build_resume_payload([interrupt], {"type": "approve"}) == {
        "i9": {"decisions": [{"type": "approve"}, {"type": "approve"}]}
    }


def test_build_resume_payload_copies_are_independent() -> None:
    interrupt = TurnInterrupt(
        interrupt_id="i9",
        value={"action_requests": [{"name": "execute"}, {"name": "execute"}]},
    )
    decisions = build_resume_payload([interrupt], {"type": "reject"})["i9"]["decisions"]
    decisions[0]["message"] = "x"
    assert "message" not in decisions[1]


def test_interrupt_wire_carries_the_edit_diff(tmp_path, monkeypatch) -> None:
    """A file edit's approval body shows the on-disk diff, browser and terminal alike."""
    from makker import paths

    monkeypatch.setattr(paths, "workspace_root", lambda: tmp_path)
    (tmp_path / "a.jl").write_text("x = 1\n", encoding="utf-8")
    value = {
        "action_requests": [
            {
                "name": "edit_file",
                "args": {"file_path": "a.jl", "old_string": "x = 1", "new_string": "x = 2"},
            }
        ],
        "review_configs": [{"action_name": "edit_file", "allowed_decisions": ["approve"]}],
    }
    wire = protocol.interrupt_to_wire(TurnInterrupt(interrupt_id="i3", value=value))
    body = wire["actions"][0]["body"]
    assert "-x = 1" in body and "+x = 2" in body  # a real unified diff, not an arg dump


def test_replayed_tool_events_say_when_they_happened() -> None:
    """A live step is timed by the page as its events arrive; a replayed one has
    only the record's times to say how long it took."""
    from makker.interfaces.server.replay import replay_events
    from makker.lab.fakes import make_event
    from makker.trace import schema

    events = [
        make_event(1, schema.TOOL_CALL, {"id": "c1", "name": "run_julia", "args": {"code": "1"}}),
        make_event(
            31, schema.TOOL_RESULT, {"tool_call_id": "c1", "name": "run_julia", "content": "1"}
        ),
    ]
    requested, finished = replay_events(events, "s1")
    assert (requested["event"], finished["event"]) == ("requested", "finished")
    assert finished["at"] - requested["at"] == 30_000


def test_a_failed_plot_recorded_before_failures_had_a_status_replays_as_failed() -> None:
    """Older sessions recorded a plot tool's "ERROR: …" reply with a success
    status; it still replays as a failure, and other tools' text is not read."""
    from makker.interfaces.server.replay import replay_events
    from makker.lab.fakes import make_event
    from makker.trace import schema

    def result(cid: str, name: str, content: str, status: str = "success") -> object:
        payload = {"tool_call_id": cid, "name": name, "content": content, "status": status}
        return make_event(2, schema.TOOL_RESULT, payload)

    events = [
        result("old", "plot_julia", "ERROR: size must be two numbers"),
        result("new", "plot_julia", "ERROR: size must be two numbers", "error"),
        result("ok", "plot_julia", "Figure shown"),
        result("shell", "execute", "ERROR: printed by a script that succeeded"),
    ]
    assert [w["event"] for w in replay_events(events, "s1")] == [
        "error",
        "error",
        "finished",
        "finished",
    ]


def test_what_a_subagent_does_is_sent_with_the_call_it_works_for() -> None:
    """Live it is a message of its own, so that no client takes it for the agent's."""
    from makker.agent.turns import TurnSubagentEvent
    from makker.lab.fakes import make_event
    from makker.trace import schema

    def wire(kind: str, payload: dict) -> dict | None:
        return protocol.to_wire(TurnSubagentEvent("t1", make_event(1, kind, payload)))

    call = {"id": "c1", "name": "run_julia", "args": {"code": "1"}}
    sent = wire(schema.TOOL_CALL, call)
    assert sent is not None and (sent["type"], sent["task"]) == ("subagent", "t1")
    message = sent["message"]
    assert (message["event"], message["label"], message["args"]) == (
        "requested",
        "Julia",
        {"code": "1"},
    )
    assert "at" not in message  # the page times a live event as it arrives
    failed = {"tool_call_id": "c1", "name": "run_julia", "content": "no", "status": "error"}
    ended = wire(schema.TOOL_RESULT, failed)
    assert ended is not None and ended["message"]["event"] == "error"
    said = wire(schema.MESSAGE_ASSISTANT, {"content": "Two wells."})
    assert said is not None
    assert said["message"] == {"type": "assistant", "text": "Two wells."}
    assert wire(schema.MESSAGE_ASSISTANT, {"content": " "}) is None
    assert wire(schema.MODEL_USAGE, {"input_tokens": 1}) is None
