"""The agent's questions (``makker.agent.ask``) in the TUI: one at a time above the
prompt, an option chosen with the keys, any other answer typed in the prompt."""

from __future__ import annotations

import time

from rich.table import Table
from rich.text import Text
from textual.containers import Vertical
from textual.content import Content
from textual.message import Message
from textual.widgets import Static

from makker.agent.ask import Question


class QuestionMenu(Vertical):
    """The question the turn waits at. The prompt keeps the focus: it hands over the
    keys pressed while it is empty (``press``) and what is typed (``say``)."""

    DEFAULT_CSS = """
    QuestionMenu {
        height: auto;
        padding: 0 1 1 1;
        display: none;
        border-top: solid $surface-lighten-1;
    }

    QuestionMenu.visible {
        display: block;
    }

    QuestionMenu > Static {
        height: auto;
    }

    QuestionMenu > #question-hint {
        color: $text-muted;
    }
    """

    class Answered(Message):
        """Posted when every question is settled, with the answer to each: ``None``
        for one the user skipped."""

        def __init__(self, answers: list[tuple[str, str | None]]) -> None:
            self.answers = answers
            super().__init__()

    # An option is preselected, so an Enter pressed just as a question appears (typed for
    # something else, or twice for the one before) would answer what nobody has read.
    # Enter waits this long.
    confirm_grace_seconds = 0.5

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._questions: list[Question] = []
        self._answers: dict[int, str | None] = {}
        self._at = 0  # the question shown
        self._row = 0  # the option the keys are at
        self._ticked: set[int] = set()  # of a question that takes several
        self._shown_at = 0.0

    def compose(self):
        yield Static("", id="question-text", markup=False)
        yield Static("", id="question-options")
        yield Static("", id="question-hint", markup=False)

    @property
    def visible(self) -> bool:
        return self.has_class("visible")

    def ask(self, questions: list[Question]) -> None:
        self._questions, self._answers = questions, {}
        self._show(0)
        self.add_class("visible")

    def hide(self) -> None:
        self.remove_class("visible")

    def press(self, key: str) -> bool:
        """Take a key pressed in the empty prompt; whether it means something here."""
        options = self._questions[self._at].options
        if key == "escape":
            self._settle(None)
        elif key in ("left", "right"):
            to = self._at + (1 if key == "right" else -1)
            if 0 <= to < len(self._questions):
                self._show(to)
        elif not options:
            return False
        elif key in ("up", "down"):
            step = 1 if key == "down" else -1
            self._row = min(max(self._row + step, 0), len(options) - 1)
            self._refresh()
        elif key == "space" and self._questions[self._at].several:
            self._ticked ^= {self._row}
            self._refresh()
        elif key == "enter":
            if time.monotonic() - self._shown_at >= self.confirm_grace_seconds:
                chosen = sorted(self._ticked) or [self._row]
                self._settle(", ".join(options[i].answer for i in chosen))
        else:
            return False
        return True

    def say(self, text: str) -> None:
        """Answer with what the user typed, beside what is ticked; the letter of an option
        stands for it."""
        answers = [option.answer for option in self._questions[self._at].options]
        named = {chr(65 + i): answer for i, answer in enumerate(answers)}
        ticked = [answers[i] for i in sorted(self._ticked)]
        self._settle(", ".join([*ticked, named.get(text.strip().upper(), text)]))

    def _settle(self, answer: str | None) -> None:
        """The question shown has its answer: go on to the next that has none, or hand
        over the answers."""
        self._answers[self._at] = answer
        count = len(self._questions)
        after = [*range(self._at, count), *range(self._at)]
        following = next((i for i in after if i not in self._answers), None)
        if following is not None:
            self._show(following)
            return
        self.hide()
        asked = enumerate(self._questions)
        self.post_message(self.Answered([(q.question, self._answers[i]) for i, q in asked]))

    def _show(self, at: int) -> None:
        self._at, self._row, self._ticked = at, 0, set()
        self._shown_at = time.monotonic()
        self._refresh()

    def _refresh(self) -> None:
        if not self.is_mounted or not self._questions:
            return
        asked, count = self._questions[self._at], len(self._questions)
        place = (f"  {self._at + 1} of {count}", "$text-muted") if count > 1 else ""
        self.query_one("#question-text", Static).update(
            Content.assemble((asked.question, "bold"), place)
        )
        rows = Table.grid(padding=(0, 1))
        for i, option in enumerate(asked.options):
            here = i == self._row
            tick = ("[x] " if i in self._ticked else "[ ] ") if asked.several else ""
            label = Text(tick + option.answer, style="bold cyan" if here else "")
            label.append("  recommended" if option.recommended else "", style="not bold dim")
            label.append(f"\n{option.description}" if option.description else "", "not bold dim")
            rows.add_row(Text(f"{'>' if here else ' '} {chr(65 + i)}", style=label.style), label)
        options = self.query_one("#question-options", Static)
        options.update(rows)
        options.display = bool(asked.options)
        keys = ["type your answer"]
        if asked.options:
            choose = "space tick · enter send" if asked.several else "enter choose"
            keys = [f"↑/↓ move · {choose}", "or type another answer"]
        more = ["←/→ other questions"] if count > 1 else []
        self.query_one("#question-hint", Static).update(" · ".join([*keys, "esc skip", *more]))


class AnswersBlock(Static):
    """What the agent asked and the user answered, in the log."""

    DEFAULT_CSS = """
    AnswersBlock {
        height: auto;
        margin: 1 0 0 1;
        padding: 0 1;
        border-left: solid $surface-lighten-1;
    }
    """

    def __init__(self, answers: list[tuple[str, str | None]]) -> None:
        lines = [
            Content.assemble(
                (question, "$text-muted"), "\n", answer or ("No answer", "$text-muted italic")
            )
            for question, answer in answers
        ]
        super().__init__(Content("\n\n").join(lines))
