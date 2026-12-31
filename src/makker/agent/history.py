"""``history``: what was said and run before, in this session and the project's others.

A session's trace has every message and every call with its result, also what was compacted
out of the conversation, so nothing has to be written down to be found again.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import math
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from pathlib import Path

import regex
from langchain_core.tools import BaseTool

from makker import study
from makker.agent.tool_output import error_reply_tool
from makker.paths import workspace_root
from makker.preview import shorten, shorten_single_line
from makker.session import Session, SessionInfo, list_sessions
from makker.trace.steps import AGENT, USER, Step, cut, read_steps

# What an answer holds at most, in characters, and what a line of it does.
_MOST = 16_000
_LINE = 220
# What an outline gives a call and a message, in characters, until it fits. What was said tells
# what came of a session, so the calls are cut short first, and of a long session only counted.
_WIDTHS = ((220, 3000), (110, 3000), (55, 3000), (0, 3000), (0, 1000), (0, 400), (0, 200))
# So many steps found in one session are shown with some of their lines, more with one each.
_FEW, _MANY = 15, 50
# Seconds a pattern has to go through it all. One such as "a.*b.*c" can stay at a long line
# of output for hours, and Python's own ``re`` lets nothing else run meanwhile.
_PATIENCE = 5

# What a compacted conversation says of the messages it no longer has: deepagents' words,
# and ours.
_SAVED = re.compile(r"The full conversation history has been saved to .* for details\.")
_LOOK_UP = "All of it is still there to look up with `history`."


def make_history_tool(session: Session) -> BaseTool:
    @error_reply_tool
    async def history(search: str = "", steps: str = "", session_id: str = "") -> str:
        """Look up what was said and run before: earlier in this session, also what is no longer
        in the conversation, and in the project's other sessions. Everything is there, each
        message and each call with its code and output, as a numbered step.

        Give nothing for an outline of this session and a list of the others.

        Args:
            search: Words to find, or a regular expression. Gives the steps of this session that
                have them, and of the other sessions what they have.
            steps: Steps to read, by number: "120", in full, or "118-125, 140", where long
                ones lose their middle.
            session_id: Another session, to look in that one: alone, for an outline of it.
        """
        return await asyncio.to_thread(
            _answer, session, search.strip(), steps.strip(), session_id.strip()
        )

    return history


def other_sessions(session: Session, most: int = 5) -> str:
    """The project's other sessions for the prompt, the newest first: an agent that knows of
    them looks there for what was tried before, and one that does not says nothing was."""
    others = [_named(info) for info in _others(session) if info.title]
    older = len(others) - most
    return ", ".join(others[:most]) + (f" and {older} older" if older > 0 else "")


def point_to_history() -> None:
    """Have a compacted conversation say that ``history`` has the rest of it.

    deepagents names the file it saved the messages to instead, which holds this
    conversation only and has no numbers to refer to. Idempotent, so it is safe to call
    on every agent build.
    """
    from deepagents.middleware.summarization import SummarizationMiddleware

    stock = SummarizationMiddleware._build_new_messages_with_path
    if hasattr(stock, "__wrapped__"):
        return

    @functools.wraps(stock)
    def built(self, summary, file_path):
        messages = stock(self, summary, file_path)
        for message in messages:
            message.content = _SAVED.sub(_LOOK_UP, message.content)
        return messages

    SummarizationMiddleware._build_new_messages_with_path = built


def _answer(session: Session, search: str, steps: str, session_id: str) -> str:
    others = _others(session)
    if session_id and session_id != session.session_id:
        named = [info for info in others if info.session_id.startswith(session_id)]
        if len(named) != 1:
            return f"ERROR: there is no session {session_id}.\n\n{_listed(others)}"
        where, place, others = named[0].state_dir, f"session {named[0].session_id}", []
    else:
        where, place = session.state_dir, "this session"
    own = _steps(where)
    if steps:
        return _read(own, steps, place)
    if search:
        return _searched(own, place, others, search)
    written = study.load(where)
    known = f"The study as of step {written.upto}:\n\n{written.text()}" if written else ""
    folder = f"{session.workspace or workspace_root()}{os.sep}"
    parts = [known, _outline(own, folder), _listed(others)]
    return "\n\n".join(filter(None, parts)) or f"Nothing was said or run in {place}."


def _others(session: Session) -> list[SessionInfo]:
    sessions = list_sessions(session.state_dir.parent.parent)
    return [info for info in sessions if info.session_id != session.session_id]


def _steps(state_dir: Path) -> list[Step]:
    try:
        return [step for step in read_steps(state_dir) if step.kind != "history"]
    except sqlite3.Error:  # one that never got to write, as on a full disk
        return []


# --- finding -----------------------------------------------------------------


def _searched(own: list[Step], place: str, others: Sequence[SessionInfo], search: str) -> str:
    (here, *there), lines = _found([own, *(_steps(info.state_dir) for info in others)], search)
    out = []
    if here:
        most = 3 if len(here) <= _FEW else 1
        out.append(f"In {place}, {_counted(len(here), 'step')}:")
        for step in here[:_MANY]:
            found = lines(step)
            more = f" (and {len(found) - most} more lines)" if len(found) > most else ""
            out += [f"#{step.id} {step.kind}{more}", *(f"  {line}" for line in found[:most])]
        if len(here) > _MANY:
            out.append(f"… and {len(here) - _MANY} more: search for something narrower.")
    elsewhere = [(info, steps) for info, steps in zip(others, there, strict=True) if steps]
    if elsewhere:
        out += ["", "In other sessions (`session_id` to look in one):"]
    for info, steps in elsewhere[:20]:
        out.append(f"{_named(info)}, {_counted(len(steps), 'step')}:")
        # What was said of it tells more than how it was run, and the last word most.
        told = sorted(steps, key=lambda step: (not step.is_message, -step.id))
        for step in told[: 1 if here else 4]:
            out.append(f"  #{step.id} {step.kind}: {next(iter(lines(step)), '')}")
    return "\n".join(out).strip() or f"Nothing in this project's sessions has {search!r}."


def _found(
    sessions: Sequence[list[Step]], search: str
) -> tuple[list[list[Step]], Callable[[Step], list[str]]]:
    """The steps of each session that have ``search``, and what gives the lines of one that
    do. Where none has it as it stands, the steps that have most of its words, a rare word
    counting for more than a common one."""
    how = regex.IGNORECASE | regex.MULTILINE
    try:
        wanted = regex.compile(search, how)
    except regex.error:
        wanted = regex.compile(regex.escape(search), how)
    until = time.monotonic() + _PATIENCE

    def has(step: Step) -> bool:
        if (left := until - time.monotonic()) <= 0:
            raise TimeoutError
        return wanted.search(step.text, timeout=left, concurrent=True) is not None

    with suppress(TimeoutError):  # its words are looked for then
        exact = [[step for step in steps if has(step)] for steps in sessions]
        if any(exact):
            return exact, functools.partial(_lines, wanted)

    # The longest first, which says the most of words that are equally rare.
    named = {word.lower() for word in re.findall(r"\w(?:[\w.+-]*\w)?", search)}
    words = sorted(named, key=lambda word: (-len(word), word))
    texts = [[step.text.lower() for step in steps] for steps in sessions]
    count = {word: sum(word in text for steps in texts for text in steps) for word in words}
    total = sum(map(len, texts))
    weight = {word: math.log(1 + total / n) for word, n in count.items() if n}

    def worth(text: str) -> float:
        return sum(weight[word] for word in weight if word in text)

    worths = [[worth(text) for text in steps] for steps in texts]
    enough = 0.7 * max((most for steps in worths for most in steps), default=0)
    best = [
        [step for step, most in zip(steps, found, strict=True) if most and most >= enough]
        for steps, found in zip(sessions, worths, strict=True)
    ]

    def lines(step: Step) -> list[str]:
        text = step.text.lower()
        rarest = max((word for word in weight if word in text), key=weight.__getitem__)
        found = _lines(regex.compile(regex.escape(rarest), how), step)
        return sorted(found, key=lambda line: -worth(line.lower()))

    return best, lines


def _lines(wanted: regex.Pattern[str], step: Step) -> list[str]:
    """The lines of ``step`` that have ``wanted``, each cut to what is around it."""
    text, found = step.text, {}
    with suppress(TimeoutError):
        for hit in wanted.finditer(text, timeout=1, concurrent=True):
            start = text.rfind("\n", 0, hit.start()) + 1
            if start in found:
                continue
            end = text.find("\n", start)
            line, at = text[start : end if end >= 0 else None], hit.start() - start
            begin = max(0, at - _LINE // 2) if len(line) > _LINE else 0
            came_out = "→ " if start > len(step.said) else ""
            cut_off = "..." if begin else ""
            found[start] = came_out + cut_off + shorten_single_line(line[begin:], _LINE)
    return list(found.values())


# --- reading -----------------------------------------------------------------


def _read(steps: list[Step], numbers: str, place: str) -> str:
    spans = re.findall(r"(\d+)(?:\s*-\s*#?(\d+))?", numbers)
    wanted = [(int(first), int(last or first)) for first, last in spans]
    chosen = [step for step in steps if any(a <= step.id <= b for a, b in wanted)]
    if not chosen:
        last = steps[-1].id if steps else 0
        return f"ERROR: {place} has no step {numbers}; the last one is {last}."
    # One is given whole, however long, and several share the room there is.
    most = _MOST if len(chosen) > 1 else sys.maxsize
    each = max(600, most // len(chosen))
    out = []
    for step in chosen:
        failed = ", failed" if step.failed else ""
        out.append(f"#{step.id} {step.kind}, {step.when:%d %b %Y %H:%M}{failed}")
        out.append(cut(step.said, each // 2 if step.result else each))
        if step.result:
            out.append(f"→ {cut(step.result, max(each // 2, each - len(step.said)))}")
        out += [f"[picture {shot.path}: {shot.caption}]" for shot in step.pictures]
        out.append("")
    return cut("\n".join(out), 2 * most)


def _outline(steps: Sequence[Step], folder: str) -> str:
    """What was said and run, in order, the files named as in the project's ``folder``."""
    text = ""
    for call, message in _WIDTHS:
        text = "\n".join(_outlined(steps, folder, call, message))
        if len(text) <= _MOST:
            break
    return cut(text, 2 * _MOST)


def _outlined(steps: Sequence[Step], folder: str, call: int, message: int) -> Iterator[str]:
    told = [step for step in steps if not step.looks_up]
    for was_said, group in itertools.groupby(told, lambda step: step.kind in (USER, AGENT)):
        some = list(group)
        if not was_said and not call:
            kinds = Counter(step.kind for step in some)
            ran = ", ".join(f"{n} {kind}" if n > 1 else kind for kind, n in kinds.items())
            last = f"-{some[-1].id}" if len(some) > 1 else ""
            yield f"#{some[0].id}{last} {ran}"
            continue
        for step in some:
            said = step.said.replace(folder, "")
            said = shorten(said, message) if was_said else shorten_single_line(said, call)
            came = shorten_single_line((step.result or "").replace(folder, ""), call // 2)
            failed = " (failed)" if step.failed else ""
            yield f"#{step.id} {step.kind}{failed}: {said}{f' → {came}' if came else ''}"


def _listed(others: Sequence[SessionInfo]) -> str:
    # One that was opened and never used has no title and no steps.
    used = (info for info in others if info.title or _steps(info.state_dir))
    listed = []
    for info in itertools.islice(used, 40):
        written = study.load(info.state_dir)
        answer = f": {written.answer} (as of step {written.upto})" if written else ""
        listed.append(_named(info) + answer)
    if next(used, None):
        listed.append("… and older ones, which a search goes through too.")
    head = "Other sessions of this project, the newest first:"
    return "\n".join([head, *listed]) if listed else ""


def _named(info: SessionInfo) -> str:
    return f"{info.session_id} “{info.title or 'untitled'}”"


def _counted(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"
