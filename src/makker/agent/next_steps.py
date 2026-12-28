"""The card under a finished turn: where the work stands, and what could follow.

The agent has no part in it. One small call to the session's model reads what the user
asked and the last reply, and says whether something follows from it. Then the card has the
state in a sentence or two, and up to three requests that the user can send with a click.
Many turns get none. The next turn takes the card away.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from pydantic import BaseModel

from makker.trace.messages import content_to_str, json_in
from makker.trace.steps import cut

_SYSTEM = """\
You write the card under the last reply of an agent for computational work, when there is \
something to put on it. Its reader may come back after hours, or may have watched all of \
it. Reply with one JSON object and nothing else:

{"stands": one or two short sentences, together at most 35 words: what is known now, with \
the number that matters, then what it rests on or leaves open,
 "requests": up to three requests the user could send now, the most useful first}

A request is in the user's own voice, at most eight words, and says all by itself what is to \
be done. It builds on what was found: a check the answer still lacks, an assumption that \
could change it, the next step of the work. When the reply ends with a question or an offer, \
the requests answer it. One good request is better than three, and what was offered before \
and not taken up is not offered again, nor what takes a value or a file that only the user has.

Many turns need no card, and then "requests" is []: what was asked for is done and nothing \
hangs on more, it was a small thing or a look back, a page or a file was made of what was \
known, or the work waits for something that only the user has."""

_ASKED, _REPLIED = 900, 7000
# Of what the user asked, the first says what it is all about, and the last where it went.
_LATEST = 4
_MOST = 3
# So many of the requests that earlier cards offered are kept from being offered again.
_OFFERED = 12


class NextSteps(BaseModel):
    stands: str = ""
    requests: list[str] = []


async def propose(
    model_id: str, asked: Sequence[str], reply: str, offered: Sequence[str] = ()
) -> NextSteps | None:
    """The card for a conversation in which the user asked ``asked`` and the agent last
    said ``reply``, or None when nothing useful follows. ``offered`` are the requests of
    earlier cards. Raises what the model's client raises, and ``ValueError`` for a reply
    that is no card."""
    from makker.agent.builder import chat_model

    model = await asyncio.to_thread(chat_model, model_id)
    told = [*asked[:1], *asked[1:][-_LATEST:]]
    passed_over = [request for request in offered if request not in asked][-_OFFERED:]
    parts = [
        ("ASKED", "\n---\n".join(cut(text, _ASKED) for text in told)),
        ("OFFERED BEFORE", "\n".join(passed_over)),
        ("LAST REPLY", cut(reply, _REPLIED)),
    ]
    given = "\n\n".join(f"{name}\n{text}" for name, text in parts if text)
    said = await model.ainvoke(
        [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": given}]
    )
    card = NextSteps.model_validate(json_in(content_to_str(said.content)))
    card.requests = [line.strip().rstrip(".") for line in card.requests if line.strip()][:_MOST]
    return card if card.requests else None
