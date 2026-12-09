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
from makker.plugins import environments
from makker.surfaces import EVAL_SURFACES

JUTULDARCY = environments.get("jutuldarcy")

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


def _built_recording(monkeypatch: pytest.MonkeyPatch, *replies: AIMessage) -> list[str]:
    """``_built``, also keeping the system prompt of each model call."""
    from makker.agent import builder
    from makker.eval import solver
    from makker.lab.fakes import ScriptedChatModel

    prompts: list[str] = []

    class Recording(ScriptedChatModel):
        def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
            prompts.append(str(messages[0].content))
            return super()._generate(messages, *args, **kwargs)

    resolve = builder._resolve_model_for_agent
    monkeypatch.setattr(solver, "makker_model", lambda _name: _TARGET)
    monkeypatch.setattr(
        builder,
        "_resolve_model_for_agent",
        lambda model: Recording(responses=list(replies)) if model == _TARGET else resolve(model),
    )
    return prompts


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
_PLOT_ENV = Path(os.environ.get("MAKKER_TEST_JULIA_PROJECT", JUTULDARCY.julia.env))


@pytest.mark.parametrize("surface", EVAL_SURFACES)
def test_a_sample_plots_the_way_its_surface_does(
    surface: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.julia import prepared
    from makker.julia.env_setup import manifest_has_package

    if not manifest_has_package(_PLOT_ENV, "WGLMakie"):
        pytest.skip("needs an instantiated JutulDarcy env (MAKKER_TEST_JULIA_PROJECT)")
    monkeypatch.setattr(prepared, "project_env", lambda *_: prepared.Made(_PLOT_ENV))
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


def _skill_folder(tmp_path: Path, name: str = "sum-rates") -> Path:
    """A skill with a trigger query and a case that needs an input file."""
    folder = tmp_path / "my-skills" / name
    (folder / "evals" / "files").mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Sum a column of rates. Use for rate totals.\n---\n\n"
        "Read the file, then add the rates up in Julia.\n",
        encoding="utf-8",
    )
    (folder / "evals" / "files" / "rates.csv").write_text("t,rate\n0,1\n1,2\n", encoding="utf-8")
    (folder / "evals" / "eval_queries.json").write_text(
        json.dumps(
            [{"query": "What do the rates in rates.csv add up to?", "should_trigger": True}]
        ),
        encoding="utf-8",
    )
    (folder / "evals" / "evals.json").write_text(
        json.dumps(
            {
                "skill_name": name,
                "evals": [
                    {
                        "id": 1,
                        "prompt": "Add up the rates.",
                        "files": ["evals/files/rates.csv"],
                        "assertions": ["The reply says the rates add up to 3"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return folder


def test_a_trigger_query_stops_once_the_skill_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.eval.skill_tests import (
        Arm,
        arm_environment,
        load_skill_tests,
        trigger_results,
        trigger_task,
    )

    folder = _skill_folder(tmp_path)
    prompts = _built_recording(
        monkeypatch,
        _reply(tool="read_file", file_path="/anywhere/sum-rates/SKILL.md"),
        _reply("not reached"),
    )
    task = trigger_task(load_skill_tests(folder), plugins=["jutuldarcy"], runs=2)
    with arm_environment(Arm("with skill", (str(folder),))):
        log = _run(task, "mockllm/model", tmp_path, monkeypatch)

    [result] = trigger_results([log])
    assert (result.loaded, result.runs, result.passed) == (2, 2, True)
    # The agent was offered a copy of the skill, listed as a user's own, without its tests.
    assert len(prompts) == 2
    assert "**User Skills**" in prompts[0] and "Under test" not in prompts[0]
    [copy] = [line for line in prompts[0].splitlines() if "sum-rates/SKILL.md" in line]
    assert str(folder) not in copy
    for sample in log.samples:
        # Stopped at the read: one model call each, and no reply.
        assert sample.model_usage["mockllm/model"].total_tokens == _USAGE["total_tokens"]
        runconfig = sample.store[STORE_RUNCONFIG]
        assert runconfig["skills_under_test"] == ["sum-rates"]
        assert "sum-rates" in runconfig["skills_sha256"]


def test_a_trigger_query_the_agent_answers_without_the_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.eval.skill_tests import (
        Arm,
        arm_environment,
        load_skill_tests,
        trigger_results,
        trigger_task,
    )

    folder = _skill_folder(tmp_path)
    _built(monkeypatch, _reply("They add up to 3."))
    task = trigger_task(load_skill_tests(folder), plugins=["jutuldarcy"], runs=1)
    with arm_environment(Arm("with skill", (str(folder),))):
        log = _run(task, "mockllm/model", tmp_path, monkeypatch)

    [result] = trigger_results([log])
    assert (result.loaded, result.runs, result.passed) == (0, 1, False)
    assert log.samples[0].scores["skill_triggered"].value == "I"


def test_a_case_runs_with_the_skill_and_without(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent import builder
    from makker.eval import solver
    from makker.eval.skill_tests import (
        arm_environment,
        case_tasks,
        load_skill_tests,
        render_comparison,
        skill_arms,
    )
    from makker.lab.fakes import make_scripted_model

    folder = _skill_folder(tmp_path)
    grader = "anthropic:claude-grader-test"
    verdict = AIMessage(content='{"assertion_results": [{"passed": true, "evidence": "says 3"}]}')
    agent = (_reply(tool="read_file", file_path="rates.csv"), _reply("They add up to 3."))
    resolve = builder._resolve_model_for_agent
    monkeypatch.setattr(solver, "makker_model", lambda _name: _TARGET)
    monkeypatch.setattr(
        builder,
        "_resolve_model_for_agent",
        lambda model: (
            make_scripted_model([verdict])
            if model == grader
            else make_scripted_model(list(agent))
            if model == _TARGET
            else resolve(model)
        ),
    )
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    tests = load_skill_tests(folder)
    results = {}
    for arm in skill_arms(str(folder)):
        with arm_environment(arm):
            [log] = inspect_eval(
                case_tasks(tests, plugins=["jutuldarcy"], grader=grader),
                model="mockllm/model",
                log_dir=str(tmp_path / "logs"),
                display="none",
            )
        assert log.status == "success", log.error
        results[arm.label] = [log]

    for label, [log] in results.items():
        sample = log.samples[0]
        assert sample.input.endswith("Input files: rates.csv")
        assert sample.scores["assertions_hold"].value == "C", sample.scores
        # The input file was in the workspace: the agent's read of it worked.
        [read] = [m.text for m in sample.messages if m.role == "tool"]
        assert "0,1" in read, (label, read)
        under_test = sample.store[STORE_RUNCONFIG]["skills_under_test"]
        assert under_test == (["sum-rates"] if label == "with skill" else [])
    table = render_comparison(results, skill="sum-rates")
    assert table.splitlines()[0].split() == ["with", "skill", "without"]
    assert "1/1" in table


def test_a_run_without_a_bundled_skill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from makker.eval.skill_tests import arm_environment, skill_arms

    prompts = _built_recording(monkeypatch, _reply("hi"))
    _, without = skill_arms("ensembles")
    with arm_environment(without):
        log = _run(
            Task(dataset=[Sample(input="Say hi.")], solver=makker_solver()),
            "mockllm/model",
            tmp_path,
            monkeypatch,
        )
    runconfig = log.samples[0].store[STORE_RUNCONFIG]
    assert runconfig["skills_off"] == ["ensembles"]
    assert "ensembles" not in runconfig["skills_sha256"]
    assert "plotting-basics" in runconfig["skills_sha256"]
    # And the agent was not offered it.
    [prompt] = prompts
    assert "plotting-basics/SKILL.md" in prompt
    assert "ensembles/SKILL.md" not in prompt


def test_a_sample_has_the_plugins_its_folder_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from inspect_ai.scorer import includes

    prompts = _built_recording(
        monkeypatch, _reply(tool="read_file", file_path="note.txt"), _reply("42")
    )
    sample = Sample(
        input="What does note.txt say?",
        target="42",
        metadata={"plugins": ["opm"], "fixtures": {"note.txt": "42\n"}},
    )
    task = Task(dataset=[sample], solver=makker_solver(), scorer=includes())
    [ran] = _run(task, "mockllm/model", tmp_path, monkeypatch).samples

    assert [score.value for score in ran.scores.values()] == ["C"]
    runconfig = ran.store[STORE_RUNCONFIG]
    assert runconfig["plugins"] == ["opm"]
    # The plugin's skills and its part of the prompt are the session's, and the
    # solver's default plugin's are not.
    assert "opm-flow-results" in runconfig["skills_sha256"]
    assert "jutuldarcy-overview" not in runconfig["skills_sha256"]
    assert "## OPM Flow" in prompts[0] and "Active simulator" not in prompts[0]
    assert "eval-opm" in ran.store[STORE_TRACE_DB]
