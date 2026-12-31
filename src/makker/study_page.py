"""A study as a page of its own: one HTML file to send on, print or keep.

It has what the side panel shows (``makker.study``), the pictures, and behind each line the
steps it rests on, with their code and output as the trace has them (``agent.evidence``).
It needs neither Makker nor the network, and no model writes it.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from makker.agent.evidence import for_others, with_steps
from makker.session import Session
from makker.study import CAME_OF_IT, SAID_BY, SETTLED_BY, Study, told
from makker.trace.steps import read_steps
from makker.transcript.embed import image_data_uri

_PAGE = Path(__file__).with_name("study_page.html")


def study_page(study: Study, session: Session) -> str:
    """The page of ``study``, which was written of ``session``."""
    steps = read_steps(session.state_dir)
    record = told(study, steps)
    folders = [session.output_dir]
    pictures = {
        number: f'<figure><img alt="" src="{data}">'
        f"<figcaption>{_text(shot['title'])}</figcaption></figure>"
        for number, shot in record["pictures"].items()
        if (data := image_data_uri(shot["path"], folders))
    }
    body = [f'<h1>{_text(study.question)}</h1>\n<p class="answer">{_text(study.answer)}</p>']
    named: dict[str, str] = {}  # what a question can have grown out of, by its id
    for number, part in enumerate(record["parts"], 1):
        body.append(_question(number, part, named, pictures))
        named[part["id"]] = f"question {number}"
        named |= {t["id"]: f"“{t['name']}”, in question {number}" for t in part["tries"]}
    if record["assumptions"]:
        body.append(f"<h2>What it rests on</h2>\n{_assumptions(record['assumptions'])}")
    if study.open:
        questions = "".join(
            f'<li>{_text(left.question)} <span class="aside">{SETTLED_BY[left.by]}</span></li>'
            for left in study.open
        )
        body.append(f"<h2>Still open</h2>\n<ul>{questions}</ul>")
    at = steps[-1].when if steps else datetime.now()
    body.append(
        f"<footer>A summary that a model wrote of a session with Makker, {at.day} {at:%B %Y}. "
        "The number of a step opens what was run, and what came out.</footer>"
    )
    page = _PAGE.read_text(encoding="utf-8")
    page = page.replace("{title}", _text(study.question)).replace("{body}", "\n".join(body))
    return with_steps(page, session)[0]


def _question(
    number: int, part: dict[str, Any], named: dict[str, str], pictures: dict[int, str]
) -> str:
    out = [f"<h2><span>{number}</span>{_text(part['question'])}</h2>"]
    if part["from"] in named:
        out.append(f'<p class="aside">It grew out of {_text(named[part["from"]])}.</p>')
    out.append(f"<p>{_text(part['answer'])}</p>")
    tries = part["tries"]
    heads = [
        f"{measure['name']} ({measure['unit']})" if measure["unit"] else measure["name"]
        for measure in part["measures"]
    ]
    rows = [(t["outcome"], [_text(t["name"]), _came(t)], t["numbers"], t["steps"]) for t in tries]
    if rows:
        out.append(_table(["Tried", "What came of it"], heads, rows))
    if shown := [pictures[n] for n in part["pictures"] if n in pictures]:
        out.append(f'<div class="pictures">{"".join(shown)}</div>')
    return "\n".join(out)


def _assumptions(assumptions: Sequence[dict[str, Any]]) -> str:
    out = []
    for by, whose in SAID_BY.items():
        rows = [
            (
                "",
                [_text(a["what"]) + _aside(a["why"]), _text(a["effect"]) or "Not tested"],
                [],
                a["steps"],
            )
            for a in assumptions
            if a["by"] == by
        ]
        if rows:
            out.append(f"<h3>{whose}</h3>\n{_table(['', 'Effect on the answer'], [], rows)}")
    return "\n".join(out)


def _aside(text: str) -> str:
    return text and f'<br><span class="aside">{_text(text)}</span>'


def _table(
    names: Sequence[str],
    numbers: Sequence[str],
    rows: Sequence[tuple[str, list[str], list[str], list[int]]],
) -> str:
    """A table: what kind each row is, its cells under ``names`` and ``numbers``, and its
    steps in the last column."""
    heads = [_text(name) for name in numbers]
    head = "".join(f"<th>{name}</th>" for name in names)
    head += "".join(f'<th class="number">{name}</th>' for name in heads)
    lines = []
    for kind, texts, values, steps in rows:
        cells = [f"<td>{text}</td>" for text in texts]
        # On a phone, where the heads have no room, each number says what it is.
        pairs = zip(heads, values, strict=True)
        cells += [f'<td class="number" data-name="{name}">{value}</td>' for name, value in pairs]
        links = " ".join(f'<a href="#step-{n}">{n}</a>' for n in steps)
        lines.append(f'<tr class="{kind}">{"".join(cells)}<td class="steps">{links}</td></tr>')
    body = "\n".join(lines)
    return (
        f'<div class="table"><table>\n<thead><tr>{head}<th class="steps">Steps</th></tr></thead>\n'
        f"<tbody>\n{body}\n</tbody></table></div>"
    )


def _came(item: dict[str, Any]) -> str:
    word = CAME_OF_IT[item["outcome"]]
    return " ".join(filter(None, (word and f"<b>{word}.</b>", _text(item["why"]))))


def _text(text: str) -> str:
    """``text`` for the page, with ``~`` for the user's own folder."""
    return html.escape(for_others(text))
