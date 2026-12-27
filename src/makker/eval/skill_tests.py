"""A skill's own tests (its ``evals/`` folder), and eval runs with a skill and without.

The test files follow the Agent Skills convention (agentskills.io: "Evaluating
skill output quality" and "Optimizing skill descriptions"), so tests written for
another agent run here, and the other way round:

- ``evals/eval_queries.json``: ``[{"query": ..., "should_trigger": true}, ...]``,
  whether the agent loads the skill (reads its ``SKILL.md``) for a prompt. Each
  query runs a few times. It passes when the skill loads in more than half of the
  runs, or, for a query that should not load it, in fewer than half.
- ``evals/evals.json``: ``{"skill_name": ..., "evals": [{"id", "prompt",
  "expected_output", "files", "assertions"}]}``, tasks run with the skill and
  without it. A model judges each assertion (``expected_output`` stands in for a
  case with none), and ``files`` (paths in the skill folder) are put in the
  workspace.

A case may also carry a ``makker`` object, which other agents ignore:
``plugins``, ``needs_env``, ``needs_display``, ``time_limit``, ``answer`` and
``expect`` (values read from the final ``ANSWER:`` line and checked within a
tolerance: ``{"rate": [1.8, 0.1]}``), and ``checks`` (bench scorers by name:
``{"used_tools": ["run_julia"]}``).
"""

from __future__ import annotations

import json
import os
import re
import statistics
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

QUERIES_FILE = "evals/eval_queries.json"
CASES_FILE = "evals/evals.json"
_FILES_DIR = ("evals", "files")

# The bench scorers a case can name in ``makker.checks``.
CHECKS = (
    "used_tools",
    "avoided_tools",
    "used_any_tool",
    "no_interpreters_via_execute",
    "artifact_produced",
    "workspace_file_exists",
    "tool_call_matches",
    "julia_code_matches",
    "typed_numbers_shown",
    "answer_cites",
    "csv_values_close",
    "no_repeated_identical_calls",
)


class SkillTestError(ValueError):
    """A skill's tests that cannot be read."""


@dataclass(frozen=True)
class TriggerQuery:
    query: str
    should_trigger: bool


@dataclass(frozen=True)
class Case:
    id: str
    prompt: str
    expected_output: str = ""
    files: tuple[Path, ...] = ()
    assertions: tuple[str, ...] = ()
    makker: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SkillTests:
    name: str
    folder: Path
    queries: tuple[TriggerQuery, ...] = ()
    cases: tuple[Case, ...] = ()


def load_skill_tests(folder: Path) -> SkillTests:
    """The tests in skill ``folder``'s ``evals/``; none when it has no such files."""
    from makker.agent.skills import read_skill

    skill = read_skill(folder / "SKILL.md")
    if skill.error is not None:
        raise SkillTestError(f"{folder}: {skill.error}")
    return SkillTests(skill.name, folder, _queries(folder), _cases(folder, skill.name))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SkillTestError(f"{path}: {exc}") from None


def _queries(folder: Path) -> tuple[TriggerQuery, ...]:
    data = _read_json(folder / QUERIES_FILE)
    if data is None:
        return ()
    if not isinstance(data, list):
        raise SkillTestError(f'{QUERIES_FILE}: should be a list of {{"query", "should_trigger"}}')
    queries = []
    for i, item in enumerate(data, 1):
        query = item.get("query") if isinstance(item, dict) else None
        should = item.get("should_trigger") if isinstance(item, dict) else None
        if not isinstance(query, str) or not query.strip() or not isinstance(should, bool):
            raise SkillTestError(
                f'{QUERIES_FILE}: entry {i} needs a "query" and a true or false "should_trigger"'
            )
        queries.append(TriggerQuery(query.strip(), should))
    return tuple(queries)


def _cases(folder: Path, name: str) -> tuple[Case, ...]:
    data = _read_json(folder / CASES_FILE)
    if data is None:
        return ()
    if not isinstance(data, dict) or not isinstance(data.get("evals"), list):
        raise SkillTestError(f'{CASES_FILE}: should hold {{"skill_name", "evals": [...]}}')
    if data.get("skill_name") not in (None, name):
        raise SkillTestError(f"{CASES_FILE} is for {data['skill_name']!r}, not {name!r}")
    cases: list[Case] = []
    for i, item in enumerate(data["evals"], 1):
        where = f"{CASES_FILE}: case {i}"
        prompt = item.get("prompt") if isinstance(item, dict) else None
        if not isinstance(prompt, str) or not prompt.strip():
            raise SkillTestError(f'{where} needs a "prompt"')
        # "expectations" is the older name.
        assertions = item.get("assertions", item.get("expectations")) or []
        if not isinstance(assertions, list) or not all(isinstance(a, str) for a in assertions):
            raise SkillTestError(f'{where}: "assertions" should be a list of statements')
        files = item.get("files") or []
        if not isinstance(files, list):
            raise SkillTestError(f'{where}: "files" should be a list of paths')
        makker = item.get("makker") or {}
        if not isinstance(makker, dict):
            raise SkillTestError(f'{where}: "makker" should be an object')
        _check_makker(makker, where)
        case_id = _case_id(item, i)
        taken = {case.id for case in cases}
        unique = case_id
        for n in range(2, len(taken) + 2):
            if unique not in taken:
                break
            unique = f"{case_id}-{n}"
        cases.append(
            Case(
                id=unique,
                prompt=prompt.strip(),
                expected_output=str(item.get("expected_output") or "").strip(),
                files=tuple(_case_file(folder, f, where) for f in files),
                assertions=tuple(a.strip() for a in assertions if a.strip()),
                makker=makker,
            )
        )
    return tuple(cases)


def _case_id(item: Mapping[str, Any], position: int) -> str:
    """A case's name: its ``eval_name`` or ``name``, else its ``id``, else its place."""
    for key in ("eval_name", "name", "id"):
        words = str(item.get(key) or "").lower().split()[:8]
        slug = re.sub(r"[^a-z0-9]+", "-", " ".join(words)).strip("-")[:48].strip("-")
        if slug:
            return slug
    return f"{position:03d}"


def _case_file(folder: Path, rel: Any, where: str) -> Path:
    path = (folder / str(rel)).resolve()
    if not path.is_relative_to(folder.resolve()) or not path.is_file():
        raise SkillTestError(f"{where}: no file {rel} in the skill folder")
    return path


def _check_makker(makker: Mapping[str, Any], where: str) -> None:
    """Refuse a ``makker`` object that would fail only once its runs start."""

    def number(value: Any) -> bool:
        return isinstance(value, int | float) and not isinstance(value, bool)

    expect = makker.get("expect") or {}
    answer = makker.get("answer") or {}
    checks = makker.get("checks") or []
    if not isinstance(expect, dict) or not all(
        isinstance(v, list) and len(v) == 2 and all(map(number, v)) for v in expect.values()
    ):
        raise SkillTestError(f'{where}: "expect" should map names to [value, tolerance]')
    if not isinstance(answer, dict) or not all(isinstance(v, str) for v in answer.values()):
        raise SkillTestError(f'{where}: "answer" should map names to what each value is')
    plugins = makker.get("plugins", [])
    if not isinstance(plugins, list) or not all(isinstance(p, str) for p in plugins):
        raise SkillTestError(f'{where}: "plugins" should be a list of plugin names')
    limit = makker.get("time_limit")
    if limit is not None and not (number(limit) and limit > 0):
        raise SkillTestError(f'{where}: "time_limit" should be a number of seconds')
    if not isinstance(checks, list):
        raise SkillTestError(f'{where}: "checks" should be a list')
    for check in checks:
        name = check if isinstance(check, str) else None
        if isinstance(check, dict) and len(check) == 1:
            name = next(iter(check))
        if name not in CHECKS:
            raise SkillTestError(
                f"{where}: {check!r} is not a check; use one of {', '.join(CHECKS)}"
            )
        try:
            _check(check)
        except (TypeError, ValueError) as exc:
            raise SkillTestError(f"{where}: {check!r}: {exc}") from None


def _workspace_name(folder: Path, path: Path) -> str:
    """Where a case's file goes in the workspace: its path under ``evals/files``,
    else its name."""
    files = folder.resolve().joinpath(*_FILES_DIR)
    return path.relative_to(files).as_posix() if path.is_relative_to(files) else path.name


def _check(check: Any) -> Any:
    from makker.eval import scorers

    if isinstance(check, str):
        return getattr(scorers, check)()
    [(name, arg)] = check.items()
    factory = getattr(scorers, name)
    if isinstance(arg, dict):
        return factory(**arg)
    return factory() if arg is None else factory(arg)


# ---------------------------------------------------------------------------
# Tasks.

# Limits per run. Inspect's token limit counts tokens read from the prompt cache,
# which a long session reads many times over, so the time limit is the real guard.
_TRIGGER_TIME = 300
_TRIGGER_TOKENS = 2_000_000
_CASE_TIME = 1800
_CASE_TOKENS = 20_000_000


def trigger_task(tests: SkillTests, *, plugins: Sequence[str], runs: int) -> Any:
    """One sample per trigger query, each run ``runs`` times in a folder that
    lists ``plugins``."""
    from inspect_ai import Epochs, Task
    from inspect_ai.dataset import Sample

    from makker.eval.scorers import skill_triggered
    from makker.eval.solver import makker_solver

    samples = [
        Sample(
            id=f"query-{i}",
            input=query.query,
            metadata={
                "plugins": list(plugins),
                "should_trigger": query.should_trigger,
                "trigger": {"skill": tests.name},
            },
        )
        for i, query in enumerate(tests.queries, 1)
    ]
    return Task(
        name=f"{tests.name}-triggers",
        dataset=samples,
        solver=makker_solver(plugins),
        scorer=skill_triggered(tests.name),
        epochs=Epochs(runs),
        time_limit=_TRIGGER_TIME,
        token_limit=_TRIGGER_TOKENS,
    )


def case_tasks(
    tests: SkillTests, *, plugins: Sequence[str], grader: str | None = None
) -> list[Any]:
    """One task per case, in a folder that lists ``plugins`` unless the case
    names its own: each may name its own checks."""
    return [_case_task(tests, case, plugins, grader) for case in tests.cases]


def _case_task(tests: SkillTests, case: Case, plugins: Sequence[str], grader: str | None) -> Any:
    from inspect_ai import Task
    from inspect_ai.dataset import Sample

    from makker.eval.scorers import (
        assertions_hold,
        julia_probe_count,
        numeric_close,
        skill_read,
        tool_call_count,
    )
    from makker.eval.solver import makker_solver

    makker = case.makker
    expect = makker.get("expect") or {}
    answer = {**{key: key for key in expect}, **(makker.get("answer") or {})}
    files = {_workspace_name(tests.folder, path): str(path) for path in case.files}
    prompt = case.prompt + (f"\n\nInput files: {', '.join(files)}" if files else "")
    if "plugins" in makker:
        plugins = makker["plugins"]
    elif makker.get("simulator"):  # as tests written before plugins name it
        plugins = [str(makker["simulator"])]
    metadata: dict[str, Any] = {
        "plugins": list(plugins),
        "needs_env": bool(makker.get("needs_env")),
        "needs_display": bool(makker.get("needs_display")),
        "fixture_files": files,
    }
    if answer:
        metadata["answer"] = answer
    graded = case.assertions or (
        (f"The result matches this description: {case.expected_output}",)
        if case.expected_output
        else ()
    )
    checks: list[Any] = [assertions_hold(list(graded), grader=grader)] if graded else []
    checks += [numeric_close(float(v), float(tol), key=key) for key, (v, tol) in expect.items()]
    checks += [_check(check) for check in makker.get("checks") or []]
    return Task(
        name=f"{tests.name}-{case.id}",
        dataset=[Sample(id=case.id, input=prompt, metadata=metadata)],
        solver=makker_solver(plugins),
        scorer=[*checks, skill_read(tests.name), tool_call_count(), julia_probe_count()],
        time_limit=int(makker.get("time_limit") or _CASE_TIME),
        token_limit=_CASE_TOKENS,
    )


def bench_tasks(skill: str) -> list[Any]:
    """The bench samples that name ``skill`` in their ``skills`` metadata, by suite."""
    import importlib
    import pkgutil

    from inspect_ai import task_with
    from inspect_ai.dataset import MemoryDataset

    from makker.eval import tasks as suites

    found = []
    for info in pkgutil.iter_modules(suites.__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{suites.__name__}.{info.name}")
        for factory in getattr(module, "TASKS", None) or [getattr(module, info.name)]:
            task = factory()
            samples = [s for s in task.dataset if skill in (s.metadata or {}).get("skills", ())]
            if samples:
                found.append(task_with(task, dataset=MemoryDataset(samples)))
    return found


# ---------------------------------------------------------------------------
# Arms: one run with a skill, one without.


@dataclass(frozen=True)
class Arm:
    """The skills one run changes: folders added under test, names turned off."""

    label: str
    skills: tuple[str, ...] = ()
    skills_off: tuple[str, ...] = ()


@contextmanager
def arm_environment(arm: Arm) -> Iterator[None]:
    """Run what is inside with ``arm``'s skills, as the solver reads them."""
    from makker.eval.solver import SKILLS_ENV, SKILLS_OFF_ENV

    values = {SKILLS_ENV: os.pathsep.join(arm.skills), SKILLS_OFF_ENV: ",".join(arm.skills_off)}
    saved = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            _set_env(key, value)
        yield
    finally:
        for key, value in saved.items():
            _set_env(key, value)


def _set_env(key: str, value: str | None) -> None:
    if value:
        os.environ[key] = value
    else:
        os.environ.pop(key, None)


def bundled_skill_names() -> set[str]:
    """The names of the skills that come with Makker and the plugins it ships."""
    from makker.agent.skills import scan_skills
    from makker.paths import SHARED_SKILLS_DIR
    from makker.plugins import finding
    from makker.plugins import folder as plugin_folder

    shipped = finding.available().values()
    folders = [
        SHARED_SKILLS_DIR,
        *(
            path
            for item in shipped
            if item.origin == plugin_folder.ORIGIN_BUNDLED
            for path in item.skill_dirs
        ),
    ]
    return {skill.name for skill in scan_skills((str(folder), "") for folder in folders)}


def skill_arms(skill: str, base: Arm | None = None) -> tuple[Arm, Arm]:
    """A run with ``skill`` and one without it, on top of ``base``.

    ``skill`` is a skill folder, tested against the run without it (against the
    bundled skill of the same name, if there is one), or the name of a skill the
    run has anyway, tested against the run with it turned off.
    """
    from makker.agent.skills import read_skill

    base = base or Arm("")
    folder = Path(skill).expanduser()
    if (folder / "SKILL.md").is_file():
        name = read_skill(folder / "SKILL.md").name
        replaces = name in bundled_skill_names()
        return (
            Arm(
                "under test" if replaces else "with skill",
                (*base.skills, str(folder)),
                base.skills_off,
            ),
            Arm("built-in" if replaces else "without", base.skills, base.skills_off),
        )
    return (
        Arm("with skill", base.skills, base.skills_off),
        Arm("without", base.skills, (*base.skills_off, skill)),
    )


# ---------------------------------------------------------------------------
# Results.


@dataclass(frozen=True)
class _Run:
    passed: bool | None  # None: nothing graded it, or it failed to run
    error: bool
    tool_calls: int
    probes: int | None
    tokens: int
    seconds: float | None
    read: bool | None
    assertions: tuple[int, int] | None


def _runs(logs: Sequence[Any], skill: str | None) -> dict[str, list[_Run]]:
    """Every run in ``logs``, by sample (``task/sample`` when a task has several),
    and by model when the logs hold more than one."""
    from makker.eval.report import _classify
    from makker.eval.solver import STORE_SKILLS_USED, STORE_TURN_SECONDS

    models = {log.eval.model for log in logs}
    runs: dict[str, list[_Run]] = {}
    for log in logs:
        task = log.eval.task.split("/")[-1]
        samples = log.samples or []
        several = len({str(s.id) for s in samples}) > 1
        model = f"{log.eval.model.split('/')[-1]} " if len(models) > 1 else ""
        for s in samples:
            scores = s.scores or {}
            verdict, _, _ = _classify(s, {k: str(v.value) for k, v in scores.items()})
            graded = scores.get("assertions_hold")
            meta = (graded.metadata or {}) if graded is not None else {}
            used = (s.store or {}).get(STORE_SKILLS_USED)
            calls = scores.get("tool_call_count")
            probes = scores.get("julia_probe_count")
            run = _Run(
                passed=None if verdict == "infra" else verdict == "pass",
                error=s.error is not None,
                tool_calls=int(calls.value)
                if calls is not None
                else sum(len(getattr(m, "tool_calls", None) or []) for m in s.messages or []),
                probes=int(probes.value) if probes is not None else None,
                tokens=sum(u.total_tokens or 0 for u in (s.model_usage or {}).values()),
                seconds=(s.store or {}).get(STORE_TURN_SECONDS, getattr(s, "total_time", None)),
                read=None if skill is None or used is None else skill in used,
                assertions=(meta["passed"], meta["total"]) if "total" in meta else None,
            )
            key = f"{model}{task}/{s.id}" if several else f"{model}{s.id}"
            runs.setdefault(key, []).append(run)
    return runs


@dataclass(frozen=True)
class TriggerResult:
    query: str
    should_trigger: bool
    loaded: int
    runs: int

    @property
    def passed(self) -> bool:
        if not self.runs:  # every run failed
            return False
        rate = self.loaded / self.runs
        return rate > 0.5 if self.should_trigger else rate < 0.5


def trigger_results(logs: Sequence[Any]) -> list[TriggerResult]:
    """Each query's runs, from a trigger task's logs; a run that failed is left out."""
    by_query: dict[str, list[Any]] = {}
    for log in logs:
        for s in log.samples or []:
            by_query.setdefault(str(s.id), []).append(s)
    results = []
    # In the file's order: query-2 before query-10.
    for _, samples in sorted(by_query.items(), key=lambda item: _natural(item[0])):
        ran = [s for s in samples if s.error is None and "skill_triggered" in (s.scores or {})]
        first = samples[0]
        results.append(
            TriggerResult(
                query=first.input if isinstance(first.input, str) else str(first.input),
                should_trigger=bool((first.metadata or {}).get("should_trigger")),
                loaded=sum(
                    bool((s.scores["skill_triggered"].metadata or {}).get("triggered")) for s in ran
                ),
                runs=len(ran),
            )
        )
    return results


def _natural(text: str) -> list[Any]:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


def render_triggers(results: Sequence[TriggerResult]) -> str:
    """The trigger table and a one-line summary."""
    lines = ["  loaded  should  result  query"]
    for r in results:
        query = r.query if len(r.query) <= 70 else r.query[:69] + "…"
        lines.append(
            f"  {f'{r.loaded}/{r.runs}':<7} {'yes' if r.should_trigger else 'no':<7} "
            f"{'pass' if r.passed else 'FAIL':<7} {query}"
        )
    should = [r for r in results if r.should_trigger]
    should_not = [r for r in results if not r.should_trigger]
    lines.append(
        f"Loads for {sum(r.passed for r in should)} of {len(should)} queries that should "
        f"load it, and for {sum(not r.passed for r in should_not)} of {len(should_not)} "
        "that should not."
    )
    return "\n".join(lines)


def _mean(values: Sequence[float]) -> tuple[float, float | None] | None:
    """The mean, and the spread when there is more than one value."""
    if not values:
        return None
    return statistics.fmean(values), statistics.stdev(values) if len(values) > 1 else None


def _count(mean: tuple[float, float | None]) -> str:
    return f"{mean[0]:.0f}" + (f" ± {mean[1]:.0f}" if mean[1] is not None else "")


def _tokens(n: float) -> str:
    return f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.0f}k"


def _duration(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"


def render_comparison(results: Mapping[str, Sequence[Any]], skill: str | None = None) -> str:
    """Each sample's runs side by side, one column per arm.

    Pass rates first. Tool calls, tokens and time count only the runs that passed
    when every arm has one, so a run that gave up early doesn't read as efficient.
    """
    arms = {label: _runs(logs, skill) for label, logs in results.items()}
    labels = list(arms)
    width = max(14, *(len(label) + 2 for label in labels))
    keys = list(dict.fromkeys(key for runs in arms.values() for key in runs))
    name_width = max((len(key) for key in keys), default=0) + 2
    rows = [" " * (name_width + 16) + "".join(f"{label:<{width}}" for label in labels)]

    def row(name: str, title: str, cells: list[str]) -> None:
        rows.append(f"{name:<{name_width}}{title:<16}" + "".join(f"{c:<{width}}" for c in cells))

    for key in keys:
        per_arm = [arms[label].get(key, []) for label in labels]
        name = key
        passed = []
        for runs in per_arm:
            graded = [r for r in runs if r.passed is not None]
            errors = sum(r.error for r in runs)
            cell = f"{sum(r.passed for r in graded)}/{len(graded)}" if graded else "—"
            passed.append(cell + (f" ({errors} failed)" if errors else ""))
        row(name, "passed", passed)
        name = ""
        if any(r.assertions for runs in per_arm for r in runs):
            cells = []
            for runs in per_arm:
                counted = [r.assertions for r in runs if r.assertions]
                held = sum(a[0] for a in counted)
                cells.append(f"{held}/{sum(a[1] for a in counted)}" if counted else "—")
            row(name, "assertions", cells)
        all_pass = all(any(r.passed for r in runs) for runs in per_arm)
        eligible = [
            [r for r in runs if not r.error and (r.passed or not all_pass)] for runs in per_arm
        ]
        for title, value, fmt in (
            ("tool calls", lambda r: r.tool_calls, _count),
            ("API probes", lambda r: r.probes, _count),
            ("tokens", lambda r: r.tokens, lambda m: _tokens(m[0])),
            ("time", lambda r: r.seconds, lambda m: _duration(m[0])),
        ):
            means = [_mean([value(r) for r in runs if value(r) is not None]) for runs in eligible]
            if any(means):
                row(name, title, [fmt(m) if m else "—" for m in means])
        if skill is not None:
            cells = []
            for runs in per_arm:
                seen = [r.read for r in runs if r.read is not None]
                cells.append(f"{sum(seen)}/{len(seen)}" if seen else "—")
            row(name, "read the skill", cells)
    if keys:
        rows.append(
            "Tool calls, tokens and time count the runs that passed, when every column has one."
        )
    return "\n".join(rows)
