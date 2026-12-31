"""The study a session is: what was to be found out, what was tried and what came of
it, and what the answer rests on.

The agent does not keep it, and works as it likes. It is written when somebody looks at
it or a reply sends the user there, from the session's trace, by one call to the
session's model, and brought up to date the same way with the steps that came since. It
lies beside the trace (``study.json``) and holds nothing the trace does not: it can be
written again at any time.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    model_validator,
)

from makker.paths import write_json
from makker.readable import column, powers
from makker.trace.messages import content_to_str, json_in
from makker.trace.steps import MAKKER, USER, Step, cut, read_steps, whole

FILE = "study.json"

# How a reply sends the user to the study: the web UI's link, or the terminal's command.
_SENDS_TO = re.compile(r"\]\(#study\)|(?<![\w./~-])/study(?![\w/-]|\.\w)")


def sends_to(reply: str) -> bool:
    """Whether a reply of the agent sends the user to the study."""
    return bool(_SENDS_TO.search(reply))


# --- what it holds -----------------------------------------------------------

# A model writes it, and slips now and then: a word that is not one of those asked for, one
# thing where a list belongs. Such a slip is read for what it says, and not a reason to ask
# for all of it again.


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _numbers(value: Any) -> list[int]:
    """The step numbers of a list, or of a text such as "12, #15"."""
    return [int(n) for n in re.findall(r"\d+", json.dumps(value))]


def _listed(value: Any) -> list[Any]:
    """A list, also of one thing a model gave by itself, and none for null."""
    return value if isinstance(value, list) else [] if value is None else [value]


def _by_measure(value: Any, measures: Sequence[str]) -> dict[str, float]:
    """The numbers of a try by what they measure, also where a list has them in the
    measures' order."""
    if not isinstance(value, dict):
        value = dict(zip(measures, _listed(value), strict=False))
    read = {name: _number(given) for name, given in value.items()}
    return {name: number for name, number in read.items() if number is not None}


def _open_question(value: Any) -> Any:
    """A question given as a text alone, too."""
    return {"question": value} if isinstance(value, str) else value


def _or(default: str | None) -> WrapValidator:
    """One of the words a field knows, and ``default`` for any other."""

    def read(value: Any, known: ValidatorFunctionWrapHandler) -> Any:
        try:
            return known(str(value).lower())
        except ValidationError:
            return default

    return WrapValidator(read)


Steps = Annotated[list[int], BeforeValidator(_numbers)]
Text = Annotated[str, BeforeValidator(lambda value: powers(whole(str(value or ""))))]
Name = Annotated[str, BeforeValidator(lambda value: whole(str(value)))]
Listed = BeforeValidator(_listed)


class _Part(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Measure(_Part):
    name: Text
    unit: Text = ""
    better: Annotated[Literal["lower", "higher"] | None, _or(None)] = None


class Try(_Part):
    """One of the things tried to answer a question: a hypothesis, a design, a scenario."""

    id: Name
    name: Text
    grew_from: Name | None = Field(None, alias="from")
    values: dict[Text, float] = {}  # by the names of the question's measures
    outcome: Annotated[Literal["kept", "dropped", "open", "failed", "shown"], _or("shown")] = (
        "shown"
    )
    why: Text = ""
    picture: Annotated[int | None, BeforeValidator(lambda v: next(iter(_numbers(v)), None))] = None
    steps: Steps = []


class Question(_Part):
    id: Name
    question: Text
    grew_from: Name | None = Field(None, alias="from")
    measures: Annotated[list[Measure], Listed] = []
    tries: Annotated[list[Try], Listed] = []
    answer: Text = ""

    @model_validator(mode="before")
    @classmethod
    def _measured(cls, part: Any) -> Any:
        """Each try's numbers by the names of what is measured here."""
        names = _names(_object(part).get("measures"))
        tries = [
            {**item, "values": _by_measure(item.get("values"), names)}
            for item in map(_object, _listed(part.get("tries")))
        ]
        return {**part, "tries": tries}


class Assumption(_Part):
    id: Name
    what: Text
    by: Annotated[Literal["user", "agent", "default"], _or("agent")] = "agent"
    why: Text = ""
    effect: Text = ""
    steps: Steps = []


class OpenQuestion(_Part):
    """A question that is left, and who can settle it: the agent with more work, or the user
    with a measurement, a fact of their case or a decision."""

    question: Text
    by: Annotated[Literal["agent", "user"], _or("agent")] = "agent"


class Study(_Part):
    question: Text = ""
    answer: Text = ""
    parts: list[Question] = []
    assumptions: list[Assumption] = []
    open: Annotated[list[Annotated[OpenQuestion, BeforeValidator(_open_question)]], Listed] = []
    # The last event of the trace that is in it.
    upto: int = 0

    def text(self) -> str:
        """The study as Markdown."""
        out = [f"**{self.question}** {self.answer}".strip() if self.question else self.answer]
        for number, part in enumerate(self.parts, 1):
            out += ["", f"**{number}. {part.question}** {part.answer}".strip(), ""]
            out += [_line(item, part.measures) for item in part.tries]
        if self.assumptions:
            out += ["", "**It rests on**", ""]
        for item in self.assumptions:
            effect = item.effect and f"Tried otherwise: {item.effect}"
            said = [
                f"{each.rstrip('.')}."
                for each in (item.what, SAID_BY[item.by], item.why, effect)
                if each
            ]
            out.append(f"- {' '.join(said)}{_named(item.steps)}")
        if self.open:
            out += ["", "**Open**", ""]
            out += [f"- {left.question} {SETTLED_BY[left.by]}".rstrip() for left in self.open]
        return "\n".join(out).strip()


# How the words of the record read to a person.
SAID_BY = {
    "agent": "Chosen by the agent",
    "default": "Taken for granted",
    "user": "Given by the user",
}
SETTLED_BY = {"agent": "", "user": "(Needs a measurement or a decision.)"}
CAME_OF_IT = {
    "kept": "Kept",
    "dropped": "Dropped",
    "open": "Not settled",
    "failed": "Did not finish",
    "shown": "",
}


def _line(item: Try, measures: Sequence[Measure]) -> str:
    """A try in a line: its name, its numbers, what became of it and why."""
    values = [
        f"{measure.name} {item.values[measure.name]:g} {measure.unit}".strip()
        for measure in measures
        if measure.name in item.values
    ]
    told = ", ".join([item.name, *values])
    outcome = CAME_OF_IT[item.outcome] and f" {CAME_OF_IT[item.outcome]}."
    return f"- {told}.{outcome} {item.why}".rstrip() + _named(item.steps)


def _named(steps: Sequence[int]) -> str:
    return f" ({', '.join(f'#{n}' for n in steps)})" if steps else ""


# --- how it is written -------------------------------------------------------

_SYSTEM = """\
You keep the record of a study, from what was said and run in a session of computational \
work. Someone who comes back to it in a month sees from the record what was to be found \
out, what was tried, what came of it, and what the answer rests on. Write only what the \
session shows, with the numbers as they stand there, in the text to about three digits. \
Plain words, no jargon the session does not use. Steps and pictures are named by number \
only where that is asked for, not in the text.

Reply with one JSON object and nothing else:

{
 "question": "<what the whole study is to find out, not only the last part of it, as its \
title: one short question, at most 12 words>",
 "answer": "<the answer to that question as it stands at the end of the session, with the \
numbers that matter, at most 40 words>",
 "parts": [ one for each question the work took up, in the order they came. The causes \
looked at for one thing, or the ways tried to one end, are tries of one question ("What \
lowers the yield?"), and not a question each; what is compared by other numbers is another \
question
  {
   "id": "1", "2", ...
   "question": "<what was to be found out or decided here, at most 10 words>",
   "from": what it grew out of: the id of the try that led to it, or else of the question \
it goes on from; null for a new subject,
   "measures": [ up to three numbers the tries are compared by, first the most telling of \
those that nearly all of them have
     {"name": "<at most 3 words>", "unit": what the numbers are in, such as "°C" or "Wh", or "",
      "better": "lower", "higher", or null when neither is better} ],
   "tries": [ the alternatives, in the order they came: each hypothesis, design, method, \
setting, scenario or fix that was tried
    {
     "id": "a", "b", ... unique in the whole record,
     "name": "<two to five words>",
     "from": the id of the try of this same question whose result led to it, or null; cases \
set side by side, as in a sweep or a set of scenarios, have null,
     "values": the numbers it has for those measures, each by the measure's name, such as \
{"Time": 107, "Order": 1.5}. A measure that it has no one number for is left out, as for a \
sweep that gave a range, which "why" tells; no other quantity stands in for it,
     "outcome": "kept" (what the question was answered with, or the work went on with; \
seldom more than one), "dropped" (ruled out, or worse than another), "open" (not settled), \
"failed" (it did not run to its end), or "shown" (a result in itself, where nothing was to \
be chosen: a scenario, a case of a sensitivity study, a reference, a check),
     "why": "<what it showed and why it was kept or not, at most 20 words, without the numbers \
that stand in its values; say so when the user chose, changed or stopped it>",
     "picture": the number of the picture that shows it best, or null,
     "steps": the numbers of the one to four steps that show it best, such as [12, 15]
    } ],
   "answer": "<what is known when the question is done, at most 30 words>", or null
  } ],
 "assumptions": [ what was taken to be so without being measured, derived or asked for, \
and would change the answer if it were not so: a value, a model, a boundary, something left out
  {
   "id": "A1", "A2", ...
   "what": "<the assumption itself, with its value, at most 15 words: Oil viscosity 2 cP>",
   "by": "user" (the user gave it), "agent" (the agent chose it, also where the user only \
agreed), or "default" (nobody chose it: the software's own value, or something left out \
without a word),
   "why": "<the reason given for it, at most 12 words>", or null,
   "effect": "<how the answer changed when the session tried it otherwise, with numbers, at \
most 12 words: 9 °C hotter at half the value>"; null when it was not tried otherwise,
   "steps": [8]
  } ],
 "order": [ the ids of all the assumptions, by how much they change the answer: the most first ],
 "open": [ the questions that are left, the one the answer hangs on most first; may be empty
  {
   "question": "<at most 12 words>",
   "by": who can settle it: "agent" (more computing or reading would, with what is at hand) \
or "user" (it takes a measurement nobody has given, a fact of their own case or a decision)
  } ]
}

A sweep of one setting, or an optimiser's run, is one try, with its best result; of \
several ideas compared in one run, those that tell most are a try each. Slips in code \
that were put right at once, and a short run to see that something works, are not tries; \
a dead end that taught something is one. Making a plot, a page or a report is no question \
of the study. List the assumptions that could change the answer most, at most ten, and \
among them what nobody said but the answer needs, such as that a sensor reads right; leave \
out what the user stated as the problem and what is true of any computation."""

_UPDATE = """\
The record so far:
{record}

Bring it up to date with the steps below, which came after it. Reply with one JSON object \
that holds only what is new or changed: "question" and "answer", which stay those of the \
whole study and not of its last steps, when the new steps change what is known, also where \
they make an earlier answer less certain, and "parts", "assumptions" and "open" as in the \
record. Give a new or changed part or assumption whole, but in a part only the tries that \
are new or changed; everything keeps its id. "order" and "open", when they changed, are the \
whole lists. "gone": the ids of what was wrong and is to be taken out.

"""

# The most of a session one call is given, in characters, and what a message, the code of
# a call and its result keep of themselves. A long session's calls are cut shorter.
_MOST = 200_000
_MESSAGE, _GIVEN, _RESULT = 3500, 900, 1100


def digest(steps: Sequence[Step], most: int = _MOST) -> str:
    """``steps`` for a model to read in one go: what was said, and the start and end of
    what was run and what came out."""
    share = 1.0
    while len(text := _digest(steps, share)) > most and share > 0.1:
        share *= 0.7
    return whole(cut(text, most))


def _digest(steps: Sequence[Step], share: float) -> str:
    lines: list[str] = []
    for step in steps:
        if step.is_message:
            said = cut(step.said, int(_MESSAGE * max(share, 0.5)))
            lines.append(f"\n#{step.id} {step.kind}: {said}")
        elif step.looks_up:
            lines.append(f"#{step.id} {step.kind}")
        else:
            failed = " (failed)" if step.failed else ""
            lines.append(f"#{step.id} {step.kind}{failed}: {cut(step.said, int(_GIVEN * share))}")
            if step.result:
                lines.append(f"--> {cut(step.result, int(_RESULT * share))}")
            lines += [f"[picture {shot.id}: {shot.caption}]" for shot in step.pictures]
    return "\n".join(lines).strip()


def merged(old: Study, new: Any) -> Study:
    """``old`` with what a reply says is new, changed or gone."""
    new, record = _object(new), old.model_dump(by_alias=True)
    gone = {str(name) for name in _listed(new.get("gone"))}

    def together(old: list[dict[str, Any]], new: Any) -> list[dict[str, Any]]:
        known = {str(item["id"]): item for item in old}
        items = dict(known)
        for item in map(_object, _listed(new)):
            name = str(item.get("id"))
            before = known.get(name, {})
            items[name] = {**before, **item}
            if "tries" in before:
                items[name]["measures"] = _both(before["measures"], item.get("measures"))
                items[name]["tries"] = together(before["tries"], item.get("tries"))
        return [item for name, item in items.items() if name not in gone]

    record["parts"] = together(record["parts"], new.get("parts"))
    for part in record["parts"]:
        part["tries"] = together([], part.get("tries"))
    record["assumptions"] = together(record["assumptions"], new.get("assumptions"))
    # What changes the answer most stands first, and what the order does not name last.
    order = {str(name): place for place, name in enumerate(_listed(new.get("order")))}
    record["assumptions"].sort(key=lambda item: order.get(str(item.get("id")), len(order)))
    for key in ("question", "answer", "open"):
        if new.get(key) is not None:
            record[key] = new[key]
    return Study.model_validate(record)


def _both(old: list[dict[str, Any]], new: Any) -> list[Any]:
    """The measures of a question as an update has them, and those it does not name any
    more: earlier tries have their numbers by them."""
    new = _listed(new)
    return [*new, *(measure for measure in old if measure["name"] not in _names(new))]


def _names(measures: Any) -> list[str]:
    return [Measure.model_validate(measure).name for measure in _listed(measures)]


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{value!r} is not an object")
    return value


def load(state_dir: Path) -> Study | None:
    """The session's study as it was last written, or None."""
    try:
        return Study.model_validate_json((state_dir / FILE).read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return None


async def write(
    state_dir: Path,
    model_id: str,
    *,
    window: int = 0,
    anew: bool = False,
    drafted: Callable[[Study], None] | None = None,
) -> Study:
    """Write the session's study, or bring it up to date with what came since.

    ``window`` is the model's, in tokens: a small one is given less of the session.
    ``drafted`` is given a study written from the start as far as it has come, about twice
    a second. Raises what the model's client raises, and ``ValueError`` for a reply that is
    no study.
    """
    before = None if anew else await asyncio.to_thread(load, state_dir)
    steps = _since(before, await asyncio.to_thread(read_steps, state_dir))
    if not steps:
        return before or Study()
    # About half the window, at three characters a token.
    text = digest(steps, min(_MOST, window * 3 // 2) if window else _MOST)
    if before is None:
        study = await _ask(model_id, f"The session:\n\n{text}", Study(), drafted)
    else:
        record = before.model_dump_json(by_alias=True, exclude={"upto"})
        study = await _ask(model_id, _UPDATE.format(record=record) + text, before)
    study.upto = max(step.until for step in steps)
    await asyncio.to_thread(write_json, state_dir / FILE, study.model_dump(by_alias=True))
    return study


def told(study: Study, steps: Sequence[Step]) -> dict[str, Any]:
    """``study`` for a front end, with what it needs of the steps and pictures it names, and
    the numbers of each try as they are to be read."""
    known = {step.id: step for step in steps}
    shots = {shot.id: shot for step in steps for shot in step.pictures}
    record = study.model_dump(by_alias=True)
    for part in record["parts"]:
        _tabulate(part)
    named = [item for part in record["parts"] for item in part["tries"]] + record["assumptions"]
    for item in named:
        item["steps"] = [n for n in item["steps"] if n in known]
        if item.get("picture") not in shots:
            item["picture"] = None
    seen: set[int] = set()
    for part in record["parts"]:
        # A picture stands under the first question it is of.
        of_it = dict.fromkeys(item["picture"] for item in part["tries"] if item["picture"])
        part["pictures"] = [n for n in of_it if n not in seen]
        seen |= of_it.keys()
    record["steps"] = {
        n: {
            "kind": known[n].kind,
            "call": known[n].call,
            "task": known[n].task,
            "said": cut(known[n].said, 20_000) if known[n].is_message else "",
        }
        for n in sorted({n for item in named for n in item["steps"]})
    }
    record["pictures"] = {
        n: {"path": shots[n].path, "title": shots[n].caption}
        for n in {item["picture"] for item in named if item.get("picture")}
    }
    return record


def _tabulate(part: dict[str, Any]) -> None:
    """Leave the measures of ``part`` that a try has a number for, and write those out."""
    measures, tries = part["measures"], part["tries"]
    columns = [[item["values"].get(measure["name"]) for item in tries] for measure in measures]
    used = [i for i, values in enumerate(columns) if any(v is not None for v in values)]
    written = [column(columns[i]) for i in used]
    part["measures"] = [measures[i] for i in used]
    for n, item in enumerate(tries):
        item["values"] = [columns[i][n] for i in used]
        item["numbers"] = [texts[n] for texts in written]


def shown(state_dir: Path, draft: Study | None = None) -> tuple[dict[str, Any] | None, bool]:
    """The study as it was last written, for a front end, and whether the session has
    done something since. ``draft`` is shown instead: one that is being written."""
    study = draft or load(state_dir)
    steps = read_steps(state_dir)
    return (told(study, steps) if study else None), bool(_since(study, steps))


def _since(study: Study | None, steps: Sequence[Step]) -> list[Step]:
    """Those of ``steps`` that came after ``study`` was written, or got their result. None
    while the user has only asked: a question is read with what was done about it."""
    new = [step for step in steps if step.until > (study.upto if study else 0)]
    return new if any(step.kind not in (USER, MAKKER) for step in new) else []


async def _ask(
    model_id: str,
    text: str,
    before: Study,
    drafted: Callable[[Study], None] | None = None,
) -> Study:
    """``before`` with what the model says is new when it is given ``text``."""
    from langchain_core.utils.json import parse_partial_json

    from makker.agent.builder import chat_model

    model = await asyncio.to_thread(chat_model, model_id)
    asked = [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": text}]
    for last in (False, True):
        said, told_at = "", time.monotonic()
        async for piece in model.astream(asked):
            said += content_to_str(piece.content)
            if drafted and time.monotonic() - told_at > 0.5:
                told_at = time.monotonic()
                with suppress(ValueError):  # too little of it to tell
                    drafted(merged(before, parse_partial_json(said[said.index("{") :])))
        try:
            study = merged(before, json_in(said))
            tries = [item for part in study.parts for item in part.tries]
            if last or not tries or any(item.steps for item in tries):
                return study
            raise ValueError('the "steps" are missing')
        except ValueError as exc:
            if last:
                raise ValueError(f"the model's reply is no study: {exc}") from exc
            asked += [
                {"role": "assistant", "content": said},
                {"role": "user", "content": f"That is not the JSON object asked for: {exc}"},
            ]
    raise AssertionError
