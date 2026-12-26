"""Testing skills: the ``evals/`` files, the tasks built from them, runs with a skill
and without, and their results. Whole runs on a scripted model are in
``tests/integration/test_eval_end_to_end.py``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from inspect_ai._util.registry import registry_info
from inspect_ai.util import Store

from makker.eval import skill_tests
from makker.eval.skill_tests import (
    Arm,
    SkillTestError,
    arm_environment,
    case_tasks,
    load_skill_tests,
    render_comparison,
    render_triggers,
    skill_arms,
    trigger_results,
    trigger_task,
)
from makker.eval.solver import SKILLS_ENV, SKILLS_OFF_ENV, STORE_SKILLS_USED


def _skill(root: Path, name: str = "fit-rates", files: dict[str, Any] | None = None) -> Path:
    """A skill folder, with ``files`` (paths under ``evals/``: text, or JSON data)."""
    folder = root / name
    (folder / "evals").mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Fit rates. Use when fitting rates.\n---\n\nSteps.\n",
        encoding="utf-8",
    )
    for rel, content in (files or {}).items():
        path = folder / "evals" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content)
        path.write_text(text, encoding="utf-8")
    return folder


QUERIES = [
    {"query": "Fit the rates in wells.csv.", "should_trigger": True},
    {"query": "Plot the pressure.", "should_trigger": False},
]


def test_reads_the_agent_skills_test_files(tmp_path: Path) -> None:
    folder = _skill(
        tmp_path,
        files={
            "eval_queries.json": QUERIES,
            "evals.json": {
                "skill_name": "fit-rates",
                "evals": [
                    {
                        "id": 1,
                        "prompt": "Fit the rates.",
                        "expected_output": "A fitted rate.",
                        "files": ["evals/files/data/wells.csv", "evals/notes.txt"],
                        "assertions": ["The reply gives a rate"],
                    },
                    # The older name for assertions, and a name that becomes the id.
                    {
                        "eval_name": "Empty input!",
                        "prompt": "Fit nothing.",
                        "expectations": ["Says so"],
                    },
                    {"id": 1, "prompt": "Again."},
                ],
            },
            "files/data/wells.csv": "t,q\n",
            "notes.txt": "n",
        },
    )
    tests = load_skill_tests(folder)

    assert tests.name == "fit-rates"
    assert [(q.query, q.should_trigger) for q in tests.queries] == [
        ("Fit the rates in wells.csv.", True),
        ("Plot the pressure.", False),
    ]
    assert [c.id for c in tests.cases] == ["1", "empty-input", "1-2"]
    assert tests.cases[1].assertions == ("Says so",)
    assert tests.cases[0].files == (
        (folder / "evals/files/data/wells.csv").resolve(),
        (folder / "evals/notes.txt").resolve(),
    )


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"eval_queries.json": [{"query": "x"}]}, 'entry 1 needs a "query"'),
        ({"eval_queries.json": {"query": "x"}}, "should be a list"),
        ({"eval_queries.json": "[{"}, "eval_queries.json"),
        ({"evals.json": {"skill_name": "other", "evals": []}}, "is for 'other'"),
        ({"evals.json": {"evals": [{"id": 1}]}}, 'case 1 needs a "prompt"'),
        ({"evals.json": {"evals": [{"prompt": "p", "files": ["../SKILL.md"]}]}}, "no file"),
        ({"evals.json": {"evals": [{"prompt": "p", "files": ["/etc/hosts"]}]}}, "no file"),
        (
            {"evals.json": {"evals": [{"prompt": "p", "makker": {"checks": ["rm_rf"]}}]}},
            "is not a check",
        ),
        (
            {"evals.json": {"evals": [{"prompt": "p", "makker": {"expect": {"a": 1}}}]}},
            '"expect" should map names to [value, tolerance]',
        ),
        (
            {"evals.json": {"evals": [{"prompt": "p", "makker": {"expect": [1, 2]}}]}},
            '"expect" should map names',
        ),
        (
            {"evals.json": {"evals": [{"prompt": "p", "makker": {"answer": "x"}}]}},
            '"answer" should map names',
        ),
        (
            {"evals.json": {"evals": [{"prompt": "p", "makker": {"plugins": "opm"}}]}},
            '"plugins" should be a list of plugin names',
        ),
        (
            {"evals.json": {"evals": [{"prompt": "p", "makker": {"time_limit": "1h"}}]}},
            '"time_limit" should be a number',
        ),
        (
            {"evals.json": {"evals": [{"prompt": "p", "makker": {"checks": [5]}}]}},
            "5 is not a check",
        ),
        (
            {
                "evals.json": {
                    "evals": [{"prompt": "p", "makker": {"checks": [{"used_tools": {"x": 1}}]}}]
                }
            },
            "unexpected keyword argument",
        ),
        (
            {"evals.json": {"evals": [{"prompt": "p", "files": "a.csv"}]}},
            '"files" should be a list',
        ),
    ],
)
def test_says_what_is_wrong_with_a_test_file(
    tmp_path: Path, files: dict[str, Any], message: str
) -> None:
    folder = _skill(tmp_path, files=files)
    with pytest.raises(SkillTestError, match=message.replace("[", r"\[").replace("(", r"\(")):
        load_skill_tests(folder)


def test_reads_a_test_file_saved_with_a_byte_order_mark(tmp_path: Path) -> None:
    folder = _skill(tmp_path)
    (folder / "evals" / "eval_queries.json").write_bytes(
        b"\xef\xbb\xbf" + json.dumps(QUERIES).encode("utf-8")
    )
    assert len(load_skill_tests(folder).queries) == 2


def test_a_skill_without_tests_has_none(tmp_path: Path) -> None:
    tests = load_skill_tests(_skill(tmp_path))
    assert (tests.queries, tests.cases) == ((), ())


def test_each_trigger_query_is_a_sample_that_stops_at_the_skill(tmp_path: Path) -> None:
    task = trigger_task(
        load_skill_tests(_skill(tmp_path, files={"eval_queries.json": QUERIES})),
        plugins=["battmo"],
        runs=3,
    )
    samples = list(task.dataset)
    assert [s.input for s in samples] == [q["query"] for q in QUERIES]
    assert samples[1].metadata == {
        "plugins": ["battmo"],
        "should_trigger": False,
        "trigger": {"skill": "fit-rates"},
    }
    assert task.epochs == 3


def test_a_case_puts_its_files_in_the_workspace_and_grades_its_assertions(tmp_path: Path) -> None:
    folder = _skill(
        tmp_path,
        files={
            "files/data/wells.csv": "t,q\n",
            "evals.json": {
                "evals": [
                    {
                        "id": "fit",
                        "prompt": "Fit the rates.",
                        "files": ["evals/files/data/wells.csv"],
                        "assertions": ["The reply gives a rate"],
                        "makker": {
                            "plugins": ["jutuldarcy"],
                            "needs_env": True,
                            "expect": {"rate": [1.8, 0.1]},
                            "checks": [{"used_tools": ["run_julia"]}, "typed_numbers_shown"],
                        },
                    },
                    {"id": "described", "prompt": "Fit.", "expected_output": "A rate."},
                ]
            },
        },
    )

    fit, described = case_tasks(load_skill_tests(folder), plugins=["battmo"], grader=None)
    [sample] = list(fit.dataset)
    assert sample.input == "Fit the rates.\n\nInput files: data/wells.csv"
    assert sample.metadata["fixture_files"] == {
        "data/wells.csv": str((folder / "evals/files/data/wells.csv").resolve())
    }
    assert sample.metadata["plugins"] == ["jutuldarcy"]
    assert sample.metadata["needs_env"] is True
    assert sample.metadata["answer"] == {"rate": "rate"}
    names = [registry_info(s).name.split("/")[-1] for s in fit.scorer]
    assert names == [
        "assertions_hold",
        "numeric_close",
        "used_tools",
        "typed_numbers_shown",
        "skill_read",
        "tool_call_count",
        "julia_probe_count",
    ]
    # A case that names no plugins runs on the ones given; one written before
    # plugins names a simulator.
    assert next(iter(described.dataset)).metadata["plugins"] == ["battmo"]
    older = _skill(
        tmp_path / "older",
        files={"evals.json": {"evals": [{"prompt": "Fit.", "makker": {"simulator": "mocca"}}]}},
    )
    [task] = case_tasks(load_skill_tests(older), plugins=[], grader=None)
    assert next(iter(task.dataset)).metadata["plugins"] == ["mocca"]
    # With no assertions, the expected output is the one to judge.
    graded = described.scorer[0]
    assert registry_info(graded).name.endswith("assertions_hold")
    assert fit.name == "fit-rates-fit"


def test_arms_add_a_folder_or_turn_a_bundled_skill_off(tmp_path: Path) -> None:
    folder = _skill(tmp_path)
    assert skill_arms(str(folder)) == (
        Arm("with skill", (str(folder),)),
        Arm("without"),
    )
    assert skill_arms("ensembles", Arm("", ("/x",), ("pdf",))) == (
        Arm("with skill", ("/x",), ("pdf",)),
        Arm("without", ("/x",), ("pdf", "ensembles")),
    )
    # A folder with a bundled skill's name runs against the bundled one.
    edited = _skill(tmp_path / "mine", name="ensembles")
    assert [arm.label for arm in skill_arms(str(edited))] == ["under test", "built-in"]


def test_an_arm_sets_the_skills_for_its_runs_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SKILLS_OFF_ENV, "pdf")
    monkeypatch.delenv(SKILLS_ENV, raising=False)
    with arm_environment(Arm("x", ("/a", "/b"), ())):
        assert os.environ[SKILLS_ENV] == os.pathsep.join(["/a", "/b"])
        assert SKILLS_OFF_ENV not in os.environ
    assert os.environ[SKILLS_OFF_ENV] == "pdf"
    assert SKILLS_ENV not in os.environ


def test_the_watch_sees_skill_reads_and_says_when_a_trigger_test_can_stop() -> None:
    from makker.agent.turns import TurnSubagentEvent, TurnTextEnd, TurnToolEvent
    from makker.eval.solver import _SkillWatch, skill_read
    from makker.lab.fakes import make_event

    def read(path: str) -> TurnToolEvent:
        return TurnToolEvent(event="requested", tool_name="read_file", args={"file_path": path})

    assert skill_read("read_file", {"file_path": r"C:\skills\fit-rates\SKILL.md"}) == "fit-rates"
    assert skill_read("read_file", {"file_path": "fit-rates/notes.md"}) is None
    assert skill_read("write_file", {"file_path": "fit-rates/SKILL.md"}) is None

    watch = _SkillWatch()
    assert not watch.see(read("/s/ensembles/SKILL.md"))
    assert watch.read == ["ensembles"]

    # One a subagent reads counts too.
    args = {"file_path": "/s/plotting-basics/SKILL.md"}
    inner = make_event(1, "tool_call", {"id": "c", "name": "read_file", "args": args})
    assert not watch.see(TurnSubagentEvent("t1", inner))
    assert watch.read == ["ensembles", "plotting-basics"]

    trigger = _SkillWatch({"skill": "fit-rates", "calls": 2})
    assert not trigger.see(read("/s/ensembles/SKILL.md"))
    assert not trigger.see(TurnTextEnd())
    assert trigger.see(read("/s/fit-rates/SKILL.md"))
    gives_up = _SkillWatch({"skill": "fit-rates", "calls": 2})
    assert not gives_up.see(TurnTextEnd())
    assert gives_up.see(TurnTextEnd())


def _score(value: Any, **metadata: Any) -> SimpleNamespace:
    return SimpleNamespace(value=value, metadata=metadata or None)


def _sample(id: str, scores: dict[str, Any], **extra: Any) -> SimpleNamespace:
    values = {
        "id": id,
        "input": extra.pop("input", f"prompt {id}"),
        "scores": scores,
        "store": extra.pop("store", {}),
        "error": extra.pop("error", None),
        "metadata": extra.pop("metadata", {}),
        "model_usage": {"m": SimpleNamespace(total_tokens=extra.pop("tokens", 1000))},
        "total_time": extra.pop("seconds", 60.0),
        "messages": [],
        "limit": None,
    }
    return SimpleNamespace(**values, **extra)


def _log(task: str, *samples: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(
        eval=SimpleNamespace(task=task, model="openai/m"), samples=list(samples), status="success"
    )


def test_trigger_results_pass_on_the_share_of_runs_that_loaded_the_skill() -> None:
    def runs(id: str, should: bool, loaded: list[bool]) -> list[SimpleNamespace]:
        return [
            _sample(
                id,
                {"skill_triggered": _score("C" if hit == should else "I", triggered=hit)},
                metadata={"should_trigger": should},
            )
            for hit in loaded
        ]

    failed = _sample("query-3", {}, metadata={"should_trigger": False}, error="boom")
    log = _log(
        "fit-rates-triggers",
        *runs("query-1", True, [True, True, False]),
        *runs("query-3", False, [False, False]),
        failed,
        *runs("query-2", True, [True, False, False]),
    )
    results = trigger_results([log])
    assert [(r.loaded, r.runs, r.passed) for r in results] == [
        (2, 3, True),
        (1, 3, False),
        (0, 2, True),
    ]
    # A query whose every run failed has not passed.
    broken = _log("t", _sample("query-1", {}, metadata={"should_trigger": False}, error="boom"))
    assert [(r.runs, r.passed) for r in trigger_results([broken])] == [(0, False)]
    table = render_triggers(results)
    assert "1/3     yes     FAIL    prompt query-2" in table
    assert table.splitlines()[-1] == (
        "Loads for 1 of 2 queries that should load it, and for 0 of 1 that should not."
    )


def test_the_comparison_counts_effort_on_the_runs_that_passed() -> None:
    def run(passed: bool, calls: int, read: bool, **extra: Any) -> SimpleNamespace:
        return _sample(
            "fit",
            {
                "assertions_hold": _score("C" if passed else "I", passed=int(passed), total=1),
                "tool_call_count": _score(calls),
                "skill_read": _score(int(read)),
            },
            store={STORE_SKILLS_USED: ["fit-rates"] if read else []},
            **extra,
        )

    results = {
        "with skill": [_log("t", run(True, 10, True), run(True, 14, True))],
        "without": [_log("t", run(True, 20, False, tokens=4000), run(False, 2, False))],
    }
    lines = render_comparison(results, skill="fit-rates").splitlines()
    assert lines[0].split() == ["with", "skill", "without"]
    rows = {line[5:21].strip(): line[21:].split() for line in lines[1:-1]}
    assert rows["passed"] == ["2/2", "1/2"]
    assert rows["assertions"] == ["2/2", "1/2"]
    # The failed run's 2 calls don't count as efficiency, and one run has no spread.
    assert rows["tool calls"] == ["12", "±", "3", "20"]
    assert rows["tokens"] == ["1k", "4k"]
    assert rows["read the skill"] == ["2/2", "0/2"]


def test_the_comparison_keeps_models_apart() -> None:
    def log(model: str, passed: str) -> SimpleNamespace:
        entry = _log("canary", _sample("x0", {"includes": _score(passed)}))
        entry.eval.model = model
        return entry

    results = {
        "with skill": [log("openai/a", "C"), log("openai/b", "I")],
        "without": [log("openai/a", "C"), log("openai/b", "C")],
    }
    lines = render_comparison(results).splitlines()
    passed = {line.split()[0]: line.split()[3:] for line in lines if " passed " in line}
    assert passed == {"a": ["1/1", "1/1"], "b": ["0/1", "1/1"]}


def test_the_comparison_times_the_turn_not_its_setup() -> None:
    from makker.eval.solver import STORE_TURN_SECONDS

    slow_setup = _sample("x", {}, store={STORE_TURN_SECONDS: 20.0}, seconds=500.0)
    lines = render_comparison({"with skill": [_log("t", slow_setup)]}).splitlines()
    assert any(line.split()[-1] == "20s" for line in lines if "time" in line)


async def test_assertions_are_judged_by_a_model_with_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import AIMessage

    from makker.agent import builder
    from makker.eval.scorers import assertions_hold

    prompts: list[str] = []

    class Grader:
        def __init__(self, reply: str) -> None:
            self.reply = reply

        async def ainvoke(self, messages: list[Any]) -> AIMessage:
            prompts.append(messages[1].content)
            return AIMessage(content=self.reply)

    state = SimpleNamespace(
        store=Store(),
        input_text="Fit the rates.",
        output=SimpleNamespace(completion="The rate is 1.8."),
        metadata={},
    )
    reply = (
        'Here: {"assertion_results": [{"text": "a", "passed": true, "evidence": "says 1.8"}, '
        '{"text": "b", "passed": false, "evidence": "no plot"}]}'
    )
    monkeypatch.setattr(builder, "chat_model", lambda model: Grader(reply))
    score = await assertions_hold(["Gives a rate", "Plots it", "Names the well"], grader="x:y")(
        state, None
    )
    assert score.value == "I"
    assert score.metadata["passed"] == 1
    assert [r["passed"] for r in score.metadata["assertion_results"]] == [True, False, False]
    assert score.metadata["assertion_results"][2]["evidence"] == "the grader gave no verdict"
    assert "1. Gives a rate" in prompts[0] and "The rate is 1.8." in prompts[0]

    monkeypatch.setattr(builder, "chat_model", lambda model: Grader("no json here"))
    score = await assertions_hold(["Gives a rate"], grader="x:y")(state, None)
    assert score.value == "N"
    assert score.explanation.startswith("the grader failed")


def test_the_runconfig_hashes_the_skills_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent.skills import set_skill_enabled
    from makker.eval.runconfig import build_runconfig
    from makker.paths import set_user_config_path
    from makker.plugins import environments

    plugin = environments.get("jutuldarcy")
    under = tmp_path / "under"
    folder = _skill(under, name="ensembles", files={"eval_queries.json": QUERIES})
    sources = [
        (str(Path(plugin.skill_dirs[0][0]).parent / "x"), "none"),
        (str(under), "Under test"),
    ]
    set_user_config_path(tmp_path / "config.toml")
    try:
        set_skill_enabled("plotting-basics", False)

        def config() -> dict[str, Any]:
            from makker.agent.skills import skill_sources

            return build_runconfig(
                [plugin],
                surface="web",
                skill_sources=[
                    *skill_sources(plugins=plugin.skill_dirs, user_skills=False),
                    *sources,
                ],
                skills_under_test=["ensembles"],
            )

        first = config()
        assert first["skills_under_test"] == ["ensembles"]
        assert first["skills_off"] == ["plotting-basics"]
        assert "plotting-basics" not in first["skills_sha256"]
        # Tests are not the skill: editing them changes no hash, editing a file does.
        (folder / "evals" / "eval_queries.json").write_text("[]", encoding="utf-8")
        assert config()["skills_sha256"] == first["skills_sha256"]
        (folder / "reference.md").write_text("more", encoding="utf-8")
        assert config()["skills_sha256"]["ensembles"] != first["skills_sha256"]["ensembles"]
    finally:
        set_user_config_path(None)


# ---------------------------------------------------------------------------
# The commands.


def _fake_run(monkeypatch: pytest.MonkeyPatch, make_logs: Any) -> list[dict[str, Any]]:
    """Replace Inspect runs with ``make_logs(tasks)``; the calls, with the skills env."""
    from makker.interfaces.cli import eval as eval_cmd

    calls: list[dict[str, Any]] = []

    def run_eval(tasks: Any, **kwargs: Any) -> list[Any]:
        calls.append(
            {
                "tasks": tasks,
                "skills": os.environ.get(SKILLS_ENV),
                "off": os.environ.get(SKILLS_OFF_ENV),
                **kwargs,
            }
        )
        return make_logs(tasks)

    monkeypatch.setattr(eval_cmd, "run_eval", run_eval)
    return calls


def _skills_cli(*argv: str) -> int:
    from makker.interfaces.cli import skills as skills_cmd

    return skills_cmd.run(skills_cmd.build_parser().parse_args(list(argv)))


def test_skills_test_runs_the_queries_then_the_cases_with_and_without(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _skill(
        tmp_path,
        files={
            "eval_queries.json": QUERIES,
            "evals.json": {"evals": [{"id": "fit", "prompt": "Fit.", "assertions": ["Fits"]}]},
        },
    )

    def logs(tasks: list[Any]) -> list[Any]:
        task = tasks[0]
        if task.name.endswith("-triggers"):
            return [
                _log(
                    task.name,
                    _sample(
                        "query-1",
                        {"skill_triggered": _score("C", triggered=True)},
                        metadata={"should_trigger": True},
                    ),
                    _sample(
                        "query-2",
                        {"skill_triggered": _score("C", triggered=False)},
                        metadata={"should_trigger": False},
                    ),
                )
            ]
        return [
            _log(task.name, _sample("fit", {"assertions_hold": _score("C", passed=1, total=1)}))
        ]

    calls = _fake_run(monkeypatch, logs)
    code = _skills_cli("test", str(folder), "--model", "anthropic:claude-test", "--runs", "2")
    out = capsys.readouterr().out

    assert code == 0, out
    assert [c["tasks"][0].name for c in calls] == [
        "fit-rates-triggers",
        "fit-rates-fit",
        "fit-rates-fit",
    ]
    # Not a bundled skill: added for the runs with it, absent from the one without.
    assert [c["skills"] for c in calls] == [str(folder.resolve())] * 2 + [None]
    # Each arm's logs say which arm they are, for `inspect view`.
    assert [c.get("metadata") for c in calls[1:]] == [
        {"skill_arm": "with skill"},
        {"skill_arm": "without"},
    ]
    assert calls[0]["tasks"][0].epochs == 2
    assert "Loads for 1 of 1 queries that should load it" in out
    assert "with skill" in out and "without" in out


def test_skills_test_fails_when_a_query_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _skill(tmp_path, files={"eval_queries.json": QUERIES[:1]})
    _fake_run(
        monkeypatch,
        lambda tasks: [
            _log(
                tasks[0].name,
                _sample(
                    "query-1",
                    {"skill_triggered": _score("I", triggered=False)},
                    metadata={"should_trigger": True},
                ),
            )
        ],
    )
    assert _skills_cli("test", str(folder), "--model", "anthropic:claude-test") == 1
    assert "FAIL" in capsys.readouterr().out


def test_skills_test_turns_a_bundled_skill_off_for_the_run_without(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = _skill(
        tmp_path / "bundled",
        name="ensembles",
        files={
            "evals.json": {
                "evals": [{"id": "e", "prompt": "Run five.", "expected_output": "Five."}]
            }
        },
    )
    monkeypatch.setattr(skill_tests, "bench_tasks", lambda name: [])
    monkeypatch.setattr(
        "makker.interfaces.cli.skills._home_of", lambda folder, ws: (["jutuldarcy"], True)
    )
    calls = _fake_run(monkeypatch, lambda tasks: [_log(tasks[0].name, _sample("e", {}))])
    assert _skills_cli("test", str(folder), "--model", "anthropic:claude-test", "--cases-only") == 0
    assert [(c["skills"], c["off"]) for c in calls] == [(None, None), (None, "ensembles")]


def test_skills_test_fails_when_a_case_cannot_be_graded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _skill(
        tmp_path,
        files={"evals.json": {"evals": [{"id": "fit", "prompt": "Fit.", "assertions": ["Fits"]}]}},
    )
    _fake_run(
        monkeypatch,
        lambda tasks: [_log(tasks[0].name, _sample("fit", {"assertions_hold": _score("N")}))],
    )
    assert _skills_cli("test", str(folder), "--model", "anthropic:claude-test") == 1


def test_skills_test_checks_the_grader_before_anything_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _skill(
        tmp_path,
        files={"evals.json": {"evals": [{"id": "fit", "prompt": "Fit.", "assertions": ["Fits"]}]}},
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("makker.credentials.load_user_credentials", lambda: None)
    calls = _fake_run(monkeypatch, lambda tasks: [])
    code = _skills_cli(
        "test", str(folder), "--model", "openai:gpt-test", "--grader", "anthropic:claude-x"
    )
    assert code == 1
    assert calls == []
    assert "needs ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_skills_test_says_how_to_add_tests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _skills_cli("test", str(_skill(tmp_path))) == 2
    err = capsys.readouterr().err
    assert "fit-rates has no tests to run" in err
    assert "eval_queries.json" in err and "evals.json" in err


def test_skills_test_names_a_skill_it_cannot_find(capsys: pytest.CaptureFixture[str]) -> None:
    assert _skills_cli("test", "no-such-skill") == 1
    assert "no skill named 'no-such-skill'" in capsys.readouterr().err


def test_skills_test_takes_one_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = _skill(tmp_path, files={"eval_queries.json": QUERIES})
    calls = _fake_run(monkeypatch, lambda tasks: [])
    assert _skills_cli("test", str(folder), "--model", "anthropic:a,anthropic:b") == 1
    assert "one model at a time" in capsys.readouterr().err
    assert calls == []


def test_eval_compares_a_run_with_a_skill_and_without(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli import eval as eval_cmd

    calls = _fake_run(monkeypatch, lambda tasks: [_log("canary", _sample("x0", {}))])
    args = eval_cmd.build_parser().parse_args(
        ["canary", "--compare-skill", "ensembles", "--model", "anthropic:claude-test"]
    )
    assert eval_cmd.run(args) == 0
    assert [(c["off"], c["metadata"]) for c in calls] == [
        (None, {"skill_arm": "with skill"}),
        ("ensembles", {"skill_arm": "without"}),
    ]
    assert "read the skill" in capsys.readouterr().out


def test_eval_runs_with_skills_added_and_turned_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli import eval as eval_cmd

    folder = _skill(tmp_path)
    calls = _fake_run(monkeypatch, lambda tasks: [])
    args = eval_cmd.build_parser().parse_args(
        ["canary", "--skill", str(folder), "--without-skill", "pdf", "--model", "anthropic:x"]
    )
    assert eval_cmd.run(args) == 0
    assert [(c["skills"], c["off"], c["metadata"]) for c in calls] == [
        (str(folder.resolve()), "pdf", None)
    ]

    args = eval_cmd.build_parser().parse_args(["canary", "--skill", str(tmp_path)])
    assert eval_cmd.run(args) == 2
    assert "is not a skill folder" in capsys.readouterr().err

    args = eval_cmd.build_parser().parse_args(
        ["canary", "--skill", str(folder), "--compare-skill", str(folder)]
    )
    assert eval_cmd.run(args) == 2
    assert "more than one skill to add is named fit-rates" in capsys.readouterr().err


def test_the_printed_view_command_runs(tmp_path: Path) -> None:
    import subprocess

    from makker.interfaces.cli.eval import view_command

    # As the user pastes it into a shell: a tool install has no `inspect` on its PATH.
    command = view_command(tmp_path / "eval logs") + " --help"
    done = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert "--log-dir" in done.stdout


def test_a_run_s_leftovers_are_collected_before_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import gc

    import inspect_ai

    from makker.interfaces.cli.eval import run_eval

    seen: list[str] = []

    class Client:
        # Closes itself on the running loop when collected, as the OpenAI client does.
        def __del__(self) -> None:
            try:
                asyncio.get_running_loop()
                seen.append("on a loop")
            except RuntimeError:
                seen.append("no loop")

    def one_run(**_: Any) -> list[Any]:
        async def session() -> None:
            client = Client()
            client.me = client  # type: ignore[attr-defined]  # garbage only gc finds

        asyncio.run(session())
        return []

    monkeypatch.setattr(inspect_ai, "eval", one_run)
    gc.disable()
    try:
        run_eval([], models=["mockllm/model"], log_dir=tmp_path)
        assert seen == ["no loop"]
    finally:
        gc.enable()


def test_skills_under_test_are_copied_without_their_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.eval.solver import _copy_skills_under_test

    folder = _skill(tmp_path / "a", files={"eval_queries.json": QUERIES})
    (folder / "data" / "evals").mkdir(parents=True)
    (folder / "data" / "evals" / "kept.txt").write_text("x", encoding="utf-8")
    monkeypatch.setenv(SKILLS_ENV, str(folder))
    assert _copy_skills_under_test(tmp_path / "copies") == ["fit-rates"]
    copy = tmp_path / "copies" / "fit-rates"
    assert (copy / "SKILL.md").is_file() and not (copy / "evals").exists()
    assert (copy / "data" / "evals" / "kept.txt").is_file()

    other = _skill(tmp_path / "b")
    monkeypatch.setenv(SKILLS_ENV, os.pathsep.join([str(folder), str(other)]))
    with pytest.raises(ValueError, match="two skills under test are named fit-rates"):
        _copy_skills_under_test(tmp_path / "again")


def test_a_project_plugins_skill_is_tested_with_that_plugin_by_its_folder(tmp_path: Path) -> None:
    from makker.interfaces.cli.skills import _home_of

    ws = tmp_path / "project"
    plugin = ws / ".makker" / "plugins" / "foo"
    skill = plugin / "skills" / "bar"
    skill.mkdir(parents=True)
    (plugin / "plugin.toml").write_text('name = "foo"\nhints = "x"\n', encoding="utf-8")
    (skill / "SKILL.md").write_text("---\nname: bar\ndescription: B.\n---\nB.\n", encoding="utf-8")
    # The test runs in a scratch folder, where `foo` by its name is nothing.
    assert _home_of(skill.resolve(), ws) == ([str(plugin.resolve())], True)
