"""Renders the TUI against scripted stub agents."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from textual.widgets import Footer

from _tui import submit_prompt, wait_until_ready
from makker.agent.turns import (
    TurnReasoningDelta,
    TurnRunner,
    TurnSubagentEvent,
    TurnTextDelta,
    TurnToolEvent,
)
from makker.interfaces.tui import TUIApp
from makker.interfaces.tui.approval_menu import ApprovalMenu
from makker.interfaces.tui.prompt import PromptTextArea
from makker.interfaces.tui.steps import ArtifactLine
from makker.interfaces.tui.widgets import (
    ApprovalBlock,
    MessageBlock,
    PromptGuide,
    ToolBlock,
    WelcomeBlock,
)
from makker.lab.fakes import (
    ScriptedAgent,
    interrupt_agent,
    make_event,
    message_part,
    streaming_agent,
    tool_call_parts,
    tool_part,
    values_part,
)
from makker.session import Session
from makker.trace import schema
from makker.trace.schema import NO_REPLY_NOTE

_TRICKY_TOOL_NAME = "run_julia"
_TRICKY_TOOL_ID = "call_Wadq4EXSvtuKOjcPsMw7lxy9"
_TRICKY_OUTPUT = (
    "[ToolMessage(content='2', name='run_julia', "
    f"tool_call_id='{_TRICKY_TOOL_ID}', additional_kwargs={{}})]"
)
_TRICKY_ARGS = {"code": "[1, 2, 3] .+ 1"}


@pytest.fixture(autouse=True)
def _no_confirm_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    # Scripted key presses land at once; the grace test below turns it back on.
    monkeypatch.setattr(ApprovalMenu, "confirm_grace_seconds", 0.0)


def _async_return(value):
    """An async function returning ``value`` regardless of arguments (for stubs)."""

    async def _fn(*args, **kwargs):
        return value

    return _fn


def _stub_agent() -> ScriptedAgent:
    return ScriptedAgent(
        tool_call_parts(
            tool_name=_TRICKY_TOOL_NAME,
            tool_call_id=_TRICKY_TOOL_ID,
            args=_TRICKY_ARGS,
            output=_TRICKY_OUTPUT,
            final_text="Done. The answer is `[2, 3, 4]`.",
        )
    )


def _long_tool_agent() -> ScriptedAgent:
    # Must exceed the run_julia preview budget (see tool_display.is_expandable).
    long_output = "\n".join(f"line {index}" for index in range(60))
    return ScriptedAgent(
        tool_call_parts(
            tool_name="run_julia",
            tool_call_id="call_long_1",
            args={"code": "println(1)"},
            output=long_output,
            final_text="Done.",
        )
    )


def _julia_delta_agent() -> ScriptedAgent:
    human = HumanMessage(content="run")
    final = AIMessage(content="Done.")
    return ScriptedAgent(
        [
            tool_part("started", "run_julia", "call_delta_1", {"code": "run()"}),
            tool_part("delta", "run_julia", "call_delta_1", content="progress\n"),
            tool_part("delta", "run_julia", "call_delta_1", content="→ 42\n"),
            tool_part("finished", "run_julia", "call_delta_1", content="progress\n→ 42\n"),
            values_part([human, final]),
        ]
    )


def _long_message_agent() -> ScriptedAgent:
    human = HumanMessage(content="hello")
    final = AIMessage(
        content=(
            "In JutulDarcy/Jutul-style reservoir simulation, a multi-segment "
            "well represents the wellbore as a connected network of segments "
            "instead of a single lumped connection."
        )
    )
    return ScriptedAgent(
        [
            message_part(final),
            values_part([human, final]),
        ]
    )


async def test_chat_app_renders_brackety_tool_args_and_results(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "hello")


async def test_chat_app_launches_without_agent_and_blocks_turns(session: Session) -> None:
    # Launched without a model (e.g. a missing provider key): the app must still
    # come up, and a plain prompt is rejected with a hint rather than crashing.
    app = TUIApp(agent=None, session=session, model_label="openai:gpt-5.4-mini")
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "hello")
        notes = [
            block.content_text
            for block in app.query(MessageBlock)
            if block.border_title == "System"
        ]

    assert any("/model" in note for note in notes)


async def test_transcript_slash_command_writes_file(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await pilot.press(*list("/transcript"))
        await pilot.press("enter")
        await wait_until_ready(app)

    target = session.output_dir / "transcript.html"
    assert target.exists()
    assert "<!doctype html>" in target.read_text(encoding="utf-8")


async def test_chat_app_renders_approval_card_for_pending_interrupt(session: Session) -> None:
    app = TUIApp(agent=interrupt_agent(), session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        titles = [block.border_title for block in app.query(ApprovalBlock)]
        assert "Approval · Shell" in titles
        # The menu below the card is the single control surface; no extra note.
        assert app.query_one("#approval-menu", ApprovalMenu).visible


async def test_mode_changes_reach_the_policy_the_agent_reads(session: Session) -> None:
    # Shift+Tab and /approval-mode both set the host's one approval policy, which
    # the agent graph reads per tool call, so a change needs no rebuild to apply.
    app = TUIApp(agent=_stub_agent(), session=session, approval_mode="auto")
    async with app.run_test() as pilot:
        await pilot.press("shift+tab")
        assert app._host.approval_mode == "ask"
        await submit_prompt(pilot, "/approval-mode workspace")
        assert app._host.approval_mode == "workspace"
        assert app._host.agent is app._agent  # no rebuild


async def test_chat_app_approves_pending_interrupt(session: Session) -> None:
    agent = interrupt_agent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        await pilot.press("enter")  # confirm the default-selected "Approve"
        await wait_until_ready(app)

        titles = [block.border_title for block in app.query(MessageBlock)]
        assert "Assistant" in titles

    assert len(agent.resume_inputs) == 1
    assert agent.resume_inputs[0].resume == {"interrupt-1": {"decisions": [{"type": "approve"}]}}


async def test_an_enter_as_the_card_appears_answers_nothing(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ApprovalMenu, "confirm_grace_seconds", 60.0)
    agent = interrupt_agent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        await pilot.press("enter")
        assert agent.resume_inputs == []
        assert app.query_one("#approval-menu", ApprovalMenu).visible


async def test_cycling_modes_leaves_the_card_for_the_user(session: Session) -> None:
    # From "accept edits" back to "default" the cycle passes "auto", which must not
    # approve the shell command on screen. `/approval-mode auto` is the explicit way.
    agent = interrupt_agent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        await pilot.press("shift+tab", "shift+tab")
        assert app._host.approval_mode == "auto"
        assert agent.resume_inputs == []
        assert app.query_one("#approval-menu", ApprovalMenu).visible
        await submit_prompt(pilot, "/approval-mode auto")
        await wait_until_ready(app)

    assert agent.resume_inputs[0].resume == {"interrupt-1": {"decisions": [{"type": "approve"}]}}


async def test_chat_app_navigates_approval_menu_with_arrows(session: Session) -> None:
    agent = interrupt_agent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        menu = app.query_one("#approval-menu", ApprovalMenu)
        assert menu.visible
        assert len(menu._options) == 2
        await pilot.press("down", "enter")
        await wait_until_ready(app)

    assert len(agent.resume_inputs) == 1
    assert agent.resume_inputs[0].resume == {
        "interrupt-1": {"decisions": [{"type": "reject"}]},
    }


async def test_chat_app_replies_to_pending_interrupt_by_typing(session: Session) -> None:
    """Typing a message while approval is pending is the "No, and tell the agent
    what to do differently" path: it declines the action with the text as reason."""
    agent = interrupt_agent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        await submit_prompt(pilot, "use a safer command")
        await wait_until_ready(app)

    assert len(agent.resume_inputs) == 1
    assert agent.resume_inputs[0].resume == {
        "interrupt-1": {"decisions": [{"type": "reject", "message": "use a safer command"}]}
    }


async def test_typing_during_approval_previews_in_reject_option(session: Session) -> None:
    """As the user types, the reject option mirrors it ("No, <text>") and the
    selection moves to it, so the typed reply is visibly the optional reason for
    declining."""
    app = TUIApp(agent=interrupt_agent(), session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        menu = app.query_one("#approval-menu", ApprovalMenu)
        await pilot.press(*"use safer")
        await pilot.pause()
        assert menu._reply_preview == "use safer"
        assert menu._options[menu._index].decision["type"] == "reject"


async def test_chat_app_refuses_reply_when_only_approve_allowed(session: Session) -> None:
    """A request that allows neither reject nor respond can't take a typed reply;
    the user is pointed at the menu rather than the message being dropped."""
    agent = interrupt_agent(allowed_decisions=["approve"])
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        await submit_prompt(pilot, "some reply")
        await pilot.pause()

    assert agent.resume_inputs == []


async def test_chat_app_renders_streamed_julia_output(session: Session) -> None:
    app = TUIApp(agent=_julia_delta_agent(), session=session)

    async with app.run_test() as pilot:
        await submit_prompt(pilot, "run")

        tool_blocks = list(app.query(ToolBlock))
        assert len(tool_blocks) == 1
        assert "progress" in tool_blocks[0]._output
        assert "→ 42" in tool_blocks[0]._output


async def test_chat_app_toggles_all_tool_output(session: Session) -> None:
    app = TUIApp(agent=_long_tool_agent(), session=session)

    async with app.run_test() as pilot:
        await submit_prompt(pilot, "hello")

        tool_blocks = list(app.query(ToolBlock))
        assert len(tool_blocks) == 1
        assert tool_blocks[0].expandable is True
        assert tool_blocks[0]._expanded is False

        await pilot.press("ctrl+o")
        await wait_until_ready(app)

        assert app._tools_expanded is True
        assert all(block._expanded for block in app.query(ToolBlock))

        await pilot.press("ctrl+o")
        await wait_until_ready(app)

        assert app._tools_expanded is False
        assert not any(block._expanded for block in app.query(ToolBlock))


async def test_tui_streams_into_single_assistant_block(session: Session) -> None:
    app = TUIApp(agent=streaming_agent(), session=session)

    async with app.run_test() as pilot:
        await submit_prompt(pilot, "hello")

        assistant_blocks = [
            block for block in app.query(MessageBlock) if block.border_title == "Assistant"
        ]
        assert len(assistant_blocks) == 1
        assert assistant_blocks[0]._content == "Hello world"
        assert assistant_blocks[0]._stream is None


async def test_tui_layout_survives_terminal_resize(session: Session) -> None:
    app = TUIApp(agent=_long_tool_agent(), session=session)

    async with app.run_test(size=(120, 28)) as pilot:
        await submit_prompt(pilot, "hello")

        for width, height in ((84, 18), (110, 24), (72, 20)):
            await pilot.resize_terminal(width, height)
            await wait_until_ready(app)

        assert app.query_one("#status").size.height > 0
        assert app.query_one("#log").size.height > 0
        assert app.query_one("#prompt", PromptTextArea).size.width > 0
        assert app._resize_timer is None

        await pilot.press("ctrl+o")
        await wait_until_ready(app)

        tool_blocks = list(app.query(ToolBlock))
        assert len(tool_blocks) == 1
        assert tool_blocks[0].expandable is True


async def test_tui_reflows_wrapped_blocks_after_terminal_resize(session: Session) -> None:
    app = TUIApp(agent=_long_message_agent(), session=session)

    async with app.run_test(size=(120, 28)) as pilot:
        await submit_prompt(pilot, "hello")

        await pilot.press(*list("/help"))
        await pilot.press("enter")
        await wait_until_ready(app)

        assistant = next(
            block for block in app.query(MessageBlock) if block.border_title == "Assistant"
        )
        system = [block for block in app.query(MessageBlock) if block.border_title == "System"][-1]
        initial_height = assistant.size.height

        await pilot.resize_terminal(64, 18)
        await wait_until_ready(app)

        assert app._resize_timer is None
        assert assistant.size.height >= initial_height
        assert system.region.y >= assistant.region.bottom


async def test_empty_answer_shows_a_note(session: Session) -> None:
    human = HumanMessage(content="say nothing")
    empty = AIMessage(content="")
    agent = ScriptedAgent([message_part(empty), values_part([human, empty])])
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "say nothing")
        system = [b._content for b in app.query(MessageBlock) if b.has_class("system")]
        assert system[-1] == NO_REPLY_NOTE
        assert not [b for b in app.query(MessageBlock) if b.has_class("assistant")]


async def test_tui_starts_with_welcome_card(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session, model_label="openai:gpt-5.4-mini")

    async with app.run_test():
        await wait_until_ready(app)
        welcome_cards = list(app.query(WelcomeBlock))
        assert len(welcome_cards) == 1
        assert welcome_cards[0].border_title == "Welcome"
        assert "is ready" in welcome_cards[0]._content
        assert "/help" in welcome_cards[0]._content
        # The model and session id live in the status bar (which stays live as they
        # change), not the one-time welcome card.
        assert "openai:gpt-5.4-mini" not in welcome_cards[0]._content
        assert session.session_id not in welcome_cards[0]._content


async def test_ctrl_c_copies_selection_when_present(session: Session, monkeypatch) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        copied: list[str] = []
        monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
        monkeypatch.setattr(app.screen, "get_selected_text", lambda: "agent said this")

        await app.action_interrupt()

        assert copied == ["agent said this"]
        assert app._quit_armed is False


async def test_ctrl_c_requires_two_presses_to_exit(session: Session, monkeypatch) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        monkeypatch.setattr(app.screen, "get_selected_text", lambda: None)
        exited: list[bool] = []
        monkeypatch.setattr(app, "exit", lambda *a, **k: exited.append(True))

        await app.action_interrupt()  # first press arms quit, does not exit
        assert app._quit_armed is True
        assert exited == []

        await app.action_interrupt()  # second press exits
        assert exited == [True]


async def test_ctrl_c_disarm_resets_after_window(session: Session, monkeypatch) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        monkeypatch.setattr(app.screen, "get_selected_text", lambda: None)

        await app.action_interrupt()
        assert app._quit_armed is True
        app._disarm_quit()
        assert app._quit_armed is False


async def test_turn_cancelled_renders_once(session: Session) -> None:
    """One cancel renders one 'Turn cancelled' note, even though the CancelledError
    propagates through each nested _resume_turn/_run_turn in an auto-approve chain."""
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        app._cancel_rendered = False
        app._julia_running_on_cancel = False
        # Simulate the error bubbling up through four nested except handlers.
        for _ in range(4):
            await app._render_turn_cancelled()
        notes = [
            b
            for b in app.query(MessageBlock)
            if b.border_title == "System" and b.content_text.startswith("Turn cancelled")
        ]
        assert len(notes) == 1


async def test_a_julia_call_still_being_written_is_not_julia_running(session: Session) -> None:
    """Cancelling while the model writes a Julia call interrupts no Julia, and the
    note must not say it did."""
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        composing = TurnToolEvent(event="composing", tool_name="run_julia", tool_call_id="c1")
        await app._render_tool_event(composing)
        assert not app._has_running_julia_tool()
        started = TurnToolEvent(
            event="started", tool_name="run_julia", tool_call_id="c1", args={"code": "sim()"}
        )
        await app._render_tool_event(started)
        assert app._has_running_julia_tool()


async def test_a_thought_stays_whole_when_a_call_is_announced_mid_thought(
    session: Session,
) -> None:
    """The call's first chunk and the end of the thought come down separate
    streams: what is still to arrive of the thought joins it, not a new one."""
    from makker.interfaces.tui.widgets import ReasoningBlock

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        await app._render_reasoning_delta(TurnReasoningDelta("Let me "))
        await app._render_tool_event(
            TurnToolEvent(event="composing", tool_name="read_file", tool_call_id="r")
        )
        await app._render_reasoning_delta(TurnReasoningDelta("look."))
        await app._render_tool_event(
            TurnToolEvent(event="requested", tool_name="read_file", tool_call_id="r", args={})
        )
        thoughts = list(app.query(ReasoningBlock))
        assert [t.content_text for t in thoughts] == ["Let me look."]
        assert not thoughts[0].under_way


async def test_ctrl_c_interrupts_running_turn(session: Session, monkeypatch) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        cancelled: list[bool] = []

        async def fake_cancel() -> None:
            cancelled.append(True)

        monkeypatch.setattr(app, "action_cancel_turn", fake_cancel)
        exited: list[bool] = []
        monkeypatch.setattr(app, "exit", lambda *a, **k: exited.append(True))
        app._busy = True

        await app.action_interrupt()  # while busy: interrupt, don't arm/exit

        assert cancelled == [True]
        assert exited == []
        assert app._quit_armed is False


async def test_copy_command_copies_last_assistant_message(session: Session, monkeypatch) -> None:
    app = TUIApp(agent=streaming_agent(), session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "hello")
        await wait_until_ready(app)
        copied: list[str] = []
        monkeypatch.setattr(app, "copy_to_clipboard", copied.append)

        await pilot.press(*list("/copy"))
        await pilot.press("enter")
        await wait_until_ready(app)

        assert len(copied) == 1
        assert copied[0].strip()  # the assistant reply text, non-empty


async def test_a_repl_getting_ready_has_its_own_status_chip(session: Session) -> None:
    """It lives in the top status bar, so neither a running turn nor a pending
    approval replaces it while packages still compile."""
    from makker.interfaces.tui.widgets import StatusBar
    from makker.progress import Setup

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        bar = app.query_one("#status", StatusBar)
        setups = app._host.setups
        setups[Setup(step="Starting Julia")] = ("Julia", "a subagent's")
        app._show_setup()
        assert "Julia" not in str(bar.render())

        compiling = Setup(step="Compiling Julia packages", total=341, left=["P"] * 209)
        setups[compiling] = ("Julia", None)
        app._show_setup()
        await pilot.pause()
        assert "Compiling Julia packages, 132 of 341" in str(bar.render())
        app._busy = True
        assert app._live_activity() is not None
        assert "132 of 341" in str(bar.render())
        app._busy = False

        setups.clear()
        app._show_setup()
        assert "Compiling" not in str(bar.render())


async def test_streamed_normal_prose_is_shown(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        for chunk in ["The cell uses ", "the chen_2020 set."]:
            await app._stream.append_prose(app._log, chunk)
        assert app._stream.prose is not None
        assert app._stream.prose._content == "The cell uses the chen_2020 set."


async def test_tui_does_not_mount_footer_shortcuts(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)

    async with app.run_test():
        await wait_until_ready(app)
        assert list(app.query(Footer)) == []


async def test_clear_command_restores_welcome_card(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)

    async with app.run_test() as pilot:
        await submit_prompt(pilot, "hello")
        await pilot.press(*list("/clear"))
        await pilot.press("enter")
        await wait_until_ready(app)
        assert len(list(app.query(WelcomeBlock))) == 1
        assert list(app.query(ToolBlock)) == []


@pytest.mark.parametrize(
    ("previous", "following"), [("ctrl+up", "ctrl+down"), ("ctrl+p", "ctrl+n")]
)
async def test_tui_recalls_history(session: Session, previous: str, following: str) -> None:
    from makker.lab.fakes import echo_agent

    app = TUIApp(agent=echo_agent(), session=session)

    async with app.run_test() as pilot:
        await submit_prompt(pilot, "first")
        await submit_prompt(pilot, "second")

        await pilot.press(*list("draft"))
        prompt = app.query_one("#prompt", PromptTextArea)
        await pilot.press(previous)
        await pilot.pause()

        guide = app.query_one("#prompt-guide", PromptGuide)
        assert prompt.value == "second"
        assert guide.message.startswith("History 2/2")

        await pilot.press(previous)
        await pilot.pause()
        assert prompt.value == "first"

        await pilot.press(following)
        await pilot.pause()
        assert prompt.value == "second"

        await pilot.press(following)
        await pilot.pause()
        assert prompt.value == "draft"


async def test_tui_completes_slash_commands_with_tab(session: Session) -> None:
    from makker.lab.fakes import echo_agent

    app = TUIApp(agent=echo_agent(), session=session)

    async with app.run_test() as pilot:
        await pilot.press("/")
        await wait_until_ready(app)

        guide = app.query_one("#prompt-guide", PromptGuide)
        assert "/transcript" in guide.message

        await pilot.press("t")
        await pilot.press("r")
        await pilot.press("tab")
        await wait_until_ready(app)

        prompt = app.query_one("#prompt", PromptTextArea)
        assert prompt.value == "/transcript"


async def test_tui_renders_reasoning_from_the_stream(session: Session) -> None:
    from makker.lab.fakes import reasoning_agent

    app = TUIApp(agent=reasoning_agent(), session=session)

    async with app.run_test() as pilot:
        await submit_prompt(pilot, "hello")

        from makker.interfaces.tui.steps import StepGroup
        from makker.interfaces.tui.widgets import ReasoningBlock

        reasoning_blocks = list(app.query(ReasoningBlock))
        assistant_blocks = [
            block for block in app.query(MessageBlock) if block.border_title == "Assistant"
        ]

        assert len(reasoning_blocks) == 1
        assert reasoning_blocks[0].content_text == "Checking simulator state."
        assert len(assistant_blocks) == 1
        assert assistant_blocks[0]._content == "Answer ready"

        # Reasoning must render above the answer it precedes.
        log = list(app.query_one("#log").children)
        (group,) = [child for child in log if isinstance(child, StepGroup)]
        assert log.index(group) < log.index(assistant_blocks[0])


@pytest.mark.parametrize(("rows", "shown"), [(20, 8), (30, 10), (60, 20)])
async def test_tui_prompt_stays_compact_with_long_multiline_draft(
    session: Session, rows: int, shown: int
) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)

    async with app.run_test(size=(100, rows)) as pilot:
        prompt = app.query_one("#prompt", PromptTextArea)
        log = app.query_one("#log")
        prompt.load_text("\n".join(f"line {index}" for index in range(1, 25)))
        await pilot.pause()

        assert prompt.outer_size.height == shown
        assert log.outer_size.height >= rows // 3


async def test_tui_long_paste_shows_as_one_line_and_is_sent_whole(session: Session) -> None:
    from textual import events

    from makker.lab.fakes import echo_agent

    app = TUIApp(agent=echo_agent(), session=session)
    log = "\n".join(f"step {index}" for index in range(1, 301))

    def sent() -> list[str]:
        return [
            event.payload["content"]
            for event in session.trace.iter_events()
            if event.kind == "message_user"
        ]

    async with app.run_test(size=(100, 30)) as pilot:
        prompt = app.query_one("#prompt", PromptTextArea)
        await pilot.press(*"why ")
        app.post_message(events.Paste("a short one "))
        app.post_message(events.Paste(log.replace("\n", "\r\n") + "\r\n"))
        await pilot.pause()
        assert prompt.value == "why a short one [Pasted text 1: 300 lines]"

        # The mark goes as one character, and back with an undo.
        await pilot.press("backspace")
        assert prompt.value == "why a short one "
        await pilot.press("ctrl+z")
        assert prompt.value == "why a short one [Pasted text 1: 300 lines]"

        await pilot.press("enter")
        await wait_until_ready(app)
        assert sent() == [f"why a short one {log}"]
        (block,) = [b for b in app.query(MessageBlock) if b.border_title == "You"]
        assert block._content == "why a short one [Pasted text 1: 300 lines]"

        # A prompt from the history still stands for the whole text.
        await pilot.press("ctrl+up", "!", "enter")
        await wait_until_ready(app)
        assert sent()[-1] == f"why a short one {log}!"


@pytest.mark.parametrize(
    ("keys", "left"),
    [
        (["ctrl+w"], "why "),
        (["left", "backspace"], "why "),
        (["home", *["right"] * 4, "delete"], "why "),
        (["left", "left", "ctrl+k"], "why "),
        (["left", "left", "ctrl+u"], ""),
        (["left", "shift+left", "shift+left", "x"], "why x"),
        (["left", "left", "x", "y"], "why [Pasted text 1: 300 lines]xy"),
        (["left", "left", "shift+enter", "x"], "why [Pasted text 1: 300 lines]\nx"),
    ],
)
async def test_tui_edits_a_paste_mark_as_a_whole(
    session: Session, keys: list[str], left: str
) -> None:
    from textual import events

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test(size=(100, 30)) as pilot:
        prompt = app.query_one("#prompt", PromptTextArea)
        await pilot.press(*"why ")
        app.post_message(events.Paste("\n".join(f"step {index}" for index in range(300))))
        await pilot.pause()
        await pilot.press(*keys)
        assert prompt.value == left


async def test_tui_sends_a_message_that_starts_with_a_path(session: Session) -> None:
    from makker.lab.fakes import echo_agent

    app = TUIApp(agent=echo_agent(), session=session)

    async with app.run_test() as pilot:
        await submit_prompt(pilot, "/home/me/run.log stops early")
        shown = [block._content for block in app.query(MessageBlock) if block.border_title == "You"]
        assert shown == ["/home/me/run.log stops early"]


async def test_tui_multiline_submit_shows_user_message_immediately(session: Session) -> None:
    from makker.lab.fakes import echo_agent

    app = TUIApp(agent=echo_agent(), session=session)

    async with app.run_test(size=(100, 30)) as pilot:
        prompt = app.query_one("#prompt", PromptTextArea)
        prompt.load_text("line one\nline two")
        await pilot.press("enter")
        await pilot.pause()

        assert prompt.value == ""
        user_blocks = [block for block in app.query(MessageBlock) if block.border_title == "You"]
        assert len(user_blocks) == 1
        assert "line one" in user_blocks[0]._content

        await wait_until_ready(app)


async def test_add_dir_command_adds_folder(session: Session, tmp_path: Path) -> None:
    from makker.agent.added_dirs import added_dirs
    from makker.agent.builder import build_backend

    extra = tmp_path / "shared-data"
    extra.mkdir()
    backend = build_backend(workspace=tmp_path)
    app = TUIApp(agent=_stub_agent(), session=session, backend=backend)

    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command(f"/add-dir {extra}")
        await pilot.pause()

        assert extra.resolve() in [entry.path for entry in added_dirs(backend)]
        notes = [block for block in app.query(MessageBlock) if block.border_title == "System"]
        assert any("shared-data" in block._content for block in notes)


async def test_add_dir_command_reports_bad_path(session: Session, tmp_path: Path) -> None:
    from makker.agent.builder import build_backend

    backend = build_backend(workspace=tmp_path)
    app = TUIApp(agent=_stub_agent(), session=session, backend=backend)

    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command(f"/add-dir {tmp_path / 'does-not-exist'}")
        await pilot.pause()

        notes = [block for block in app.query(MessageBlock) if block.border_title == "System"]
        assert any("could not add folder" in block._content for block in notes)


async def test_add_dir_command_lists_when_no_arg(session: Session, tmp_path: Path) -> None:
    from makker.agent.added_dirs import add_dir
    from makker.agent.builder import build_backend

    extra = tmp_path / "alpha"
    extra.mkdir()
    backend = build_backend(workspace=tmp_path)
    add_dir(backend, extra, workspace=tmp_path)
    app = TUIApp(agent=_stub_agent(), session=session, backend=backend)

    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/add-dir")
        await pilot.pause()

        notes = [block for block in app.query(MessageBlock) if block.border_title == "System"]
        assert any(
            "Added folders" in block._content and "alpha" in block._content for block in notes
        )


async def test_a_plugin_change_runs_beside_the_chat(session: Session) -> None:
    """Preparing a plugin can take minutes: the command returns at once with a
    note, and says how it went when the change is done."""
    app = TUIApp(agent=_stub_agent(), session=session)
    release = asyncio.Event()
    asked: list[dict[str, str]] = []

    async def change_plugins(**kwargs: str) -> None:
        asked.append(kwargs)
        await release.wait()

    async with app.run_test() as pilot:
        await wait_until_ready(app)
        app._host.change_plugins = change_plugins  # type: ignore[method-assign]
        await asyncio.wait_for(app._handle_command("/plugins add tides"), timeout=2)
        await pilot.pause()

        def notes() -> list[str]:
            return [block._content for block in app.query(MessageBlock) if block.border_title]

        assert asked == [{"add": "tides"}]
        assert any("Adding tides…" in note for note in notes())
        assert not any("Added tides." in note for note in notes())

        release.set()
        for _ in range(20):
            await pilot.pause()
            if any("Added tides." in note for note in notes()):
                break
        assert any("Added tides." in note for note in notes())


async def test_model_command_opens_selector(session: Session) -> None:
    from makker.interfaces.tui.model_menu import ModelMenu

    app = TUIApp(agent=_stub_agent(), session=session, model_label="openai:gpt-5.4-mini")
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/model")
        await pilot.pause()
        assert isinstance(app.screen, ModelMenu)


async def test_model_switch_rebuilds_and_persists_to_workspace(
    session: Session, tmp_path: Path, monkeypatch
) -> None:
    from makker import ollama_client
    from makker.agent.builder import build_backend
    from makker.workspace import load_workspace_config

    # Local model is reachable + already pulled, so the switch is deterministic.
    monkeypatch.setattr(ollama_client, "is_reachable", _async_return(True))
    monkeypatch.setattr(ollama_client, "is_installed", _async_return(True))
    monkeypatch.setattr(ollama_client, "supports_tools", _async_return(True))

    calls: list[tuple[str, list]] = []

    def factory(model_id: str, dirs):
        calls.append((model_id, list(dirs)))
        return _stub_agent(), build_backend(workspace=tmp_path)

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        backend=build_backend(workspace=tmp_path),
        model_label="openai:gpt-5.4-mini",
        agent_factory=factory,
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        # Local model: no API key needed, so the switch is deterministic.
        await app._handle_command("/model ollama:llama3.1")
        await pilot.pause()

        assert calls and calls[0][0] == "ollama:llama3.1"
        assert app._model_label == "ollama:llama3.1"
        notes = [block for block in app.query(MessageBlock) if block.border_title == "System"]
        assert any("model changed to" in block._content for block in notes)

    assert load_workspace_config(tmp_path).model == "ollama:llama3.1"


async def test_effort_command_saves_the_level_and_rebuilds(
    session: Session, tmp_path: Path, monkeypatch
) -> None:
    from makker import model_settings
    from makker.agent.builder import build_backend

    levels = (["low", "medium", "high"], "medium")
    monkeypatch.setattr(model_settings, "effort_levels", lambda model_id: levels)
    calls: list[str] = []

    def factory(model_id: str, dirs):
        calls.append(model_id)
        return _stub_agent(), build_backend(workspace=tmp_path)

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        backend=build_backend(workspace=tmp_path),
        model_label="openai:gpt-test",
        agent_factory=factory,
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/effort extreme")
        await app._handle_command("/effort high")
        await pilot.pause()
        notes = [b._content for b in app.query(MessageBlock) if b.border_title == "System"]

    assert any("offers these levels: low, medium, high" in note for note in notes)
    assert any("effort set to `high`" in note for note in notes)
    assert calls == ["openai:gpt-test"]  # rebuilt once, on the same model
    assert model_settings.load_settings("openai:gpt-test").effort == "high"


async def test_cloud_ollama_switch_skips_pull(
    session: Session, tmp_path: Path, monkeypatch
) -> None:
    from makker import ollama_client
    from makker.agent.builder import build_backend
    from makker.interfaces.tui.model_menu import OllamaPullModal

    monkeypatch.setattr(ollama_client, "is_reachable", _async_return(True))

    async def _must_not_check(name):
        raise AssertionError("is_installed must not be called for a cloud model")

    monkeypatch.setattr(ollama_client, "is_installed", _must_not_check)

    calls: list[str] = []

    def factory(model_id: str, dirs):
        calls.append(model_id)
        return _stub_agent(), build_backend(workspace=tmp_path)

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        backend=build_backend(workspace=tmp_path),
        model_label="openai:gpt-5.4-mini",
        agent_factory=factory,
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/model ollama:glm-5.1:cloud")
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert calls == ["ollama:glm-5.1:cloud"]  # switched, no pull
        assert app._model_label == "ollama:glm-5.1:cloud"
        assert not isinstance(app.screen, OllamaPullModal)


async def test_model_switch_preserves_added_dirs(
    session: Session, tmp_path: Path, monkeypatch
) -> None:
    from makker import ollama_client
    from makker.agent.added_dirs import add_dir
    from makker.agent.builder import build_backend

    monkeypatch.setattr(ollama_client, "is_reachable", _async_return(True))
    monkeypatch.setattr(ollama_client, "is_installed", _async_return(True))
    monkeypatch.setattr(ollama_client, "supports_tools", _async_return(True))

    extra = tmp_path / "data"
    extra.mkdir()
    backend0 = build_backend(workspace=tmp_path)
    add_dir(backend0, extra, workspace=tmp_path)

    calls: list[list[str]] = []

    def factory(model_id: str, dirs):
        calls.append([str(d) for d in dirs])
        return _stub_agent(), build_backend(workspace=tmp_path)

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        backend=backend0,
        model_label="openai:gpt-5.4-mini",
        agent_factory=factory,
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/model ollama:qwen2.5")
        await pilot.pause()

    assert calls and str(extra.resolve()) in calls[0]


async def test_model_switch_without_key_opens_api_key_modal(session: Session, monkeypatch) -> None:
    from makker.interfaces.tui.model_menu import ApiKeyModal

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    calls: list[str] = []

    def factory(model_id: str, dirs):
        calls.append(model_id)
        return _stub_agent(), None

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        model_label="openai:gpt-5.4-mini",
        agent_factory=factory,
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/model anthropic:claude-sonnet-4-6")
        await pilot.pause()

        assert isinstance(app.screen, ApiKeyModal)
        assert calls == []  # not rebuilt until a key is provided


async def test_api_key_modal_stores_key_and_switches(
    session: Session, tmp_path: Path, monkeypatch
) -> None:
    from textual.widgets import Input

    from makker.agent.builder import build_backend
    from makker.credentials import user_env_path
    from makker.interfaces.tui.model_menu import ApiKeyModal

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    calls: list[str] = []

    def factory(model_id: str, dirs):
        calls.append(model_id)
        return _stub_agent(), build_backend(workspace=tmp_path)

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        backend=build_backend(workspace=tmp_path),
        model_label="openai:gpt-5.4-mini",
        agent_factory=factory,
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/model anthropic:claude-sonnet-4-6")
        await pilot.pause()
        assert isinstance(app.screen, ApiKeyModal)

        app.screen.query_one("#api-key-input", Input).value = "sk-secret"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert calls == ["anthropic:claude-sonnet-4-6"]
        assert app._model_label == "anthropic:claude-sonnet-4-6"

    # Stored to the global secrets file and the process env.
    assert "ANTHROPIC_API_KEY" in user_env_path().read_text(encoding="utf-8")


async def test_local_model_without_tools_is_refused(session: Session, monkeypatch) -> None:
    from makker import ollama_client

    monkeypatch.setattr(ollama_client, "is_reachable", _async_return(True))
    monkeypatch.setattr(ollama_client, "is_installed", _async_return(True))
    # Daemon too old for the model's template → reports no `tools` capability.
    monkeypatch.setattr(ollama_client, "supports_tools", _async_return(False))
    calls: list[str] = []

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        model_label="openai:gpt-5.4-mini",
        agent_factory=lambda model_id, dirs: (calls.append(model_id), (_stub_agent(), None))[1],
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/model ollama:qwen3.6:27b")
        await pilot.pause()

        assert calls == []  # not switched
        assert app._model_label == "openai:gpt-5.4-mini"
        notes = [block for block in app.query(MessageBlock) if block.border_title == "System"]
        assert any("doesn't support tool calling" in block._content for block in notes)


async def test_local_model_switch_notes_when_ollama_unreachable(
    session: Session, monkeypatch
) -> None:
    from makker import ollama_client

    monkeypatch.setattr(ollama_client, "is_reachable", _async_return(False))
    calls: list[str] = []

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        model_label="openai:gpt-5.4-mini",
        agent_factory=lambda model_id, dirs: (calls.append(model_id), (_stub_agent(), None))[1],
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/model ollama:llama3.1")
        await pilot.pause()

        assert calls == []
        assert app._model_label == "openai:gpt-5.4-mini"
        notes = [block for block in app.query(MessageBlock) if block.border_title == "System"]
        assert any("Ollama isn't reachable" in block._content for block in notes)


async def test_local_model_switch_pulls_then_switches(
    session: Session, tmp_path: Path, monkeypatch
) -> None:
    from makker import ollama_client
    from makker.agent.builder import build_backend
    from makker.ollama_client import PullProgress

    monkeypatch.setattr(ollama_client, "is_reachable", _async_return(True))
    monkeypatch.setattr(ollama_client, "is_installed", _async_return(False))
    monkeypatch.setattr(ollama_client, "supports_tools", _async_return(True))

    async def fake_pull(name):
        yield PullProgress(status="pulling", fraction=0.5)
        yield PullProgress(status="success", fraction=1.0)

    monkeypatch.setattr(ollama_client, "pull", fake_pull)

    calls: list[str] = []

    def factory(model_id: str, dirs):
        calls.append(model_id)
        return _stub_agent(), build_backend(workspace=tmp_path)

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        backend=build_backend(workspace=tmp_path),
        model_label="openai:gpt-5.4-mini",
        agent_factory=factory,
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/model ollama:llama3.1")
        await pilot.pause()  # mount the pull modal + start the pull worker
        await app.workers.wait_for_complete()  # pull completes → dismiss(True)
        await pilot.pause()  # dismiss callback → _apply_model worker
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert calls == ["ollama:llama3.1"]
        assert app._model_label == "ollama:llama3.1"


async def test_model_switch_refused_while_busy(session: Session) -> None:
    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        model_label="openai:gpt-5.4-mini",
        agent_factory=lambda model_id, dirs: (_stub_agent(), None),
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        app._busy = True
        await app._handle_command("/model ollama:llama3.1")
        await pilot.pause()

    assert app._model_label == "openai:gpt-5.4-mini"


async def test_message_block_streams_before_mount_completes() -> None:
    from textual.app import App
    from textual.containers import VerticalScroll

    from makker.interfaces.tui.widgets import MessageBlock

    class _Host(App[None]):
        def compose(self):
            yield VerticalScroll(id="log")

    app = _Host()
    async with app.run_test() as _pilot:
        log = app.query_one("#log", VerticalScroll)
        block = MessageBlock("Assistant", "assistant", "", markdown=True)
        await log.mount(block)
        await block.append_content("Hello")
        await block.stop_stream()
        assert block._content == "Hello"


async def test_assistant_stream_survives_flush_during_append() -> None:
    from textual.app import App
    from textual.containers import VerticalScroll

    from makker.interfaces.tui.app import _AssistantStream
    from makker.interfaces.tui.widgets import MessageBlock

    class _Host(App[None]):
        def compose(self):
            yield VerticalScroll(id="log")

    app = _Host()
    async with app.run_test() as _pilot:
        log = app.query_one("#log", VerticalScroll)
        stream = _AssistantStream()
        block = MessageBlock("Assistant", "assistant", "", markdown=True)
        stream.prose = block
        await log.mount(block)
        stream.prose = None
        await block.append_content("Hello")
        assert block._content == "Hello"


def test_every_command_spec_has_a_handler() -> None:
    """Declaring a spec in commands.py requires the matching TUIApp method."""
    from makker.interfaces.tui.commands import ALL_COMMANDS

    for spec in ALL_COMMANDS:
        handler = getattr(TUIApp, spec.handler_attr, None)
        assert callable(handler), f"{spec.name} has no handler {spec.handler_attr}"


# ---------------------------------------------------------------------------
# Scroll anchoring: the log follows new content only while the user is at the
# bottom; scrolling up to read releases it, and user-initiated events jump.


async def _fill_log(app: TUIApp, count: int, prefix: str = "filler") -> None:
    from textual.containers import VerticalScroll

    log = app.query_one("#log", VerticalScroll)
    for index in range(count):
        await log.mount(MessageBlock("Assistant", "assistant", f"{prefix} {index}"))


async def _settle(pilot) -> None:
    """Let mounts, reflow, and the compositor's anchor pass complete."""
    await pilot.pause()
    await pilot.pause()


async def test_log_follows_new_content_at_bottom(session: Session) -> None:
    from textual.containers import VerticalScroll

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test(size=(80, 24)) as pilot:
        log = app.query_one("#log", VerticalScroll)
        await _fill_log(app, 30)
        await _settle(pilot)
        assert log.max_scroll_y > 0
        assert log.is_vertical_scroll_end


async def test_log_stays_put_while_reading_scrollback(session: Session) -> None:
    from textual.containers import VerticalScroll

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test(size=(80, 24)) as pilot:
        log = app.query_one("#log", VerticalScroll)
        await _fill_log(app, 30)
        await _settle(pilot)

        log.scroll_to(y=0, animate=False)  # the user scrolls up to read
        await _settle(pilot)
        reading_position = log.scroll_y

        # Stream through the production delta path: prose chunks and a
        # streaming tool call, the events that used to force-scroll the log.
        for index in range(8):
            await app._render_message(TurnTextDelta(text=f"streamed {index}\n\n"))
        await app._render_message(
            TurnToolEvent(event="started", tool_name="run_julia", tool_call_id="call_anchor_1")
        )
        await app._render_message(
            TurnToolEvent(
                event="delta",
                tool_name="run_julia",
                tool_call_id="call_anchor_1",
                content="progress\n",
            )
        )
        await _settle(pilot)
        assert log.scroll_y == reading_position

        log.scroll_end(animate=False)  # returning to the bottom re-engages
        await _settle(pilot)
        await _fill_log(app, 5, prefix="tail")
        await _settle(pilot)
        assert log.is_vertical_scroll_end


async def test_submitting_prompt_jumps_to_bottom(session: Session) -> None:
    from textual.containers import VerticalScroll

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test(size=(80, 24)) as pilot:
        log = app.query_one("#log", VerticalScroll)
        await _fill_log(app, 30)
        await _settle(pilot)
        log.scroll_to(y=0, animate=False)
        await _settle(pilot)

        await submit_prompt(pilot, "hello")
        # The jump lands after a refresh; a slow runner needs more than two frames.
        for _ in range(20):
            if log.is_vertical_scroll_end:
                break
            await pilot.pause(0.05)
        assert log.is_vertical_scroll_end


async def test_long_assistant_message_is_not_inner_clipped(session: Session) -> None:
    """A long answer grows the log instead of nesting its own scrollbar; the
    inner scroll region used to swallow wheel events and hide streamed text."""
    from textual.containers import VerticalScroll
    from textual.widgets import Markdown

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test(size=(80, 24)) as pilot:
        log = app.query_one("#log", VerticalScroll)
        body = "\n\n".join(f"paragraph {index}" for index in range(40))
        block = MessageBlock("Assistant", "assistant", body, markdown=True)
        await log.mount(block)
        await _settle(pilot)

        markdown = block.query_one(Markdown)
        assert markdown.size.height > 24  # taller than the old inner cap


async def test_reasoning_collapses_when_answer_starts(session: Session) -> None:
    from makker.interfaces.tui.widgets import ReasoningBlock
    from makker.lab.fakes import reasoning_agent

    app = TUIApp(agent=reasoning_agent(), session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "hello")

        block = app.query_one(ReasoningBlock)
        assert block._finished
        assert not block._expanded
        assert block.line_content().plain == "▸ Thought  Checking simulator state."
        assert block.content_text == "Checking simulator state."

        await pilot.press("ctrl+o")
        await wait_until_ready(app)
        assert block._expanded

        await pilot.press("ctrl+o")
        await wait_until_ready(app)
        assert not block._expanded


async def test_first_prompt_adopts_session_title(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "Discharge the chen 2020 cell")

    assert session.title == "Discharge the chen 2020 cell"
    assert session.output_dir.name.endswith("-discharge-the-chen-2020-cell")
    assert session.output_dir.exists()


async def test_resumed_session_replays_history(tmp_path: Path, fake_julia, fake_adapter) -> None:
    from makker.session import Session as SessionCls

    original = SessionCls.create(julia=fake_julia, state_root=tmp_path)
    original.adopt_title("Earlier battery work")
    original.trace.append("message_user", {"content": "set up the cell"})
    original.trace.append("message_assistant", {"content": "Cell ready, OCV 4.1 V."})
    original.trace.append("tool_call", {"id": "c1", "name": "run_julia", "args": {}})
    original.finalize()

    resumed = SessionCls.resume(
        julia=fake_julia,
        session_id=original.session_id,
        state_root=tmp_path,
    )
    app = TUIApp(agent=_stub_agent(), session=resumed)
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()

        blocks = list(app.query(MessageBlock))
        contents = [(block.border_title, block.content_text) for block in blocks]
        assert any(title == "You" and "set up the cell" in text for title, text in contents)
        assert any(title == "Assistant" and "OCV 4.1" in text for title, text in contents)
        note = next(text for title, text in contents if title == "System")
        assert "Resumed session: Earlier battery work" in note
        assert "Julia REPL restarted" in note
        # Tool events are not replayed; the transcript holds them.
        assert not list(app.query(ToolBlock))
    resumed.finalize()


def _usage_agent() -> ScriptedAgent:
    human = HumanMessage(content="hello")
    final = AIMessage(
        content="Done.",
        usage_metadata={"input_tokens": 30_000, "output_tokens": 2_000, "total_tokens": 32_000},
    )
    return ScriptedAgent([message_part(final), values_part([human, final])])


def _record_model(session: Session, window: int) -> None:
    """What building the agent records: the model and its window."""
    from makker.trace.schema import MODEL, model_payload

    session.trace.append(
        MODEL,
        model_payload(
            model="openai:gpt-5.4-mini",
            window=window,
            window_source="provider",
            compact_at=int(window * 0.85),
            offload_at=round(int(window * 0.85) * 0.7),
            settings={},
        ),
    )


async def test_context_command_reports_usage(session: Session) -> None:
    from makker.interfaces.tui.widgets import StatusBar
    from makker.trace.schema import MODEL_USAGE

    _record_model(session, 400_000)
    app = TUIApp(agent=_usage_agent(), session=session, model_label="openai:gpt-5.4-mini")
    async with app.run_test() as pilot:
        await wait_until_ready(app)

        # Before any model call the panel explains itself instead of guessing.
        await app._handle_command("/context")
        await pilot.pause()
        notes = [b.content_text for b in app.query(MessageBlock) if b.border_title == "Context"]
        assert any("No model calls yet" in text for text in notes)

        # The recorder writes the call's usage during the turn.
        session.trace.append(
            MODEL_USAGE, {"input_tokens": 30_000, "output_tokens": 2_000, "total_tokens": 32_000}
        )
        await submit_prompt(pilot, "hello")
        await app._handle_command("/context")
        await pilot.pause()

        notes = [b.content_text for b in app.query(MessageBlock) if b.border_title == "Context"]
        assert any("32k of 400k tokens" in text for text in notes)
        assert app.query_one("#status", StatusBar)._context_label == "ctx 8%"


async def test_study_command_shows_the_session_as_a_study(session: Session, monkeypatch) -> None:
    from makker.session_host import SessionHost
    from makker.study import Study

    written = Study()

    async def write_study(self, anew: bool) -> Study:
        if anew:
            raise RuntimeError("no key")
        return written

    monkeypatch.setattr(SessionHost, "_write_study", write_study)
    opened: list[Path] = []
    monkeypatch.setattr("makker.interfaces.tui.command_handlers.open_path", opened.append)
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/study page")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.query(MessageBlock).last().content_text == "Nothing was tried yet."
        assert not opened

        written = Study(question="Where should the metal go?", answer="In the middle.")
        for how in ("", " anew", " page"):
            await app._handle_command(f"/study{how}")
            await app.workers.wait_for_complete()
        await pilot.pause()
        blocks = [(b.border_title, b.content_text) for b in app.query(MessageBlock)]
        assert ("Study", "**Where should the metal go?** In the middle.") in blocks
        assert ("System", "the study could not be written: no key") in blocks
        saved = session.output_dir / "study.html"
        assert opened == [saved] and ("System", f"study written to {saved}") in blocks
        assert "Where should the metal go?" in saved.read_text(encoding="utf-8")


async def test_compact_command_handles_stub_agent(session: Session, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    app = TUIApp(agent=_stub_agent(), session=session, model_label="openai:gpt-5.4-mini")
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._handle_command("/compact")
        await wait_until_ready(app)
        await pilot.pause()

        notes = [b.content_text for b in app.query(MessageBlock) if b.border_title == "System"]
        assert any("nothing to compact" in text.lower() for text in notes)


async def test_memory_command_shows_overview_and_notes(session: Session) -> None:
    from makker.agent.memory import ensure_memory_dir
    from makker.paths import workspace_memory_dir

    memory_dir = ensure_memory_dir(workspace_memory_dir())
    (memory_dir / "battmo-quirk.md").write_text("Voltage lives in time_series.\n", encoding="utf-8")

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)

        await app._handle_command("/memory")
        await pilot.pause()
        cards = [b for b in app.query(MessageBlock) if b.border_title == "Memory"]
        assert cards and "`battmo-quirk.md`" in cards[0].content_text

        await app._handle_command("/memory battmo-quirk")
        await pilot.pause()
        notes = [b for b in app.query(MessageBlock) if b.border_title == "battmo-quirk.md"]
        assert notes and "time_series" in notes[0].content_text

        await app._handle_command("/memory nope")
        await pilot.pause()
        system = [b.content_text for b in app.query(MessageBlock) if b.border_title == "System"]
        assert any("no memory note named" in text for text in system)


async def test_memory_edit_opens_editor_with_suspend(session: Session, monkeypatch) -> None:
    import contextlib
    import subprocess

    calls: list[list[str]] = []
    monkeypatch.setenv("EDITOR", "true")  # any no-op command
    monkeypatch.setattr(subprocess, "run", lambda cmd, check: calls.append(cmd))

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        monkeypatch.setattr(app, "suspend", contextlib.nullcontext)
        await app._handle_command("/memory edit")
        await pilot.pause()

    assert calls and calls[0][0] == "true"
    assert calls[0][1].endswith("MEMORY.md")


def test_resolve_editor_prefers_env_then_platform(monkeypatch) -> None:
    import shutil

    from makker.interfaces.tui.command_handlers import _resolve_editor

    monkeypatch.setenv("VISUAL", "code --wait")
    monkeypatch.setenv("EDITOR", "vim")
    assert _resolve_editor() == ["code", "--wait"]

    monkeypatch.delenv("VISUAL", raising=False)
    assert _resolve_editor() == ["vim"]

    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/nano" if name == "nano" else None)
    assert _resolve_editor() == ["nano"]
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert _resolve_editor() is None

    # A program whose path has a space, as Windows and macOS have them.
    monkeypatch.setenv("EDITOR", "/Apps/My Editor/edit")
    monkeypatch.setattr(shutil, "which", lambda name: name)
    assert _resolve_editor() == ["/Apps/My Editor/edit"]


async def test_an_unexpected_error_is_shown_and_the_app_goes_on(
    session: Session, monkeypatch
) -> None:
    """Textual ends the app, and with it both REPLs, on an error nothing caught."""
    import contextlib

    async def full(**_change: str) -> None:
        raise OSError("No space left on device")

    monkeypatch.setenv("EDITOR", "no-such-editor-here")
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        monkeypatch.setattr(app, "suspend", contextlib.nullcontext)
        monkeypatch.setattr(app._host, "change_plugins", full)
        monkeypatch.setattr(app, "_command_context", lambda _arg: full())
        await app._handle_command("/plugins add darcy")  # in the background
        await app._handle_command("/context")  # in the handler of the message itself
        await app._handle_command("/memory edit")
        await pilot.pause()

        blocks = list(app.query(MessageBlock))
        errors = [b.content_text for b in blocks if b.border_title == "Error"]
        assert errors == ["No space left on device"] * 2
        assert any("could not start `no-such-editor-here`" in b.content_text for b in blocks)
        assert app.is_running


async def test_approval_state_clears_once_decided(session: Session) -> None:
    """Deciding an approval consumes it: the pending chip and the 'approval
    required' activity must not stick around through the resumed turn."""
    from makker.interfaces.tui.widgets import StatusBar

    agent = interrupt_agent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        bar = app.query_one("#status", StatusBar)
        assert app._pending_interrupts
        assert bar._pending_count == 1
        assert app._activity_label() == "approval required"

        await pilot.press("enter")  # confirm the default "Approve"
        await wait_until_ready(app)
        await pilot.pause()

        assert app._pending_interrupts == []
        assert bar._pending_count == 0
        assert app._activity_label() == "ready"
        assert len(agent.resume_inputs) == 1


async def test_typed_reply_marks_tool_block_rejected(session: Session) -> None:
    from makker.lab.fakes import Interrupt

    interrupt = Interrupt(
        id="interrupt-1",
        value={
            "action_requests": [
                {"name": "execute", "args": {"command": "ls"}, "description": "Review."}
            ],
            "review_configs": [
                {"action_name": "execute", "allowed_decisions": ["approve", "reject", "respond"]}
            ],
        },
    )

    def _parts(stream_input):
        if hasattr(stream_input, "resume"):
            final = AIMessage(content="answered")
            return [message_part(final), values_part([final])]
        human = HumanMessage(content="approval please")
        request = AIMessage(
            content="",
            tool_calls=[{"id": "call_resp_1", "name": "execute", "args": {"command": "ls"}}],
        )
        return [
            message_part(request),
            values_part([human, request], interrupts=[interrupt]),
        ]

    app = TUIApp(agent=ScriptedAgent(_parts), session=session)
    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        blocks = list(app.query(ToolBlock))
        assert blocks and blocks[0].status == "approval"
        cancelled = await app._add_tool_block("execute", tool_call_id="an-earlier-turns")
        await cancelled.set_cancelled("turn cancelled")

        # Typing while approval is pending declines the action with the text as
        # the reason ("No, and tell the agent what to do differently").
        # Brackets are the user's words, not markup: "[/tmp]" used to raise and
        # take the app down, and "arr[i]" lost its index.
        await submit_prompt(pilot, "use the chen cell, write to [/tmp] and keep arr[i]")
        await pilot.pause()

        assert blocks[0].status == "rejected"
        assert cancelled.status == "cancelled"  # it was not waiting for this answer
        shown = blocks[0].line_content().plain
        assert shown.endswith("declined: use the chen cell, write to [/tmp] and keep arr[i]")


async def test_compact_updates_context_figure_immediately(session: Session, monkeypatch) -> None:
    """`/compact` must drop the ctx figure right away, not leave it stale
    until the next reply."""
    from makker.agent import summarization
    from makker.interfaces.tui.widgets import StatusBar
    from makker.trace.schema import CONTEXT_COMPACTION, MODEL_USAGE, compaction_payload

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    _record_model(session, 200_000)
    session.trace.append(MODEL_USAGE, {"input_tokens": 30_000, "output_tokens": 1_000})
    app = TUIApp(agent=_stub_agent(), session=session, model_label="openai:gpt-5.4-mini")

    async def fake_compact(agent, *, thread_id, model, backend=None, trace=None):
        trace.append(
            CONTEXT_COMPACTION,
            compaction_payload(
                summarized=30, kept=10, offloaded=False, manual=True, freed_tokens=14_000
            ),
        )
        return summarization.CompactResult(
            messages_summarized=30, messages_kept=10, freed_tokens=14_000
        )

    monkeypatch.setattr(summarization, "compact_thread", fake_compact)

    async with app.run_test() as pilot:
        await wait_until_ready(app)
        assert app.query_one("#status", StatusBar)._context_label == "ctx 16%"  # 31k/200k

        await app._handle_command("/compact")
        await wait_until_ready(app)
        await pilot.pause()

        # 31k - 14k freed = 17k → 8.5% → "ctx ~8%", immediately, marked as an estimate.
        assert app.query_one("#status", StatusBar)._context_label == "ctx ~8%"

        await app._handle_command("/context")
        await pilot.pause()
        panels = [b.content_text for b in app.query(MessageBlock) if b.border_title == "Context"]
        assert panels and "**~17k of 200k tokens** (8%)" in panels[-1]
        assert "breakdown updates after the next model call" in panels[-1]
        assert "| In context |" not in panels[-1]


async def test_resolvable_approval_adds_no_redundant_note(session: Session) -> None:
    """The card and the menu are the whole surface; a resolvable approval adds
    no extra 'approval is pending' line repeating what the menu already says."""
    agent = interrupt_agent()
    app = TUIApp(agent=agent, session=session)

    async with app.run_test() as pilot:
        await submit_prompt(pilot, "approve")
        system_notes = [
            block.content_text
            for block in app.query(MessageBlock)
            if block.border_title == "System"
        ]
        assert system_notes == []
        assert app._pending_approval_note is None


async def test_resumed_session_resurfaces_pending_approval(session: Session) -> None:
    """A session resumed while paused on an approval shows the approval again
    instead of orphaning the paused turn."""
    from makker.lab.fakes import interrupt_agent

    agent = interrupt_agent()
    # Leave a pending approval in the (mock) persisted graph state, the way a
    # closed TUI would have.
    from makker.agent.turns import TurnRunner

    await TurnRunner(agent, thread_id=session.session_id).run_prompt("run it")
    session.resumed = True

    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await pilot.pause()
        assert [i.interrupt_id for i in app._pending_interrupts] == ["interrupt-1"]
        assert app.query(ApprovalBlock)


async def test_parallel_calls_to_one_tool_get_a_card_each(session: Session) -> None:
    """Two calls to one tool in one model message are two cards. Matching by
    name used to fold the second into the first, so its result went missing."""
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        for call_id in ("call_a", "call_b"):
            await app._render_message(
                TurnToolEvent(
                    event="started",
                    tool_name="read_file",
                    tool_call_id=call_id,
                    args={"file_path": f"{call_id}.txt"},
                )
            )
        await app._render_message(
            TurnToolEvent(
                event="finished", tool_name="read_file", tool_call_id="call_b", content="b"
            )
        )
        await pilot.pause()

        blocks = list(app.query(ToolBlock))
        assert [block.tool_call_id for block in blocks] == ["call_a", "call_b"]
        assert [block.status for block in blocks] == ["running", "success"]


async def test_a_subagents_calls_are_lines_of_its_step(session: Session) -> None:
    """They have no steps of their own, and declining one leaves the subagent at
    work: it hears of it and goes on."""
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._render_message(
            TurnToolEvent("started", "task", "t1", {"description": "Read the wells"})
        )
        calls = [("read_file", {"file_path": "wells.csv"}), ("run_python", {"code": "mean(x)"})]
        for name, args in calls:
            call = make_event(1, "tool_call", {"id": name, "name": name, "args": args})
            await app._render_message(TurnSubagentEvent("t1", call))
        await pilot.pause(0.3)
        [block] = app.query(ToolBlock)
        assert block.output.splitlines() == ["Read  wells.csv", "Python  mean(x)"]

        await app._preview_pending_decision({"type": "reject", "message": "Not that."})
        assert block.status == "running"
        await app._render_message(TurnToolEvent("finished", "task", "t1", content="Two wells."))
        assert (block.status, block.output) == ("success", "Two wells.")


async def test_a_reopened_chat_shows_the_subagent_that_waits(session: Session) -> None:
    """Its step is there with its task, so what it does once answered is seen."""
    agent = interrupt_agent()
    await TurnRunner(agent, thread_id=session.session_id).run_prompt("run it")
    task = {"description": "Save the wells", "subagent_type": "general-purpose"}
    session.trace.append(schema.TOOL_CALL, {"id": "t1", "name": "task", "args": task})
    session.resumed = True

    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await pilot.pause()
        [block] = app.query(ToolBlock)
        assert (block.what, block.status) == ("Save the wells", "running")
        call = make_event(1, "tool_call", {"id": "w", "name": "read_file", "args": {"path": "a"}})
        await app._render_message(TurnSubagentEvent("t1", call))
        await pilot.pause(0.3)
        assert block.output.splitlines() == ["Read  a"]


async def test_stopping_says_so_when_a_subagent_was_running_julia(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        await app._render_message(TurnToolEvent("started", "task", "t1", {"description": "Run"}))
        assert not app._has_running_julia_tool()

        def did(kind: str, payload: dict) -> None:
            event = schema.subagent_payload(task="t1", kind=kind, payload=payload)
            session.trace.append(schema.SUBAGENT, event)

        did(schema.TOOL_CALL, {"id": "j", "name": "run_julia", "args": {"code": "x"}})
        assert app._has_running_julia_tool()
        did(schema.TOOL_RESULT, {"tool_call_id": "j", "name": "run_julia", "content": "1"})
        assert not app._has_running_julia_tool()


async def test_an_artifact_gets_one_line_when_two_calls_end_together(session: Session) -> None:
    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test():
        await wait_until_ready(app)
        for name in ("a", "b", "c"):
            artifact = schema.artifact_payload(path=f"{name}.png", mime="image/png", caption=name)
            session.trace.append(schema.ARTIFACT, artifact)
        await asyncio.gather(app._show_new_artifacts(), app._show_new_artifacts())
        assert len(app.query(ArtifactLine)) == 3


async def test_starting_a_turn_leaves_other_workers_running(session: Session) -> None:
    """A turn cancels an earlier turn, not the warm-up watch, a model switch or
    the context fetch: `exclusive` cancels a worker's whole group."""
    from textual.worker import WorkerState

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        background = app.run_worker(asyncio.Event().wait(), name="warmup-watch")
        await submit_prompt(pilot, "hello")

        assert app._turn_worker is not None
        assert background.state is not WorkerState.CANCELLED
        background.cancel()


async def test_file_links_open_only_inside_the_workspace(
    session: Session, tmp_path: Path, monkeypatch
) -> None:
    """The model writes the links and the files. A document in the workspace
    (the test's tmp_path) opens; a script there, or anything elsewhere, is only
    revealed, so a click never launches it (macOS runs a `.py` on open)."""
    from types import SimpleNamespace

    from makker.interfaces.tui import app as app_module

    opened: list[Path] = []
    revealed: list[Path] = []
    monkeypatch.setattr(app_module, "open_path", opened.append)
    monkeypatch.setattr(app_module, "reveal_path", revealed.append)
    plot = tmp_path / "plot.png"
    script = tmp_path / "run.py"
    elsewhere = tmp_path.parent / f"{tmp_path.name}-elsewhere"
    outside = [elsewhere / "run.command", elsewhere / "report.pdf"]

    app = TUIApp(agent=_stub_agent(), session=session)
    for path in (plot, script, *outside):
        app.on_markdown_link_clicked(
            SimpleNamespace(href=path.as_uri(), prevent_default=lambda: None)
        )

    assert opened == [plot.resolve()]
    assert revealed == [path.resolve() for path in (script, *outside)]


async def test_replacing_the_key_in_use_rebuilds_the_agent(session: Session, monkeypatch) -> None:
    """The model client reads its key when it is built, so a key replaced with
    `/key` for the model in use rebuilds the agent; a key for another provider
    leaves it alone."""
    from textual.widgets import Input

    from makker.interfaces.tui.model_menu import ApiKeyModal

    monkeypatch.setenv("OPENAI_API_KEY", "sk-old")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-old")
    calls: list[str] = []

    def factory(model_id: str, dirs):
        calls.append(model_id)
        return _stub_agent(), None

    app = TUIApp(
        agent=_stub_agent(),
        session=session,
        model_label="openai:gpt-5.4-mini",
        agent_factory=factory,
    )
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        for provider, key in (("openai", "sk-new"), ("anthropic", "sk-ant-new")):
            await app._handle_command(f"/key {provider}")
            await pilot.pause()
            assert isinstance(app.screen, ApiKeyModal)
            app.screen.query_one("#api-key-input", Input).value = key
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()

        assert calls == ["openai:gpt-5.4-mini"]
        notes = [block.content_text for block in app.query(MessageBlock)]
        assert any("`openai:gpt-5.4-mini` uses it from the next turn" in note for note in notes)


async def test_a_figure_a_tool_made_gets_a_line_of_its_own(session: Session) -> None:
    """A plot or report is not a step: it is shown like what the agent says, a
    line of its own after the work that made it, and opens its file on a click."""
    from makker.interfaces.tui.steps import ArtifactLine, StepGroup
    from makker.trace import schema
    from makker.trace.schema import artifact_payload

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        args = {"code": "lines(1:3)", "caption": "Saturation at day 30"}
        await app._render_message(
            TurnToolEvent(event="started", tool_name="plot_julia", tool_call_id="p1", args=args)
        )
        session.trace.append(
            schema.ARTIFACT,
            artifact_payload(
                path="artifacts/sat.png", mime="image/png", caption=args["caption"], kind="plot"
            ),
        )
        await app._render_message(
            TurnToolEvent(event="finished", tool_name="plot_julia", tool_call_id="p1", content="ok")
        )
        await pilot.pause()

        (line,) = app.query(ArtifactLine)
        assert str(line.content).startswith("▣ Plot  Saturation at day 30")
        assert line.path == session.output_dir / "artifacts/sat.png"
        log = list(app.query_one("#log").children)
        (group,) = app.query(StepGroup)
        assert log.index(group) < log.index(line) and not group.live

        opened: list[Path] = []
        app._open_file = opened.append  # type: ignore[method-assign]
        await pilot.click(ArtifactLine)
        assert opened == [line.path]


async def test_the_plan_and_status_line_show_while_a_turn_runs(session: Session) -> None:
    from makker.interfaces.tui.steps import LiveStatus, PlanView

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        status = app.query_one(LiveStatus)
        plan = app.query_one(PlanView)
        assert not status.has_class("active") and not plan.has_class("active")

        app._busy = True
        todos = [{"content": "Run it", "status": "in_progress"}]
        await app._render_message(
            TurnToolEvent(
                event="requested", tool_name="write_todos", tool_call_id="t", args={"todos": todos}
            )
        )
        await pilot.pause(0.2)
        assert plan.has_class("active") and status.has_class("active")
        assert "Working" in str(status.content)
        # The plan is the plan, not a step of the work.
        assert not app._tool_blocks

        await app._finish_turn()
        await pilot.pause(0.2)
        assert not plan.has_class("active") and not status.has_class("active")


async def test_skills_command_lists_skills_and_slash_name_calls_one_up(session: Session) -> None:
    from makker.agent.skills import user_skills_dir

    skill = user_skills_dir() / "house-style" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: house-style\ndescription: Our figure conventions.\n---\nUse SI units.\n",
        encoding="utf-8",
    )
    agent = _stub_agent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)

        await app._handle_command("/skills")
        await pilot.pause()
        cards = [b for b in app.query(MessageBlock) if b.border_title == "Skills"]
        assert cards and "/house-style" in cards[0].content_text
        assert "Our figure conventions." in cards[0].content_text

        assert "/house-style" in [spec.name for spec in app._command_specs()]
        await submit_prompt(pilot, "/house-style tidy this plot")
        assert agent.inputs[-1]["pinned_skills"] == ["house-style"]
        system = [b.content_text for b in app.query(MessageBlock) if b.border_title == "System"]
        assert not any("unknown command" in text for text in system)


def test_the_welcome_names_what_the_session_works_with_but_not_makker_twice() -> None:
    from makker.interfaces.tui.widgets import _render_welcome_message

    assert _render_welcome_message(label="JutulDarcy").startswith(
        "**Makker** is ready for **JutulDarcy**."
    )
    assert _render_welcome_message(label="Makker").startswith("**Makker** is ready.\n")


class _WaitingAgent(ScriptedAgent):
    """An agent whose turns each run until ``end`` lets them, one at a time."""

    def __init__(self) -> None:
        super().__init__([message_part(AIMessage("ok")), values_part([AIMessage("ok")])])
        self.end = asyncio.Semaphore(0)

    async def astream(self, stream_input, *args, **kwargs):
        self.inputs.append(stream_input)
        await self.end.acquire()
        self.inputs.pop()  # the base class records it again
        async for part in super().astream(stream_input, *args, **kwargs):
            yield part

    @property
    def prompts(self) -> list[str]:
        return [inp["messages"][0]["content"] for inp in self.inputs]


async def _soon(pilot, check) -> None:
    for _ in range(100):
        if check():
            return
        await pilot.pause(0.02)
    raise AssertionError("it did not happen")


async def _type(pilot, text: str, key: str) -> None:
    await pilot.press(*text, key)
    await pilot.pause()


async def test_what_is_typed_during_a_turn_waits_for_its_time(session: Session) -> None:
    from makker.interfaces.tui.steps import QueueView

    agent = _WaitingAgent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await _type(pilot, "first", "enter")
        await _soon(pilot, lambda: agent.prompts == ["first"])
        queue = app.query_one("#queue", QueueView)
        assert not queue.has_class("active")

        await _type(pilot, "use metres", "enter")
        await _type(pilot, "then plot it", "tab")
        await _type(pilot, "/add-dir /none/such", "enter")
        await _type(pilot, "/help", "enter")  # needs no rest: it answers at once
        await pilot.press("ctrl+l")  # nor is the answer under way cleared, now or later
        assert app.query_one("#prompt", PromptTextArea).text == ""
        assert queue.has_class("active")
        assert [(i.text, i.after) for i in session.queue.items] == [
            ("use metres", False),
            ("then plot it", True),
            ("/add-dir /none/such", True),
        ]
        assert "next step" in str(queue.content) and "after this turn" in str(queue.content)
        assert any("/transcript" in b.content_text for b in app.query(MessageBlock))
        assert "edit what waits" in app.query_one("#prompt-guide", PromptGuide).message

        # Up takes back the newest, a command or a message, for a change.
        prompt = app.query_one("#prompt", PromptTextArea)
        await pilot.press("up")
        assert prompt.text == "/add-dir /none/such"
        prompt.clear()
        await pilot.press("up")
        assert prompt.text == "then plot it"
        await _type(pilot, " again", "tab")
        await _type(pilot, f"/add-dir {session.output_dir}", "enter")
        await _type(pilot, "with what is there", "enter")

        # The one the turn did not take up any more, then the others in their order.
        agent.end.release()
        await _soon(pilot, lambda: agent.prompts == ["first", "use metres"])
        agent.end.release()
        await _soon(pilot, lambda: agent.prompts[-1] == "then plot it again")
        assert [i.text for i in session.queue.items][1:] == ["with what is there"]
        agent.end.release()
        await _soon(pilot, lambda: agent.prompts[-1] == "with what is there")
        assert session.queue.items == ()
        said = [b.content_text for b in app.query(MessageBlock) if b.border_title == "You"]
        assert said == ["first", "use metres", "then plot it again", "with what is there"]
        assert any("cannot clear" in b.content_text for b in app.query(MessageBlock))
        agent.end.release()
        await wait_until_ready(app)


async def test_a_model_switch_asks_at_once_and_waits_only_to_be_done(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker import credentials

    monkeypatch.setattr(
        credentials, "missing_credential", lambda m: "OPENAI_API_KEY" if "gpt" in m else None
    )
    agent = _WaitingAgent()

    def build(model: str, _dirs: object) -> tuple[object, None]:
        if "broken" in model:
            raise ValueError("no such model")
        return agent, None

    app = TUIApp(agent=agent, session=session, model_label="anthropic:a", agent_factory=build)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await _type(pilot, "first", "enter")
        await _soon(pilot, lambda: agent.prompts == ["first"])

        # A key it lacks is asked for while the user is at it, not when the turn ends.
        await _type(pilot, "/model openai:gpt", "enter")
        await _soon(pilot, lambda: len(app.screen_stack) == 2)
        await pilot.press("escape")
        await _soon(pilot, lambda: len(app.screen_stack) == 1)
        assert session.queue.items == ()

        # A switch and back: the last one holds, though it is the model in use now.
        await _type(pilot, "/model anthropic:b", "enter")
        await _type(pilot, "/model anthropic:a", "enter")
        await _type(pilot, "redo it", "enter")
        agent.end.release()
        await _soon(pilot, lambda: agent.prompts[-1] == "redo it")
        assert app._model_label == "anthropic:a"

        # One that fails: what was meant for the new model does not go to the old.
        await _type(pilot, "/model anthropic:broken", "enter")
        await _type(pilot, "now on the new one", "enter")
        agent.end.release()
        prompt = app.query_one("#prompt", PromptTextArea)
        await _soon(pilot, lambda: prompt.text == "now on the new one")
        await wait_until_ready(app)
        assert len(agent.prompts) == 2 and app._model_label == "anthropic:a"


async def test_tab_sends_a_skill_call_for_after_the_turn(session: Session) -> None:
    from makker.agent.skills import user_skills_dir

    skill = user_skills_dir() / "house-style" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: house-style\ndescription: Our figure conventions.\n---\nUse SI units.\n",
        encoding="utf-8",
    )
    agent = _WaitingAgent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await _type(pilot, "first", "enter")
        await _soon(pilot, lambda: agent.prompts == ["first"])
        await _type(pilot, "/house", "tab")  # not a whole name yet: completed
        assert session.queue.items == ()
        await pilot.press("tab")
        assert [(i.text, i.after) for i in session.queue.items] == [("/house-style", True)]
        await pilot.press("ctrl+g")
        await wait_until_ready(app)


async def test_enter_again_has_the_agent_read_the_message_now(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.interfaces.tui import app as tui

    agent = _WaitingAgent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await _type(pilot, "first", "enter")
        await _soon(pilot, lambda: agent.prompts == ["first"])
        await _type(pilot, "then plot it", "tab")
        await _type(pilot, "use metres", "tab")
        assert "Enter send it now" in app.query_one("#prompt-guide", PromptGuide).message
        await pilot.press("enter")  # a key held a little long is not meant as that
        assert [i.after for i in session.queue.items] == [True, True]

        monkeypatch.setattr(tui, "_SECOND_ENTER_S", 0)
        await pilot.press("enter")
        await _soon(pilot, lambda: agent.prompts[-1].startswith("use metres\n\n[harness]"))
        assert [i.text for i in session.queue.items] == ["then plot it"]
        said = [b.content_text for b in app.query(MessageBlock) if b.border_title == "You"]
        assert said == ["first", "use metres"]
        assert not any("cancelled" in b.content_text for b in app.query(MessageBlock))
        for _ in range(2):
            agent.end.release()
        await _soon(pilot, lambda: agent.prompts[-1] == "then plot it")
        await wait_until_ready(app)


async def test_cancelling_puts_what_waits_back_in_the_prompt(session: Session) -> None:
    agent = _WaitingAgent()
    app = TUIApp(agent=agent, session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await _type(pilot, "first", "enter")
        await _soon(pilot, lambda: agent.prompts == ["first"])
        await _type(pilot, "one", "enter")
        await _type(pilot, "two", "tab")
        await pilot.press(*"draft")
        await pilot.press("ctrl+g")
        await wait_until_ready(app)
        prompt = app.query_one("#prompt", PromptTextArea)
        assert prompt.text == "one\n\ntwo\n\ndraft"
        assert session.queue.items == ()
        await pilot.pause(0.1)
        assert len(agent.inputs) == 1


async def test_a_long_paste_waits_and_comes_back_as_its_mark(session: Session) -> None:
    from textual import events

    from makker.interfaces.tui.steps import QueueView

    agent = _WaitingAgent()
    app = TUIApp(agent=agent, session=session)
    log = "\n".join(f"  step {index}" for index in range(1, 41))
    longer = log + "\n  step 41"
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await _type(pilot, "first", "enter")
        await _soon(pilot, lambda: agent.prompts == ["first"])
        prompt = app.query_one("#prompt", PromptTextArea)
        for text, key in ((log, "enter"), (longer, "tab")):
            app.post_message(events.Paste(text))
            await pilot.pause()
            await _type(pilot, " why", key)
        assert [i.text for i in session.queue.items] == [f"{log} why", f"{longer} why"]
        shown = str(app.query_one("#queue", QueueView).content)
        assert "[Pasted text 1: 40 lines] why" in shown and "[Pasted text 2: 41 lines] why" in shown

        # Taken back it is the mark again, which still stands for the text.
        await pilot.press("up")
        assert prompt.text == "[Pasted text 2: 41 lines] why"
        await pilot.press("!", "tab")
        for sent in (f"{log} why", f"{longer} why!"):
            agent.end.release()
            await _soon(pilot, lambda sent=sent: agent.prompts[-1] == sent)
        said = [b.content_text for b in app.query(MessageBlock) if b.border_title == "You"]
        assert said[1:] == ["[Pasted text 1: 40 lines] why", "[Pasted text 2: 41 lines] why!"]
        agent.end.release()
        await wait_until_ready(app)


async def test_a_message_the_turn_takes_up_shows_where_it_joined(session: Session) -> None:
    from makker.agent.turns import TurnUserMessage

    app = TUIApp(agent=_stub_agent(), session=session)
    async with app.run_test() as pilot:
        await wait_until_ready(app)
        await app._render_message(TurnTextDelta("Running it."))
        await app._render_message(TurnUserMessage("use metres", "m"))
        await app._render_message(TurnTextDelta("In metres."))
        await pilot.pause(0.1)
        blocks = [(b.border_title, b.content_text) for b in app.query(MessageBlock)]
        assert blocks[-3:] == [
            ("Assistant", "Running it."),
            ("You", "use metres"),
            ("Assistant", "In metres."),
        ]
