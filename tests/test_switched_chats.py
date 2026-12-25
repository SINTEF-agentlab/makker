"""A chat goes on when the user moves it to another provider's model."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI

from makker.agent.builder import build_agent
from makker.lab.fakes import FakeJulia
from makker.session import Session

SIGNATURE = "U0lHTkVE"


class RequestMade(Exception):
    """Raised with the request, in place of sending it."""


class Gpt(ChatOpenAI):
    def _get_request_payload(self, input_: Any, **kwargs: Any) -> dict[str, Any]:
        raise RequestMade(json.dumps(super()._get_request_payload(input_, **kwargs)["input"]))


@pytest.mark.parametrize(
    ("thought", "metadata"),
    [
        (
            {"type": "reasoning", "reasoning": "One.", "extras": {"signature": SIGNATURE}},
            {"output_version": "v1"},
        ),
        ({"type": "thinking", "thinking": "One.", "signature": SIGNATURE}, {}),
    ],
    ids=["as Makker saves it", "as Anthropic's client returns it"],
)
async def test_openai_is_not_sent_what_claude_signed(
    tmp_path: Path, thought: dict[str, Any], metadata: dict[str, str]
) -> None:
    """The API refuses the whole chat over it ("Unknown parameter: 'input[2].signature'")."""
    reply = AIMessage(
        content=[thought, {"type": "text", "text": "It is 18."}],
        response_metadata={"model_provider": "anthropic", **metadata},
    )
    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    try:
        model = Gpt(model="gpt-6-luna", api_key="test-key", use_responses_api=True)
        agent, _ = build_agent(session, model=model)
        chat = [HumanMessage("17 + 1?"), reply, HumanMessage("Thanks.")]
        with pytest.raises(RequestMade) as made:
            await agent.ainvoke({"messages": chat})
    finally:
        session.finalize()
    request = str(made.value)
    assert "It is 18." in request and "Thanks." in request
    assert SIGNATURE not in request
