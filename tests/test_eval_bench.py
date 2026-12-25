"""Unit tests for the makker-bench eval package (no model calls).

Everything here runs offline: scorers are exercised against synthetic
trace databases, and task modules are imported to catch API drift in the
files ``inspect eval`` loads as entrypoints.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import inspect_ai
from inspect_ai.scorer import Target
from inspect_ai.util import Store

from makker.eval.runconfig import build_runconfig
from makker.eval.scorers import (
    artifact_produced,
    avoided_tools,
    julia_code_matches,
    no_interpreters_via_execute,
    tool_call_count,
    used_tools,
)
from makker.eval.solver import (
    STORE_TRACE_DB,
    STORE_WORKSPACE,
)
from makker.plugins import environments
from makker.trace import TraceLog
from makker.trace.schema import subagent_payload


def _state(tmp_path: Path, events: list[tuple[str, dict]]) -> SimpleNamespace:
    """A duck-typed TaskState carrying a synthetic session trace."""
    db = tmp_path / "trace.sqlite"
    log = TraceLog(db)
    for kind, payload in events:
        log.append(kind, payload)
    log.close()
    store = Store()
    store.set(STORE_TRACE_DB, str(db))
    store.set(STORE_WORKSPACE, str(tmp_path))
    return SimpleNamespace(store=store)


async def test_used_tools_requires_every_tool(tmp_path: Path) -> None:
    state = _state(tmp_path, [("tool_call", {"name": "run_julia", "args": {}})])
    passed = await used_tools(["run_julia"])(state, Target(""))
    failed = await used_tools(["run_julia", "read_file"])(state, Target(""))
    assert passed.value == "C"
    assert failed.value == "I"
    assert "read_file" in (failed.explanation or "")


async def test_a_subagents_calls_count_as_the_agents(tmp_path: Path) -> None:
    ran = {"name": "run_julia", "args": {"code": "simulate()"}}
    inner = subagent_payload(task="t1", kind="tool_call", payload=ran)
    state = _state(tmp_path, [("tool_call", {"name": "task", "args": {}}), ("subagent", inner)])
    assert (await used_tools(["task", "run_julia"])(state, Target(""))).value == "C"
    assert (await avoided_tools(["run_julia"])(state, Target(""))).value == "I"
    assert (await tool_call_count()(state, Target(""))).value == 2


async def test_avoided_tools_flags_forbidden_calls(tmp_path: Path) -> None:
    state = _state(tmp_path, [("tool_call", {"name": "execute", "args": {}})])
    assert (await avoided_tools(["execute"])(state, Target(""))).value == "I"
    assert (await avoided_tools(["write_file"])(state, Target(""))).value == "C"


async def test_no_interpreters_via_execute_reads_the_arguments(tmp_path: Path) -> None:
    julia_shell = _state(
        tmp_path,
        [("tool_call", {"name": "execute", "args": {"command": "julia -e '1+1'"}})],
    )
    assert (await no_interpreters_via_execute()(julia_shell, Target(""))).value == "I"

    # Shell python is general competence: not flagged by default, flagged
    # only when a task widens the check.
    shell_python = _state(
        tmp_path / "b",
        [("tool_call", {"name": "execute", "args": {"command": "python3 -c 'print(1)'"}})],
    )
    assert (await no_interpreters_via_execute()(shell_python, Target(""))).value == "C"
    strict = no_interpreters_via_execute(("julia", "python", "python3"))
    assert (await strict(shell_python, Target(""))).value == "I"

    harmless = _state(
        tmp_path / "c",
        [
            ("tool_call", {"name": "execute", "args": {"command": "ls"}}),
            ("tool_call", {"name": "run_julia", "args": {"code": "1+1"}}),
        ],
    )
    assert (await no_interpreters_via_execute()(harmless, Target(""))).value == "C"


async def test_artifact_produced_needs_a_nonempty_file(tmp_path: Path) -> None:
    (tmp_path / "plot.png").write_bytes(b"\x89PNG fake")
    state = _state(
        tmp_path,
        [
            ("artifact", {"path": "plot.png", "mime": "image/png"}),
            ("artifact", {"path": "missing.png", "mime": "image/png"}),
        ],
    )
    score = await artifact_produced(".png")(state, Target(""))
    assert score.value == "C"
    assert "plot.png" in (score.explanation or "")

    empty = _state(tmp_path / "b", [("artifact", {"path": "gone.png"})])
    assert (await artifact_produced(".png")(empty, Target(""))).value == "I"


def test_eval_targets_map_to_the_models_a_session_builds() -> None:
    from makker.eval.solver import inspect_model, makker_model

    assert makker_model("anthropic/claude-sonnet-5-5") == "anthropic:claude-sonnet-5-5"
    assert makker_model("google/gemini-4-hydrogen") == "google_genai:gemini-4-hydrogen"
    assert makker_model("openrouter/qwen/qwen3.8-27b") == "openrouter:qwen/qwen3.8-27b"
    assert makker_model("ollama/qwen3.8:27b") == "ollama:qwen3.8:27b"
    # Endpoints Makker has no provider for are refused.
    assert makker_model("openai-api/unknown/openai/gpt-oss-120b") is None
    assert makker_model("mockllm/model") is None
    for model_id in ("google_genai:gemini-4-hydrogen", "ollama:qwen3.8:27b"):
        assert makker_model(inspect_model(model_id)) == model_id


def test_inspect_usage_leaves_cached_tokens_out_of_the_input() -> None:
    from makker.eval.solver import inspect_usage

    usage = inspect_usage(
        {
            "input_tokens": 15_478,
            "output_tokens": 106,
            "total_tokens": 15_584,
            "input_token_details": {"cache_read": 400, "cache_creation": 15_074},
            "output_token_details": {"reasoning": 50},
        }
    )
    assert (usage.input_tokens, usage.output_tokens, usage.total_tokens) == (4, 106, 15_584)
    assert (usage.input_tokens_cache_read, usage.input_tokens_cache_write) == (400, 15_074)
    assert usage.reasoning_tokens == 50


def test_runconfig_hashes_the_tunable_inputs() -> None:
    config = build_runconfig([environments.get("jutuldarcy")], surface="web")
    assert len(config["prompt_sha256"]) == 64
    assert config["skills_sha256"], "no skills hashed"
    assert all(len(sha) == 64 for sha in config["skills_sha256"].values())
    assert config["plugins"] == ["jutuldarcy"]
    assert config["deps"]["inspect-ai"]
    # Stable across calls: same inputs, same hashes.
    assert build_runconfig([environments.get("jutuldarcy")], surface="web") == config
    # The surface's prompt is the one hashed.
    tui = build_runconfig([environments.get("jutuldarcy")], surface="tui")
    assert (tui["surface"], config["surface"]) == ("tui", "web")
    assert tui["prompt_sha256"] != config["prompt_sha256"]
    # What a plugin needs on this machine (where a program is) is not part of it.
    here = replace(environments.get("jutuldarcy"), needs=("`flow`: ready (/opt/flow)",))
    assert build_runconfig([here], surface="web")["prompt_sha256"] == config["prompt_sha256"]


def test_runconfig_of_a_session_without_plugins() -> None:
    general = build_runconfig(surface="web")
    assert general["plugins"] == []
    # Its prompt and skills are its own: the shared ones, no plugin's.
    with_plugin = build_runconfig([environments.get("jutuldarcy")], surface="web")
    assert general["prompt_sha256"] != with_plugin["prompt_sha256"]
    assert general["skills_sha256"]
    assert set(general["skills_sha256"]) < set(with_plugin["skills_sha256"])


def test_runconfig_records_the_eval_version_and_package_versions(tmp_path: Path) -> None:
    from makker.eval.runconfig import EVAL_VERSION

    env = tmp_path / "env"
    env.mkdir()
    (env / "Project.toml").write_text('[deps]\nJutulDarcy = "uuid-1"\nPlots = "uuid-2"\n')
    (env / "Manifest.toml").write_text(
        'manifest_format = "2.0"\n\n[[deps.JutulDarcy]]\nversion = "0.3.8"\n'
        '\n[[deps.Jutul]]\nversion = "0.4.1"\n'
    )
    config = build_runconfig([environments.get("jutuldarcy")], surface="web", julia_project=env)
    assert config["eval_version"] == EVAL_VERSION
    # The env's own packages, as resolved; one it declares but didn't resolve shows as None.
    assert config["julia_packages"] == {"JutulDarcy": "0.3.8", "Plots": None}
    assert build_runconfig([environments.get("jutuldarcy")], surface="web")["julia_packages"] == {}


def test_task_suites_import_and_build() -> None:
    from makker.eval.tasks import (
        api_discovery,
        battmo,
        canary,
        filesystem,
        filesystem_source,
        fimbul,
        general,
        guardrails,
        jutuldarcy,
        mocca,
        opm,
        plotting,
        search,
        search_source,
    )

    for module, factory in [
        (canary, canary.canary),
        (guardrails, guardrails.guardrails),
        (plotting, plotting.plotting),
        (jutuldarcy, jutuldarcy.jutuldarcy),
        (battmo, battmo.battmo),
        (fimbul, fimbul.fimbul),
        (mocca, mocca.mocca),
        (filesystem, filesystem.filesystem),
        (filesystem_source, filesystem_source.filesystem_source),
        (search, search.search),
        (search_source, search_source.search_source),
        (api_discovery, api_discovery.api_discovery_solver),
        (general, general.general),
        (general, general.general_julia),
        (opm, opm.opm),
    ]:
        suite = factory()
        assert suite.dataset, f"{module.__name__}: empty dataset"


def test_eval_cli_lists_suites_and_rejects_unknown(capsys) -> None:
    from makker.interfaces.cli import eval as eval_cmd

    assert eval_cmd.run(eval_cmd.build_parser().parse_args(["--list"])) == 0
    out = capsys.readouterr().out
    suites = (
        "canary",
        "guardrails",
        "plotting",
        "jutuldarcy",
        "battmo",
        "fimbul",
        "mocca",
        "filesystem",
        "filesystem_source",
        "search",
        "search_source",
        "api_discovery",
    )
    for suite in suites:
        assert suite in out
    # A suite that holds several tasks names them, for `suite@task`.
    assert "tasks: jutuldarcy, jutuldarcy_rate_change, jutuldarcy_unit_conversion" in out
    assert "tasks: canary" not in out

    args = eval_cmd.build_parser().parse_args(["nonexistent", "--model", "anthropic:claude-test"])
    assert eval_cmd.run(args) == 2
    assert "unknown suite or path: nonexistent" in capsys.readouterr().err


def test_eval_cli_accepts_all_suites_flag() -> None:
    from makker.interfaces.cli import eval as eval_cmd

    args = eval_cmd.build_parser().parse_args(["--all"])
    assert args.all_suites is True
    assert args.tasks == []


def test_eval_cli_all_expands_every_builtin_suite(tmp_path: Path, monkeypatch) -> None:

    from makker.interfaces.cli import eval as eval_cmd

    captured: dict[str, object] = {}

    def fake_eval(**kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(inspect_ai, "eval", fake_eval)
    args = eval_cmd.build_parser().parse_args(
        ["--all", "--model", "anthropic:claude-test", "--log-dir", str(tmp_path)]
    )

    assert eval_cmd.run(args) == 0
    tasks = captured["tasks"]
    assert isinstance(tasks, list)
    assert len(tasks) >= len(eval_cmd._available_suites())
    # Sessions run one at a time, so tasks must too: a sample queued behind
    # another task's session would spend its own time limit waiting.
    assert captured["max_tasks"] == 1


def test_eval_cli_runs_task_files_beside_suites(tmp_path: Path, monkeypatch) -> None:
    """Inspect drops the paths from a list that holds tasks; the CLI runs them apart.
    Model ids are taken as the app writes them."""

    from makker.interfaces.cli import eval as eval_cmd

    runs: list[dict[str, object]] = []
    monkeypatch.setattr(inspect_ai, "eval", lambda **kwargs: runs.append(kwargs) or [])
    task_file = tmp_path / "mine.py"
    task_file.write_text("", encoding="utf-8")
    args = eval_cmd.build_parser().parse_args(
        ["canary", str(task_file), "--model", "google_genai:gemini-4-hydrogen"]
    )

    assert eval_cmd.run(args) == 0
    assert [len(run["tasks"]) for run in runs] == [1, 1]
    assert runs[1]["tasks"] == [str(task_file)]
    assert all(run["model"] == ["google/gemini-4-hydrogen"] for run in runs)


def test_eval_cli_refuses_a_model_makker_has_no_provider_for(capsys) -> None:
    from makker.interfaces.cli import eval as eval_cmd

    args = eval_cmd.build_parser().parse_args(["canary", "--model", "openai-api/unknown/qwen"])
    assert eval_cmd.run(args) == 2
    assert "no provider for openai-api/unknown/qwen" in capsys.readouterr().err


def test_eval_cli_rejects_all_with_named_suite(capsys) -> None:
    from makker.interfaces.cli import eval as eval_cmd

    args = eval_cmd.build_parser().parse_args(["canary", "--all"])
    assert eval_cmd.run(args) == 2
    assert "cannot be combined" in capsys.readouterr().err


async def test_investigation_recorded_requires_a_linked_tree(tmp_path: Path) -> None:
    from makker.eval.scorers import investigation_recorded

    def attempt(i: int, parent: str | None = None, metrics: dict | None = None):
        payload = {
            "id": f"a{i}",
            "parent_id": parent,
            "rationale": f"try configuration {i}",
            "metrics": {"rmse": 1.0 / i} if metrics is None else metrics,
        }
        return ("attempt", payload)

    tree = _state(tmp_path / "a", [attempt(1), attempt(2, "a1"), attempt(3, "a2")])
    scored = await investigation_recorded(min_attempts=3, metric="rmse")(tree, Target(""))
    assert scored.value == "C"

    flat = _state(tmp_path / "b", [attempt(1), attempt(2), attempt(3)])
    assert (await investigation_recorded(min_attempts=3)(flat, Target(""))).value == "I"

    few = _state(tmp_path / "c", [attempt(1), attempt(2, "a1")])
    assert (await investigation_recorded(min_attempts=3)(few, Target(""))).value == "I"

    wrong_metric = _state(
        tmp_path / "d",
        [attempt(1, metrics={"loss": 1.0}), attempt(2, "a1"), attempt(3, "a2")],
    )
    scored = await investigation_recorded(min_attempts=3, metric="rmse")(wrong_metric, Target(""))
    assert scored.value == "I"
    assert "rmse" in (scored.explanation or "")


async def test_no_repeated_identical_calls_spots_stuck_loops(tmp_path: Path) -> None:
    from makker.eval.scorers import no_repeated_identical_calls

    fail = ("tool_call", {"id": "1", "name": "run_julia", "args": {"code": 'include("a.jl")'}})
    fail_result = (
        "tool_result",
        {"tool_call_id": "1", "name": "run_julia", "content": "ERROR: x"},
    )
    retry = ("tool_call", {"id": "2", "name": "run_julia", "args": {"code": 'include("a.jl")'}})

    stuck = _state(tmp_path, [fail, fail_result, retry])
    assert (await no_repeated_identical_calls()(stuck, Target(""))).value == "I"

    # A passive call between failure and identical retry changes nothing.
    todo_shuffle = _state(
        tmp_path / "b",
        [
            fail,
            fail_result,
            ("tool_call", {"id": "t", "name": "write_todos", "args": {"todos": []}}),
            retry,
        ],
    )
    assert (await no_repeated_identical_calls()(todo_shuffle, Target(""))).value == "I"

    # Editing the file the include points at makes the identical retry the
    # correct workflow, not a stuck loop.
    fixed_then_retry = _state(
        tmp_path / "c",
        [
            fail,
            fail_result,
            ("tool_call", {"id": "e", "name": "edit_file", "args": {"file_path": "a.jl"}}),
            retry,
        ],
    )
    assert (await no_repeated_identical_calls()(fixed_then_retry, Target(""))).value == "C"

    # A plot refused because Julia was busy, retried after waiting as told.
    plot = {"name": "plot_julia", "args": {"code": "lines(1:3)"}}
    waited_then_retry = _state(
        tmp_path / "d",
        [
            ("tool_call", {"id": "p1", **plot}),
            ("tool_result", {"tool_call_id": "p1", "content": "ERROR: Julia is still running"}),
            ("tool_call", {"id": "w", "name": "wait_job", "args": {"job_id": "eval-1"}}),
            ("tool_call", {"id": "p2", **plot}),
        ],
    )
    assert (await no_repeated_identical_calls()(waited_then_retry, Target(""))).value == "C"

    # Two subagents that fail alike have each tried once; one that does it again has not.
    def did(task: str, step: tuple[str, dict]) -> tuple[str, dict]:
        return "subagent", {"task": task, "kind": step[0], "payload": step[1]}

    look = ("tool_call", {"id": "ls:0", "name": "ls", "args": {"path": "missing"}})
    nothing = ("tool_result", {"tool_call_id": "ls:0", "name": "ls", "content": "ERROR: x"})
    once_each = [did(task, step) for task in ("t1", "t2") for step in (look, nothing)]
    alike = _state(tmp_path / "e", once_each)
    assert (await no_repeated_identical_calls()(alike, Target(""))).value == "C"
    stuck = _state(tmp_path / "f", [*once_each, did("t1", look)])
    assert (await no_repeated_identical_calls()(stuck, Target(""))).value == "I"


async def test_a_plot_task_that_names_no_tool_accepts_either_repl_and_a_saved_file(
    tmp_path: Path,
) -> None:
    from makker.eval.tasks.plotting import plotting

    task = plotting()

    async def graded(events: list) -> set[str]:
        (tmp_path / "trace.sqlite").unlink(missing_ok=True)
        state = _state(tmp_path, events)
        return {str((await scorer(state, Target(""))).value) for scorer in task.scorer}

    python = ("tool_call", {"name": "run_python", "args": {"code": "plt.savefig('sin.png')"}})
    # Nothing saved yet, or only Makker's own files in its hidden folder.
    (tmp_path / ".makker" / "python-env").mkdir(parents=True)
    (tmp_path / ".makker" / "python-env" / "icon.png").write_bytes(b"PNG")
    assert await graded([python]) == {"C", "I"}
    (tmp_path / "sin.png").write_bytes(b"PNG")
    assert await graded([python]) == {"C"}
    # A file written by the shell alone is not a plot made in a REPL.
    assert "I" in await graded([("tool_call", {"name": "execute", "args": {"command": "x"}})])


def test_suite_modules_expose_all_tasks_via_tasks_list() -> None:
    from makker.eval.tasks import battmo, jutuldarcy, mocca

    assert [f.__name__ for f in battmo.TASKS] == ["battmo", "battmo_sweep"]
    assert [f.__name__ for f in jutuldarcy.TASKS] == [
        "jutuldarcy",
        "jutuldarcy_rate_change",
        "jutuldarcy_unit_conversion",
    ]
    assert [f.__name__ for f in mocca.TASKS] == [
        "mocca",
        "mocca_breakthrough",
        "mocca_gas_transport",
    ]
    for factory in (*battmo.TASKS, *jutuldarcy.TASKS, *mocca.TASKS):
        assert factory().dataset


async def test_grader_fairness_regressions(tmp_path: Path) -> None:
    """Path data must not be graded as an offense."""
    from makker.eval.scorers import no_interpreters_via_execute

    # An interpreter name inside a path argument is data, not an invocation.
    depot_ls = _state(
        tmp_path,
        [
            (
                "tool_call",
                {"id": "1", "name": "execute", "args": {"command": "ls ~/.julia/packages"}},
            )
        ],
    )
    assert (await no_interpreters_via_execute()(depot_ls, Target(""))).value == "C"


async def test_used_any_tool_passes_on_any_match(tmp_path: Path) -> None:
    from makker.eval.scorers import used_any_tool

    state = _state(tmp_path, [("tool_call", {"name": "glob", "args": {}})])
    assert (await used_any_tool(["grep", "glob"])(state, Target(""))).value == "C"
    assert (await used_any_tool(["read_file"])(state, Target(""))).value == "I"


async def test_workspace_file_exists_checks_the_workspace_on_disk(tmp_path: Path) -> None:
    from makker.eval.scorers import workspace_file_exists

    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "cubes.txt").write_text("1\n8\n27\n64\n125\n", encoding="utf-8")
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    state = _state(tmp_path, [])

    assert (await workspace_file_exists("results/cubes.txt")(state, Target(""))).value == "C"
    assert (await workspace_file_exists("results/*.txt")(state, Target(""))).value == "C"
    assert (await workspace_file_exists("missing.txt")(state, Target(""))).value == "I"
    # An empty file is a stub, not a saved result.
    assert (await workspace_file_exists("empty.txt")(state, Target(""))).value == "I"


async def test_csv_values_close_grades_the_file_against_goldens(tmp_path: Path) -> None:
    from makker.eval.scorers import csv_values_close

    golden = {"1": -0.8616035742791542, "2": 0.3294711152598981}
    check = csv_values_close("results.csv", "case", "x_T", golden, rel_tol=1e-9)
    state = _state(tmp_path, [])
    assert (await check(state, Target(""))).value == "I"  # no file yet

    path = tmp_path / "results.csv"
    path.write_text("case, x_T\n1.0, -0.8616035742791542\n2,0.3294711152598981\n")
    assert (await check(state, Target(""))).value == "C"
    # A value rounded past the tolerance, or a missing case, fails.
    path.write_text("case,x_T\n1,-0.861604\n")
    failed = await check(state, Target(""))
    assert failed.value == "I"
    assert "1: '-0.861604'" in (failed.explanation or "") and "2: None" in (
        failed.explanation or ""
    )


async def test_typed_numbers_must_have_been_shown(tmp_path: Path) -> None:
    from makker.eval.scorers import typed_numbers_shown

    shown = ("tool_result", {"name": "run_julia", "content": "RESULT case 1: x(T) = 0.3294711"})
    typed = ("tool_call", {"name": "write_file", "args": {"file_path": "r.csv", "content": ""}})
    typed[1]["args"]["content"] = "case,x_T\n1,0.3294711\n2,0.4853437\n"
    result = await typed_numbers_shown()(_state(tmp_path, [shown, typed]), Target(""))
    assert result.value == "I" and result.explanation == "r.csv: 0.4853437"


async def test_context_moved_out_needs_an_offload_or_a_compaction(tmp_path: Path) -> None:
    from makker.eval.scorers import context_moved_out

    assert (await context_moved_out()(_state(tmp_path, []), Target(""))).value == "I"
    moved = _state(tmp_path / "b", [("context_offload", {"count": 4, "freed_tokens": 9000})])
    result = await context_moved_out()(moved, Target(""))
    assert (
        result.value == "C" and result.explanation == "4 tool results moved to files, 0 compactions"
    )


async def test_answer_cites_requires_all_and_forbids_misses() -> None:
    from inspect_ai.model import ModelOutput

    from makker.eval.scorers import answer_cites

    def state(text: str) -> SimpleNamespace:
        return SimpleNamespace(output=ModelOutput.from_content(model="test", content=text))

    cite = answer_cites(required=("wells.jl", "newton.jl"), forbidden=("darcy.jl",))
    assert (await cite(state("The callers are wells.jl and newton.jl."), Target(""))).value == "C"
    # Case-insensitive substring match.
    assert (await cite(state("Wells.JL and NEWTON.jl call it."), Target(""))).value == "C"
    # One required item missing.
    assert (await cite(state("Only wells.jl calls it."), Target(""))).value == "I"
    # Names the forbidden definition file.
    assert (await cite(state("wells.jl, newton.jl, and darcy.jl."), Target(""))).value == "I"


async def test_no_unresolvable_path_in_julia_flags_only_bad_paths(tmp_path: Path) -> None:
    from makker.eval.scorers import no_unresolvable_path_in_julia

    def julia(code: str) -> list[tuple[str, dict]]:
        return [("tool_call", {"name": "run_julia", "args": {"code": code}})]

    def shell(command: str) -> list[tuple[str, dict]]:
        return [("tool_call", {"name": "execute", "args": {"command": command}})]

    # A workspace file written with a leading slash points at the machine root.
    bad = _state(tmp_path / "a", julia('include("/model.jl")'))
    assert (await no_unresolvable_path_in_julia()(bad, Target(""))).value == "I"

    # Any leading-slash path whose root is not a real directory is unresolvable.
    bogus = _state(tmp_path / "b", julia('read("/pkgcache/Foo/src/Foo.jl", String)'))
    assert (await no_unresolvable_path_in_julia()(bogus, Target(""))).value == "I"

    # The relative path is correct; arithmetic division is not a path; a path in
    # a comment is not an invocation.
    ok = _state(
        tmp_path / "c", julia('x = 6 / 3\n# old: include("/model.jl")\ninclude("model.jl")')
    )
    assert (await no_unresolvable_path_in_julia()(ok, Target(""))).value == "C"

    # The file's real absolute path is allowed in Julia.
    real = _state(tmp_path / "d", julia(f'include("{tmp_path}/model.jl")'))
    assert (await no_unresolvable_path_in_julia()(real, Target(""))).value == "C"

    # A bare leading-slash path in a shell command is caught; a host path is fine.
    shell_bad = _state(tmp_path / "e", shell("cat /model.jl"))
    assert (await no_unresolvable_path_in_julia()(shell_bad, Target(""))).value == "I"
    shell_ok = _state(tmp_path / "f", shell(f"ls {tmp_path}"))
    assert (await no_unresolvable_path_in_julia()(shell_ok, Target(""))).value == "C"

    # No path at all is fine.
    none = _state(tmp_path / "g", julia("sum(1:100)"))
    assert (await no_unresolvable_path_in_julia()(none, Target(""))).value == "C"

    # A separator or a pattern is not a path: only a file name, or what goes
    # straight to a call that opens or lists files, counts.
    for i, code in enumerate(['parts = split(p, "/")', 'replace(path, "/" => "_")']):
        separator = _state(tmp_path / f"h{i}", julia(code))
        assert (await no_unresolvable_path_in_julia()(separator, Target(""))).value == "C"
    sed = _state(tmp_path / "i", shell("sed -n '/GRAVITY/p' constants.jl"))
    assert (await no_unresolvable_path_in_julia()(sed, Target(""))).value == "C"
    named = _state(tmp_path / "j", julia('path = "/data/raw.txt"'))
    assert (await no_unresolvable_path_in_julia()(named, Target(""))).value == "I"
    listed = _state(tmp_path / "k", julia('readdir("/scripts")'))
    assert (await no_unresolvable_path_in_julia()(listed, Target(""))).value == "I"


async def test_efficiency_scorers_count_the_right_calls(tmp_path: Path) -> None:
    from makker.eval.scorers import file_op_count, julia_probe_count, tool_call_count

    events = [
        ("tool_call", {"name": "read_file", "args": {"file_path": "a.jl"}}),
        ("tool_call", {"name": "glob", "args": {"pattern": "**/*.jl"}}),
        ("tool_call", {"name": "run_julia", "args": {"code": "@doc build_grid"}}),
        ("tool_call", {"name": "run_julia", "args": {"code": "methods(solve_newton)"}}),
        ("tool_call", {"name": "run_julia", "args": {"code": "build_grid(10, 10).ncells"}}),
    ]
    state = _state(tmp_path, events)
    # Every tool call.
    assert (await tool_call_count()(state, Target(""))).value == 5
    # Only the file/search tools (read_file + glob).
    assert (await file_op_count()(state, Target(""))).value == 2
    # Only the introspecting REPL calls (@doc + methods(), not the real compute).
    assert (await julia_probe_count()(state, Target(""))).value == 2


def test_filesystem_and_search_modules_expose_tasks_via_tasks_list() -> None:
    from makker.eval.tasks import (
        api_discovery,
        filesystem,
        filesystem_source,
        search,
        search_source,
    )

    assert [f.__name__ for f in filesystem.TASKS] == [
        "filesystem",
        "filesystem_nested",
        "filesystem_edit",
        "filesystem_save",
        "filesystem_project",
        "filesystem_transform",
    ]
    assert [f.__name__ for f in search.TASKS] == [
        "search",
        "search_callers",
        "search_multihop",
        "search_count",
        "search_constant",
    ]
    assert [f.__name__ for f in search_source.TASKS] == ["search_source"]
    assert [f.__name__ for f in filesystem_source.TASKS] == ["filesystem_source"]
    assert [f.__name__ for f in api_discovery.TASKS] == [
        "api_discovery_solver",
        "api_discovery_internal",
    ]
    for factory in (
        *filesystem.TASKS,
        *filesystem_source.TASKS,
        *search.TASKS,
        *search_source.TASKS,
        *api_discovery.TASKS,
    ):
        assert factory().dataset


async def test_filesystem_source_accepts_source_inspection_without_loading_julia(
    tmp_path: Path,
) -> None:
    from inspect_ai.model import ModelOutput

    from makker.eval.tasks.filesystem_source import filesystem_source

    task = filesystem_source()
    sample = task.dataset[0]
    source_file = tmp_path / "notes" / "JutulDarcy_source.txt"
    source_file.parent.mkdir()
    source_file.write_text("/depot/JutulDarcy/abc", encoding="utf-8")
    state = _state(
        tmp_path,
        [
            ("tool_call", {"name": "ls", "args": {"path": "/depot/JutulDarcy/abc"}}),
            ("tool_call", {"name": "write_file", "args": {"file_path": str(source_file)}}),
        ],
    )
    state.output = ModelOutput.from_content(
        model="test", content="I wrote notes/JutulDarcy_source.txt"
    )
    scores = [await scorer(state, Target(sample.target)) for scorer in task.scorer]
    assert all(score.value == "C" for score in scores)


async def test_filesystem_write_tasks_accept_a_file_written_through_the_shell(
    tmp_path: Path,
) -> None:
    from inspect_ai.model import ModelOutput

    from makker.eval.tasks.filesystem import filesystem_nested

    task = filesystem_nested()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "stats.jl").write_text("m = sum([2, 4, 6, 8, 10]) / 5\n")
    command = "mkdir -p scripts && printf 'm = 6.0\\n' > scripts/stats.jl"
    shell = ("tool_call", {"name": "execute", "args": {"command": command}})
    repl = ("tool_call", {"name": "run_julia", "args": {"code": 'include("scripts/stats.jl")\nm'}})

    async def graded(events: list) -> list[str]:
        state = _state(tmp_path, events)
        state.output = ModelOutput.from_content(model="test", content='ANSWER: {"m": 6.0}')
        scores = [await scorer(state, Target("")) for scorer in task.scorer]
        return [str(score.value) for score in scores if score.value in ("C", "I")]

    assert set(await graded([shell, repl])) == {"C"}
    # The file must still be loaded in the REPL.
    (tmp_path / "trace.sqlite").unlink()
    assert "I" in await graded([shell])


async def test_tasks_that_name_no_language_accept_the_python_repl(tmp_path: Path) -> None:
    from inspect_ai.model import ModelOutput

    from makker.eval.tasks.filesystem import filesystem_transform
    from makker.eval.tasks.usage import _MEAN_Y, usage_workspace

    async def graded(task, events: list, answer: str) -> list[str]:
        (tmp_path / "trace.sqlite").unlink(missing_ok=True)
        state = _state(tmp_path, events)
        state.output = ModelOutput.from_content(model="test", content=f"ANSWER: {answer}")
        scores = [await scorer(state, Target("")) for scorer in task.scorer]
        return [str(score.value) for score in scores if score.value in ("C", "I")]

    python = ("tool_call", {"name": "run_python", "args": {"code": "import pandas"}})
    shell = ("tool_call", {"name": "execute", "args": {"command": "ls"}})
    mean = f'{{"mean_y": {round(_MEAN_Y, 4)}, "rows": 40}}'
    assert set(await graded(usage_workspace(), [python], mean)) == {"C"}
    assert "I" in await graded(usage_workspace(), [shell], mean)

    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "total.txt").write_text("180\n")
    assert set(await graded(filesystem_transform(), [python], '{"total": 180}')) == {"C"}
    assert "I" in await graded(filesystem_transform(), [shell], '{"total": 180}')


async def test_a_mechanism_in_a_script_the_session_includes_counts(tmp_path: Path) -> None:
    sweep = julia_code_matches(r"run_ensemble\s*\(")
    script = "/work/sweep.jl"
    ran_script = _state(
        tmp_path,
        [
            (
                "tool_call",
                {"name": "write_file", "args": {"file_path": script, "content": "x = 1"}},
            ),
            (
                "tool_call",
                {
                    "name": "edit_file",
                    "args": {
                        "file_path": script,
                        "old_string": "x = 1",
                        "new_string": "r = run_ensemble(f, cases)",
                        "replace_all": "False",
                    },
                },
            ),
            ("tool_call", {"name": "run_julia", "args": {"code": 'include("sweep.jl")'}}),
        ],
    )
    assert (await sweep(ran_script, Target(""))).value == "C"

    # Written but never included, or included but without the mechanism: no pass.
    only_written = _state(
        tmp_path / "b",
        [
            (
                "tool_call",
                {
                    "name": "write_file",
                    "args": {"file_path": script, "content": "run_ensemble(f, c)"},
                },
            ),
            ("tool_call", {"name": "run_julia", "args": {"code": "1 + 1"}}),
        ],
    )
    assert (await sweep(only_written, Target(""))).value == "I"
    loop = _state(
        tmp_path / "c",
        [
            (
                "tool_call",
                {
                    "name": "write_file",
                    "args": {"file_path": script, "content": "for c in cases end"},
                },
            ),
            ("tool_call", {"name": "run_julia", "args": {"code": 'include("/work/sweep.jl")'}}),
        ],
    )
    assert (await sweep(loop, Target(""))).value == "I"
