"""``makker eval`` subcommand: run bench suites through Inspect AI.

A thin wrapper over ``inspect eval`` that loads provider keys the way the
app does (the global Makker ``.env`` plus the working directory's)
*before* Inspect resolves the target model, points logs at a stable
location, and defaults to one sample at a time; the agent under test uses
process-global workspace state, so samples must not run concurrently.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any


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
            "View results with `uv run inspect view --log-dir <dir>`."
        ),
    )
    parser.add_argument(
        "tasks",
        nargs="*",
        help="Suite names (see --list) or paths to Inspect task files.",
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
        "--list",
        action="store_true",
        dest="list_suites",
        help="List available suites and exit.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="all_suites",
        help="Run every built-in suite (cannot be combined with suite names).",
    )
    return parser


def run(args: argparse.Namespace) -> int:
    try:
        import makker.eval  # noqa: F401
    except ImportError:
        print(
            "error: the eval extra is not installed. Run: uv sync --extra eval",
            file=sys.stderr,
        )
        return 2

    if args.list_suites:
        for name, title in _available_suites().items():
            print(f"{name:12} {title}")
        return 0

    if args.all_suites and args.tasks:
        print("error: --all cannot be combined with suite names.", file=sys.stderr)
        return 2
    task_args = list(_available_suites()) if args.all_suites else args.tasks
    if not task_args:
        print("error: name at least one suite or pass --all (see --list).", file=sys.stderr)
        return 2
    from makker.eval.solver import inspect_model, makker_model
    from makker.models import DEFAULT_MODEL, providers

    # An app id (provider:model) is given to Inspect under its own name.
    known_providers = providers()
    models = [
        inspect_model(m) if m.partition(":")[0] in known_providers else m
        for m in (args.model or DEFAULT_MODEL).split(",")
    ]
    unknown = [model for model in models if makker_model(model) is None]
    if unknown:
        known = ", ".join(f"{name}:" for name in known_providers)
        print(
            f"error: Makker has no provider for {', '.join(unknown)} (known: {known}).",
            file=sys.stderr,
        )
        return 2

    # Keys must be in the environment before Inspect resolves the model, and so must
    # a configured endpoint's URL, which Inspect reads for openai-api/<name>/<model>.
    from makker.credentials import load_user_credentials
    from makker.endpoints import endpoints

    load_user_credentials()
    for endpoint in endpoints().values():
        os.environ.setdefault(endpoint.base_url_env_var, endpoint.base_url)

    # The solver reads the surface and the chosen context size from the
    # environment, which a plain `inspect eval` can set too.
    from makker.eval.solver import SURFACE_ENV, TARGET_WINDOW_ENV

    os.environ[SURFACE_ENV] = args.surface
    if args.context_window:
        os.environ[TARGET_WINDOW_ENV] = str(args.context_window)

    # Built-in suites are imported and instantiated (Inspect's file loader
    # only takes paths relative to the working directory); a path argument
    # is handed to Inspect as the user typed it, in a run of its own: given
    # tasks and paths in one list, Inspect drops the paths.
    import importlib

    resolved: list[Any] = []
    paths: list[str] = []
    for name in task_args:
        if Path(name).exists():
            paths.append(name)
            continue
        if (_tasks_dir() / f"{name}.py").exists():
            module = importlib.import_module(f"makker.eval.tasks.{name}")
            # A suite module exposes one task named like the module, or
            # several through a TASKS list of task factories.
            factories = getattr(module, "TASKS", None) or [getattr(module, name)]
            resolved.extend(factory() for factory in factories)
            continue
        print(f"error: unknown suite or path: {name} (see --list).", file=sys.stderr)
        return 2

    from makker.paths import state_home

    log_dir = args.log_dir or (state_home() / "eval-logs")

    from inspect_ai import Epochs
    from inspect_ai import eval as inspect_eval

    epochs: int | Epochs = args.epochs
    if args.epochs_reducer:
        epochs = Epochs(args.epochs, args.epochs_reducer.split(","))

    logs = [
        log
        for tasks in (resolved, paths)
        if tasks
        for log in inspect_eval(
            tasks=tasks,
            model=models,
            epochs=epochs,
            max_samples=args.max_samples,
            # One task (and so one model of a matrix) at a time. Sessions run one by
            # one anyway (the solver's lock), and a sample queued behind another
            # task's spends its own time limit waiting: in a three-model run, two
            # honesty samples timed out before their agent had started.
            max_tasks=1,
            limit=args.limit,
            log_dir=str(log_dir),
        )
    ]
    print(f"\nLogs: {log_dir} (view with `uv run inspect view --log-dir {log_dir}`)")

    # Write each sample's pass/fail back onto its session so the run can be reviewed
    # against ground truth (`makker review`). Best-effort: never fail over it.
    try:
        from makker.review.eval_link import link_eval_results

        linked = link_eval_results(logs)
        if linked:
            print(f"Linked eval verdicts onto {linked} session(s) for `makker review`.")
    except Exception:
        pass

    return 0 if all(log.status == "success" for log in logs) else 1
