"""Multi-line prompt input for the Makker TUI."""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable
from typing import ClassVar

from textual import events
from textual.binding import Binding
from textual.message import Message
from textual.widgets import TextArea
from textual.widgets.text_area import Edit, EditResult, Location

# A paste longer than this shows as one line in the prompt (as in the web UI).
_PASTE_LINES = 30
_PASTE_CHARS = 4_000
_PASTE_MARK = re.compile(r"\[Pasted text \d+: [^\]]*\]")


class PromptTextArea(TextArea):
    """Chat-style prompt: Enter submits, Shift+Enter inserts a newline.

    A long paste shows as a mark, ``[Pasted text 1: 300 lines]``, which stands for
    the text until the prompt is submitted. An edit takes a mark as one character.
    """

    DEFAULT_CSS = """
    PromptTextArea {
        height: auto;
        min-height: 1;
        max-height: 8;
        width: 1fr;
        border: none;
        background: transparent;
        padding: 0;
        overflow-y: auto;
    }

    PromptTextArea:focus {
        border: none;
    }
    """

    BINDINGS: ClassVar[list[Binding]] = [
        Binding(
            "shift+enter,ctrl+enter,alt+enter",
            "insert_newline",
            "New Line",
            show=False,
            priority=True,
        ),
        Binding(
            "ctrl+up,ctrl+arrow_up,ctrl+p",
            "history_previous",
            "Previous Input",
            show=False,
            priority=True,
        ),
        Binding(
            "ctrl+down,ctrl+arrow_down,ctrl+n",
            "history_next",
            "Next Input",
            show=False,
            priority=True,
        ),
    ]

    _NEWLINE_KEYS: ClassVar[frozenset[str]] = frozenset(
        key
        for binding in BINDINGS
        if binding.action == "insert_newline"
        for key in binding.key.split(",")
    )

    _HISTORY_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "ctrl+up",
            "ctrl+down",
            "ctrl+arrow_up",
            "ctrl+arrow_down",
            "ctrl+p",
            "ctrl+n",
        }
    )

    class Submitted(Message):
        """Posted when the user submits the prompt, with what it showed."""

        def __init__(self, value: str) -> None:
            self.value = value
            super().__init__()

    class HistoryPrevious(Message):
        """Request the previous history entry."""

        def __init__(self, current_text: str) -> None:
            self.current_text = current_text
            super().__init__()

    class HistoryNext(Message):
        """Request the next history entry."""

    def __init__(self, *, placeholder: str = "", id: str | None = None) -> None:
        super().__init__(id=id, soft_wrap=True, show_line_numbers=False)
        self.placeholder = self._invitation = placeholder
        # What the user could send next, shown in the empty prompt: Tab takes it up.
        self.offered = ""
        self._in_history = False
        self._skip_changed_events = 0
        # The pasted text by its mark. Kept for the session, so a prompt recalled
        # from the history has its text.
        self._pastes: dict[str, str] = {}
        self._empty_key_handler: Callable[[str], bool | Awaitable[bool]] | None = None

    def set_empty_key_handler(
        self,
        handler: Callable[[str], bool | Awaitable[bool]] | None,
    ) -> None:
        self._empty_key_handler = handler

    def offer(self, text: str) -> None:
        """Show ``text`` in the empty prompt as what the user could send, or with ""
        the invitation again."""
        self.offered = text
        self.placeholder = text or self._invitation

    @property
    def value(self) -> str:
        return self.text

    @value.setter
    def value(self, text: str) -> None:
        self.load_text(text)
        lines = text.split("\n")
        last_row = max(0, len(lines) - 1)
        self.move_cursor((last_row, len(lines[last_row])))

    @property
    def cursor_position(self) -> int:
        row, col = self.cursor_location
        lines = self.text.split("\n")
        return sum(len(line) + 1 for line in lines[:row]) + col

    @cursor_position.setter
    def cursor_position(self, index: int) -> None:
        index = max(0, min(index, len(self.text)))
        consumed = 0
        for row, line in enumerate(self.text.split("\n")):
            line_len = len(line)
            if consumed + line_len >= index:
                self.move_cursor((row, index - consumed))
                return
            consumed += line_len + 1
        lines = self.text.split("\n")
        last_row = max(0, len(lines) - 1)
        self.move_cursor((last_row, len(lines[last_row])))

    def suppress_next_changed(self) -> None:
        """Skip the next Changed event after a programmatic text replacement."""
        self._skip_changed_events += 1

    def consume_changed_suppression(self) -> bool:
        if self._skip_changed_events <= 0:
            return False
        self._skip_changed_events -= 1
        return True

    def action_insert_newline(self) -> None:
        self.insert("\n")

    async def _on_paste(self, event: events.Paste) -> None:
        text = event.text
        pasted = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        lines = pasted.count("\n") + 1
        if not self.read_only and (lines > _PASTE_LINES or len(pasted) > _PASTE_CHARS):
            size = f"{lines:,} lines" if lines > 1 else f"{len(pasted):,} characters"
            text = f"[Pasted text {len(self._pastes) + 1}: {size}]"
            self._pastes[text] = pasted
        # Textual runs the handler of every class in turn: this one stands for its own.
        event.prevent_default()
        await super()._on_paste(events.Paste(text))

    def full_text(self, value: str) -> str:
        """``value`` with the pasted text in place of its marks."""
        return _PASTE_MARK.sub(lambda mark: self._pastes.get(mark[0], mark[0]), value)

    def with_marks(self, text: str) -> str:
        """``text`` as the prompt shows it, with a mark for each long paste in it."""
        # The longest first: a log pasted twice as it grew holds the shorter one.
        for mark in sorted(self._pastes, key=lambda mark: -len(self._pastes[mark])):
            text = text.replace(self._pastes[mark], mark)
        return text

    def edit(self, edit: Edit) -> EditResult:
        """Make an edit, by any key or by code, that leaves no mark half there."""
        top, bottom = edit.top, edit.bottom
        first, last = self._mark_around(top), self._mark_around(bottom)
        if top != bottom:
            edit.from_location = first[0] if first else top
            edit.to_location = last[1] if last else bottom
        elif first:
            # Text typed inside a mark goes after it, and the cursor with it.
            edit.from_location = edit.to_location = first[1]
            if self.cursor_location == top:
                self.move_cursor(first[1])
        return super().edit(edit)

    def _mark_around(self, location: Location) -> tuple[Location, Location] | None:
        """Where the mark that ``location`` is inside of starts and ends."""
        row, col = location
        for mark in _PASTE_MARK.finditer(self.document.get_line(row)):
            if mark.start() < col < mark.end() and mark[0] in self._pastes:
                return (row, mark.start()), (row, mark.end())
        return None

    def clear(self) -> None:
        """Reset prompt text and scroll position after submit."""
        self.load_text("")
        self.scroll_home(animate=False)

    def action_history_previous(self) -> None:
        self._in_history = True
        self.post_message(self.HistoryPrevious(self.text))

    def action_history_next(self) -> None:
        self._in_history = True
        self.post_message(self.HistoryNext())

    async def _on_key(self, event: events.Key) -> None:
        if self._empty_key_handler is not None and not self.text:
            nav_keys = {"up", "down", "left", "right", "space", "enter", "escape"}
            if event.key in nav_keys:
                result = self._empty_key_handler(event.key)
                if inspect.isawaitable(result):
                    handled = await result
                else:
                    handled = bool(result)
                if handled:
                    event.prevent_default()
                    event.stop()
                    return

        if event.key in self._HISTORY_KEYS:
            event.prevent_default()
            event.stop()
            if event.key in {"ctrl+up", "ctrl+arrow_up", "ctrl+p"}:
                self.action_history_previous()
            else:
                self.action_history_next()
            return

        if event.key in self._NEWLINE_KEYS:
            event.prevent_default()
            event.stop()
            self.insert("\n")
            return

        if event.key == "enter":
            event.prevent_default()
            event.stop()
            value = self.text.strip()
            if value:
                self._in_history = False
                self.post_message(self.Submitted(value))
            return

        await super()._on_key(event)
