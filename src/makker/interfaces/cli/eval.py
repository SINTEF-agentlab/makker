"""``makker eval`` subcommand: run bench suites through Inspect AI.

A thin wrapper over ``inspect eval`` that loads provider keys the way the
app does (the global Makker ``.env`` plus the working directory's)
*before* Inspect resolves the target model, points logs at a stable
location, and defaults to one sample at a time; the agent under test uses
process-global workspace state, so samples must not run concurrently.
"""

from __future__ import annotations

import argparse
import gc
import os
import sys
from pathlib import Path
from typing import Any

from makker.eval.skill_tests import Arm, arm_environment, render_comparison


def _tasks_dir() -> Path:
    from makker.eval import tasks

    return Path(tasks.__file__).resolve().parent


def _available_suites() -> dict[str, str]:
    """Suite name -> first docstring line, for ``--list``."""
    suites: dict[str, str] = {}
    for path in sorted(_tasks_dir().glob("*.py")):
        if path.name.startswith("_"):
            continue
        title = ""
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip().strip('"')
            if stripped:
                title = stripped
                break
        suites[path.stem] = title
    return suites


def build_parser(prog: str = "makker eval") -> argparse.ArgumentParser:
    from makker.surfaces import EVAL_SURFACES

    parser = argparse.ArgumentParser(
        prog=prog,
        description="Run makker-bench suites through Inspect AI.",
        epilog=(
            "Examples: `makker eval canary`; "
            "`makker eval canary guardrails --model <provider/model>,<provider/model>`. "
            "A run ends with the command that opens its logs in Inspect's viewer."
        ),
    )
    parser.add_argument(
        "tasks",
        nargs="*",
        help="Suite names (see --list) or paths to Inspect task files. Add @task to "
        "run a single task, e.g. jutuldarcy@<task> or tasks.py@<task>.",
    )
    parser.add_argument(
        "--model",
        help="Model id(s) as in the app (provider:model) or Inspect's provider/model, "
        "comma-separated for a matrix. Defaults to the agent's default model.",
    )
    parser.add_argument(
        "--epochs",
        type=int,
        default=1,
        help="Repetitions per sample, for variance (default 1).",
    )
    parser.add_argument(
        "--epochs-reducer",
        help="How to combine scores across epochs, comma-separated Inspect "
        "reducer names: mean, median, max, pass_at_2, at_least_2, ...",
    )
    parser.add_argument(
        "--max-samples",
        type=int,
        default=1,
        help="Concurrent samples (default 1; the agent's workspace state is "
        "process-global, so higher values only interleave sessions).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Run only the first N samples of each task.",
    )
    parser.add_argument(
        "--context-window",
        type=int,
        default=None,
        metavar="TOKENS",
        help="Run as if this context size were chosen for the model.",
    )
    parser.add_argument(
        "--surface",
        choices=EVAL_SURFACES,
        default=EVAL_SURFACES[0],
        help="The front end each sample runs on: the agent's display guidance and how "
        "its plots are made follow it (default %(default)s).",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=None,
        help="Where Inspect writes eval logs (default: Makker home /eval-logs).",
    )
    parser.add_argument(
        "--skill",
        action="append",
        default=[],
        metavar="FOLDER",
        help="Run with this skill folder added (it replaces a bundled skill of the "
        "same name). Repeat for several.",
    )
    parser.add_argument(
        "--without-skill",
        action="append",
        default=[],
        metavar="NAME",
        help="Run with this skill turned off. Repeat for several.",
    )
    parser.add_argument(
        "--compare-skill",
        metavar="FOLDER|NAME",
        help="Run everything twice, with this skill and without it, and compare: a "
        "skill folder, or the name of a skill the run has anyway.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_suites",
        help="List available suites, with the tasks of those that hold several, and exit.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="all_suites",
        help="Run every built-in suite (cannot be combined with suite names).",
    )
    return parser


def run(args: argparse.Namespace) -> int:
    if args.list_suites:
        for name, title in _available_suites().items():
            print(f"{name:12} {title}")
            tasks = [factory.__name__ for factory in _suite_factories(name)]
            if len(tasks) > 1:
                print(f"{'':12} tasks: {', '.join(tasks)}")
        return 0

    if args.all_suites and args.tasks:
        print("error: --all cannot be combined with suite names.", file=sys.stderr)
        return 2
    task_args = list(_available_suites()) if args.all_suites else args.tasks
    if not task_args:
        print("error: name at least one suite or pass --all (see --list).", file=sys.stderr)
        return 2
    try:
        models = eval_models(args.model)
        base = Arm("", tuple(_skill_folders(args.skill)), tuple(args.without_skill))
        arms = _compare_arms(args.compare_skill, base) if args.compare_skill else (base,)
        names = [_skill_name(folder) for folder in arms[0].skills]
        if twice := sorted({name for name in names if names.count(name) > 1}):
            raise ValueError(f"more than one skill to add is named {', '.join(twice)}.")
        for name in task_args:
            _check_target(name)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    prepare_eval_environment(args.surface, args.context_window)

    from inspect_ai import Epochs

    epochs: int | Epochs = args.epochs
    if args.epochs_reducer:
        epochs = Epochs(args.epochs, args.epochs_reducer.split(","))
    log_dir = eval_log_dir(args.log_dir)
    results: dict[str, list[Any]] = {}
    for arm in arms:
        with arm_environment(arm):
            # Built-in suites are imported and instantiated (Inspect's file loader
            # only takes paths relative to the working directory); a path argument
            # is handed to Inspect as the user typed it, in a run of its own: given
            # tasks and paths in one list, Inspect drops the paths.
            resolved, paths = _suite_tasks(task_args)
            results[arm.label] = [
                log
                for tasks in (resolved, paths)
                if tasks
                for log in run_eval(
                    tasks,
                    models=models,
                    epochs=epochs,
                    log_dir=log_dir,
                    max_samples=args.max_samples,
                    limit=args.limit,
                    metadata={"skill_arm": arm.label} if arm.label else None,
                )
            ]
    logs = [log for arm_logs in results.values() for log in arm_logs]
    finish_eval(logs, log_dir)
    if args.compare_skill:
        print("\n" + render_comparison(results, skill=_skill_name(args.compare_skill)))
    return 0 if all(log.status == "success" for log in logs) else 1


def eval_models(spec: str | None) -> list[str]:
    """Inspect's names for the models in ``spec`` (app ids or Inspect names,
    comma-separated), the default model when there is none."""
    from makker.eval.solver import inspect_model, makker_model
    from makker.models import DEFAULT_MODEL, providers

    # An app id (provider:model) is given to Inspect under its own name.
    known_providers = providers()
    models = [
        inspect_model(m) if m.partition(":")[0] in known_providers else m
        for m in (spec or DEFAULT_MODEL).split(",")
    ]
    unknown = [model for model in models if makker_model(model) is None]
    if unknown:
        known = ", ".join(f"{name}:" for name in known_providers)
        raise ValueError(f"Makker has no provider for {', '.join(unknown)} (known: {known}).")
    return models


def prepare_eval_environment(surface: str, context_window: int | None = None) -> None:
    """Set up the process for eval runs: provider keys, endpoints, the surface and the
    context size the solver reads."""
    # Keys, and a configured endpoint's address, must be in the environment before
    # Inspect resolves the model.
    from makker.eval.solver import SURFACE_ENV, TARGET_WINDOW_ENV, load_eval_credentials

    load_eval_credentials()
    # The solver reads the surface and the chosen context size from the
    # environment, which a plain `inspect eval` can set too.
    os.environ[SURFACE_ENV] = surface
    if context_window:
        os.environ[TARGET_WINDOW_ENV] = str(context_window)


def eval_log_dir(log_dir: Path | None) -> Path:
    from makker.paths import state_home

    return log_dir or (state_home() / "eval-logs")


def run_eval(tasks: Any, *, models: list[str], log_dir: Path, **kwargs: Any) -> list[Any]:
    """Run ``tasks`` through Inspect, one sample and one task at a time."""
    from inspect_ai import eval as inspect_eval

    kwargs.setdefault("max_samples", 1)
    logs = inspect_eval(
        tasks=tasks,
        model=models,
        # One task (and so one model of a matrix) at a time. Sessions run one by
        # one anyway (the solver's lock), and a sample queued behind another
        # task's spends its own time limit waiting: in a three-model run, two
        # honesty samples timed out before their agent had started.
        max_tasks=1,
        log_dir=str(log_dir),
        **kwargs,
    )
    # A model client this run's sessions left behind (a stopped turn leaves cycles)
    # is collected here, with no event loop running, so it doesn't close itself on
    # the next run's loop with connections from this one: a traceback in the output
    # of a command that makes several runs.
    gc.collect()
    return logs


def finish_eval(logs: list[Any], log_dir: Path) -> None:
    """Say where the logs are, and link each sample's verdict onto its session."""
    print(f"\nLogs: {log_dir}\nView them with: {view_command(log_dir)}")
    # Write each sample's pass/fail back onto its session so the run can be reviewed
    # against ground truth (`makker review`). Best-effort: never fail over it.
    try:
        from makker.review.eval_link import link_eval_results

        linked = link_eval_results(logs)
        if linked:
            print(f"Linked eval verdicts onto {linked} session(s) for `makker review`.")
    except Exception:
        pass


def view_command(log_dir: Path) -> str:
    """The command that opens Inspect's log viewer on ``log_dir``. It runs Inspect
    with Makker's own Python: a `uv tool install` puts no `inspect` on the PATH."""
    import subprocess

    return subprocess.list2cmdline(
        [sys.executable, "-m", "inspect_ai", "view", "--log-dir", str(log_dir)]
    )


def _suite_tasks(names: list[str]) -> tuple[list[Any], list[str]]:
    """The built-in suites in ``names``, instantiated, and the task file paths.

    Instantiated again for each arm of a comparison: a task runs once.
    """
    resolved: list[Any] = []
    paths: list[str] = []
    for name in names:
        base, task = _split_target(name)
        if Path(base).exists():
            # Inspect takes ``file.py@task`` itself.
            paths.append(name)
        else:
            resolved.extend(factory() for factory in _suite_factories(base, task))
    return resolved, paths


def _split_target(name: str) -> tuple[str, str | None]:
    """``suite@task`` or ``file.py@task`` -> (suite or file, task); otherwise (name, None)."""
    base, sep, task = name.rpartition("@")
    if sep and base and task and not Path(name).exists():
        return base, task
    return name, None


def _suite_factories(suite: str, task: str | None = None) -> list[Any]:
    """The task factories of a built-in suite, or only the one named ``task``."""
    import importlib

    module = importlib.import_module(f"makker.eval.tasks.{suite}")
    # A suite module exposes one task named like the module, or
    # several through a TASKS list of task factories.
    factories = list(getattr(module, "TASKS", None) or [getattr(module, suite)])
    if task is None:
        return factories
    chosen = [f for f in factories if getattr(f, "__name__", None) == task]
    if not chosen:
        known = ", ".join(getattr(f, "__name__", "?") for f in factories)
        raise ValueError(f"suite {suite} has no task {task} (its tasks: {known}).")
    return chosen


def _check_target(name: str) -> None:
    """Raise ValueError unless ``name`` is a suite or a task file, with or without ``@task``."""
    base, task = _split_target(name)
    if Path(base).exists():
        return
    if base not in _available_suites():
        raise ValueError(f"unknown suite or path: {name} (see --list).")
    if task is not None:
        _suite_factories(base, task)


def _skill_folders(folders: list[str]) -> list[str]:
    for folder in folders:
        if not (Path(folder).expanduser() / "SKILL.md").is_file():
            raise ValueError(f"{folder} is not a skill folder (no SKILL.md in it).")
    return [str(Path(folder).expanduser().resolve()) for folder in folders]


def _compare_arms(skill: str, base: Arm) -> tuple[Arm, Arm]:
    from makker.eval.skill_tests import bundled_skill_names, skill_arms

    if (Path(skill).expanduser() / "SKILL.md").is_file():
        return skill_arms(_skill_folders([skill])[0], base)
    if skill not in bundled_skill_names():
        raise ValueError(f"{skill} is neither a skill folder nor a bundled skill.")
    return skill_arms(skill, base)


def _skill_name(skill: str) -> str:
    from makker.agent.skills import read_skill

    folder = Path(skill).expanduser()
    return read_skill(folder / "SKILL.md").name if (folder / "SKILL.md").is_file() else skill
