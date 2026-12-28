"""The pages suite with the replies of a model that solves it: the browser an eval opens
on a session, the agent's use of its page there, and the page's own grade.

Needs the built web UI and Chrome, and no Julia.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from inspect_ai import eval as inspect_eval
from langchain_core.messages import AIMessage

from makker.agent import builder
from makker.eval import solver
from makker.eval.tasks.pages import pages, pages_fix
from makker.interfaces.server.app import WEB_DIST_DIR
from makker.lab.fakes import make_scripted_model

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not WEB_DIST_DIR.is_dir(), reason="the web UI is not built"),
]

_TARGET = "anthropic:claude-eval-test"  # a model Makker has a provider for


def _call(tool: str, **arguments: Any) -> AIMessage:
    return AIMessage("", tool_calls=[{"id": f"call_{tool}", "name": tool, "args": arguments}])


_SHOW = _call("show", path="tank.html")
_RUN = """await set("#start", 4.2); await set("Opening", "80 mm"); await set("Pump on", true);
await set("#minutes", 10); await click("Run"); await wait(1700);
return document.querySelector("#level").textContent;"""
_FIX = _call(
    "edit_file",
    file_path="tank.html",
    old_string='$("reset").onclick = () => {',
    new_string='$("reset").onclick = () => {\n    level = null;',
)


@pytest.mark.parametrize(
    ("task", "replies", "passes"),
    [
        (
            pages,
            [
                _SHOW,
                _call("use_page", page="tank.html", script=_RUN),
                AIMessage('ANSWER: {"level": 3.269}'),
            ],
            True,
        ),
        (pages_fix, [_SHOW, _call("use_page", page="tank.html"), _FIX, AIMessage("Mended.")], True),
        (pages_fix, [_SHOW, _call("use_page", page="tank.html"), AIMessage("Mended.")], False),
    ],
    ids=["use", "fix", "fix only said"],
)
def test_a_page_is_used_and_graded_in_the_browser(
    task: Any,
    replies: list[AIMessage],
    passes: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(solver, "makker_model", lambda _name: _TARGET)
    build = builder._resolve_model_for_agent
    monkeypatch.setattr(
        builder,
        "_resolve_model_for_agent",
        lambda model: make_scripted_model(replies) if model == _TARGET else build(model),
    )

    [log] = inspect_eval(
        task(), model="mockllm/model", log_dir=str(tmp_path / "logs"), display="none"
    )

    assert log.status == "success", log.error
    [sample] = log.samples
    said = [message.text for message in sample.messages if message.role == "tool"]
    assert not any("could not be used" in text for text in said), said
    if task is pages:
        assert "The script returned: 3.269 m" in said[-1]
    else:
        # What was wrong is what the grade is about; the rest of the page worked.
        checks = sample.store[solver.STORE_PAGES]
        assert checks["run twice"]["value"] == "2.879"
        assert (checks["after a reset"]["value"] == "3.856") is passes
    assert all(score.value == "C" for score in sample.scores.values()) is passes, sample.scores
