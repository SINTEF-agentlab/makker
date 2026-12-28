"""A study as one HTML file (``makker.study_page``): what it says, the pictures and the steps."""

from __future__ import annotations

import re
from pathlib import Path

from _steps import call, picture, say
from makker.session import Session
from makker.study import Study
from makker.study_page import study_page
from makker.trace import schema


def words(page: str) -> str:
    """What a reader sees of ``page``, on one line."""
    body = re.sub(r"(?s)<style.*?</style>|<title.*?</title>", "", page)
    return " ".join(re.sub(r"<[^>]+>", " ", body).split())


def test_it_has_what_was_tried_and_what_the_answer_rests_on(session: Session) -> None:
    asked = say(session.trace, "At most 15 g")
    ran = call(session.trace, "run_python", {"code": "solve()", "description": "Try it"}, "175.5")
    (session.output_dir / "artifacts/a.png").write_bytes(b"\x89PNG")
    shot = picture(session.trace, ran, "artifacts/a.png", "The <taper>")
    even = {"id": "a", "name": "Even", "values": {"Peak": 185.14}, "outcome": "dropped"}
    taper = {"id": "b", "name": "Taper", "values": {"Peak": 175.5}, "outcome": "kept"}
    study = Study.model_validate(
        {
            "question": "Where should the metal go?",
            "answer": f"In the middle, by {Path.home()}/a.csv.",
            "parts": [
                {
                    "id": "1",
                    "question": "Which is coolest?",
                    "measures": [{"name": "Peak", "unit": "°C"}, {"name": "Unused"}],
                    "tries": [
                        {**even, "steps": [ran], "picture": shot},
                        {**taper, "why": "Coolest", "steps": [ran, 999], "picture": shot},
                    ],
                    "answer": "The taper.",
                },
                {"id": "2", "question": "Does the grid matter?", "from": "b", "answer": "No."},
            ],
            "assumptions": [
                {"id": "A1", "what": "At most 15 g", "by": "user", "steps": [asked]},
                {"id": "A2", "what": "It conducts well", "by": "agent", "effect": "9 °C at 1e-3"},
            ],
            "open": [
                "Does radiation matter?",
                {"question": "How much air does the fan give?", "by": "user"},
            ],
        }
    )

    page = study_page(study, session)
    said = words(page)

    assert "Where should the metal go? In the middle, by ~/a.csv." in said
    # A measure without a number has no column, and a step that is not there no link.
    assert f"Tried What came of it Peak (°C) Steps Even Dropped. 185.1 {ran} " in said
    assert f"Taper Kept. Coolest 175.5 {ran} " in said and "999" not in page
    assert "It grew out of “Taper”, in question 1. No." in said
    assert "Chosen by the agent Effect on the answer Steps It conducts well 9 °C at 1·10⁻³" in said
    assert f"Given by the user Effect on the answer Steps At most 15 g Not tested {asked} " in said
    assert (
        "Still open Does radiation matter? How much air does the fan give? "
        "(Needs a measurement or a decision.)" in said
    )
    # The picture both tries have stands there once, and what was run is in the page.
    assert page.count("<figcaption>The &lt;taper&gt;</figcaption>") == 1
    assert "<pre>175.5</pre>" in page and "At most 15 g</pre>" in page
    assert "http" not in page and str(Path.home()) not in page


def test_it_says_nothing_of_what_the_study_does_not_have(session: Session) -> None:
    say(session.trace, "Hello", schema.MESSAGE_ASSISTANT)
    page = study_page(Study(question="Is it <b>?", answer="Yes."), session)
    assert "<title>Is it &lt;b&gt;?</title>" in page
    assert not re.search("<h2|<table|<figure|<details", page)
