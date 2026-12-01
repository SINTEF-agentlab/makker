"""Eval samples end to end on a scripted model.

No key and no cost, but the real session and Julia kernel that ``makker eval``
runs, on the model a session builds for the target, with a scripted one in its
place. Inspect's mock model only names the target in the log.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("inspect_ai")

from inspect_ai import Task
from inspect_ai import eval as inspect_eval
from inspect_ai.dataset import Sample
from inspect_ai.model import get_model
from langchain_core.messages import AIMessage

from makker.eval.scorers import artifact_produced
from makker.eval.solver import (
    STORE_RUNCONFIG,
    STORE_TRACE_DB,
    SURFACE_ENV,
    makker_solver,
)
from makker.simulators.jutuldarcy import JUTULDARCY
from makker.surfaces import EVAL_SURFACES

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("julia") is None, reason="requires `julia` on PATH"),
]


def _run(task: Task, model: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    [log] = inspect_eval(task, model=model, log_dir=str(tmp_path / "logs"), display="none")
    assert log.status == "success", log.error
    return log


# A model id Makker has a provider for, which the sessions below build.
_TARGET = "anthropic:claude-eval-test"
_USAGE = {"input_tokens": 1_000, "output_tokens": 10, "total_tokens": 1_010}


def _built(monkeypatch: pytest.MonkeyPatch, *replies: AIMessage) -> None:
    """Make the eval's target one Makker builds, and have the build answer ``replies``."""
    from makker.agent import builder
    from makker.eval import solver
    from makker.lab.fakes import make_scripted_model

    resolve = builder._resolve_model_for_agent
    monkeypatch.setattr(solver, "makker_model", lambda _name: _TARGET)
    monkeypatch.setattr(
        builder,
        "_resolve_model_for_agent",
        lambda model: make_scripted_model(list(replies)) if model == _TARGET else resolve(model),
    )


def _reply(text: str = "", *, tool: str | None = None, **arguments: Any) -> AIMessage:
    """A reply with content blocks as providers send them: reasoning, text, calls."""
    calls = [{"id": f"call_{tool}", "name": tool, "args": arguments}] if tool else []
    content: list[Any] = [{"type": "reasoning", "reasoning": "Thinking it over."}]
    content += [{"type": "text", "text": text}] if text else []
    content += [{"type": "tool_call", **call} for call in calls]
    return AIMessage(content=content, tool_calls=calls, usage_metadata=dict(_USAGE))


def _window(log: Any) -> int:
    """The context window the sample's session ran with, from its trace."""
    with sqlite3.connect(log.samples[0].store[STORE_TRACE_DB]) as db:
        [(payload,)] = db.execute("select payload_json from events where kind = 'model'")
    return json.loads(payload)["window"]


def test_the_canary_runs_on_the_model_a_session_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.eval.tasks.canary import canary
    from makker.model_settings import ModelSettings, save_settings
    from makker.paths import user_config_path

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    # The user's own choice for the model, which an eval must neither use nor change.
    save_settings(_TARGET, ModelSettings(context=20_000))
    saved = user_config_path().read_text(encoding="utf-8")
    _built(
        monkeypatch,
        _reply(tool="read_file", file_path="data.jl"),
        _reply(tool="run_julia", code="sum([7, 14, 21, 28, 35])"),
        _reply("105"),
    )
    log = _run(canary(), get_model("mockllm/model"), tmp_path, monkeypatch)

    sample = log.samples[0]
    assert all(score.value == "C" for score in sample.scores.values()), sample.scores
    # Each call the session made is charged to the sample, and its conversation logged.
    assert sample.model_usage["mockllm/model"].total_tokens == 3 * _USAGE["total_tokens"]
    assert [m.role for m in sample.messages].count("tool") == 2
    assert sample.messages[-1].text == "105"
    assert _window(log) == 200_000
    assert user_config_path().read_text(encoding="utf-8") == saved


def test_a_sample_runs_at_the_context_size_it_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _built(monkeypatch, _reply("hi"))
    sample = Sample(input="Say hi.", metadata={"context_window": 50_000})
    log = _run(
        Task(dataset=[sample], solver=makker_solver()), "mockllm/model", tmp_path, monkeypatch
    )
    assert _window(log) == 50_000


def test_the_token_limit_stops_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _built(
        monkeypatch,
        _reply(tool="run_julia", code="1 + 1"),
        _reply(tool="run_julia", code="2 + 2"),
        _reply("done"),
    )
    task = Task(dataset=[Sample(input="Add.")], solver=makker_solver(), token_limit=1_500)
    log = _run(task, "mockllm/model", tmp_path, monkeypatch)

    sample = log.samples[0]
    assert sample.limit is not None and sample.limit.type == "token"
    assert sample.model_usage["mockllm/model"].total_tokens == 2 * _USAGE["total_tokens"]


# A prepared JutulDarcy env, as the plot integration tests take it.
_PLOT_ENV = Path(os.environ.get("MAKKER_TEST_JULIA_PROJECT", JUTULDARCY.julia_env_template_path))


@pytest.mark.parametrize("surface", EVAL_SURFACES)
def test_a_sample_plots_the_way_its_surface_does(
    surface: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.eval import solver
    from makker.simulators.env_setup import manifest_has_package

    if not manifest_has_package(_PLOT_ENV, "WGLMakie"):
        pytest.skip("needs an instantiated JutulDarcy env (MAKKER_TEST_JULIA_PROJECT)")
    monkeypatch.setattr(solver, "_golden_env", lambda *_: _PLOT_ENV)
    monkeypatch.setenv(SURFACE_ENV, surface)
    _built(
        monkeypatch,
        _reply(tool="plot_julia", code="lines(0:0.1:6, sin.(0:0.1:6))", view=True),
        _reply("done"),
    )
    sample = Sample(input="Plot sin.", metadata={"needs_env": True, "needs_display": True})
    task = Task(dataset=[sample], solver=makker_solver(), scorer=artifact_produced(".png"))
    log = _run(task, "mockllm/model", tmp_path, monkeypatch)

    sample = log.samples[0]
    assert all(score.value == "C" for score in sample.scores.values()), sample.scores
    assert sample.store[STORE_RUNCONFIG]["surface"] == surface
    [reply] = [m.text for m in sample.messages if m.role == "tool"]
    # Served live from the session's plot server with no browser connected, or saved.
    lead = "served a live interactive plot" if surface == "web" else "saved plot to"
    assert reply.startswith(lead), reply
