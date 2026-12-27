"""``makker skills``: list, add, remove, turn on and off, and test skills.

Skills are folders with a ``SKILL.md`` (see ``makker.agent.skills`` for where
Makker finds them). Every change counts from the agent's next message, in a
session that is already running too. ``test`` runs the tests in a skill's
``evals/`` folder (see ``makker.eval.skill_tests``).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from makker.agent.skills import (
    SkillInstallError,
    disabled_skills,
    install_skills,
    project_skills_dir,
    remove_skill,
    scan_skills,
    set_skill_enabled,
    skill_sources,
    skill_states,
    user_skills_dir,
)
from makker.interfaces.cli._helpers import add_workspace_flags
from makker.paths import tilde, workspace_root
from makker.plugins import listing
from makker.plugins.base import collect_skill_dirs

ACTIONS = ("list", "add", "remove", "enable", "disable", "test")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="makker skills",
        description=(
            "List the skills Makker uses here, add your own, and turn skills on or off. "
            "A skill is a folder with a SKILL.md. Changes count from the next message."
        ),
        epilog=(
            "examples:\n"
            "  makker skills\n"
            "  makker skills add ./my-skill            (a folder, a .zip, or a SKILL.md)\n"
            "  makker skills add ./my-skill --project  (only for this folder)\n"
            "  makker skills disable pdf\n"
            "  makker skills remove my-skill\n"
            "  makker skills test my-skill               (its evals/, with and without it)"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("action", nargs="?", default="list", choices=ACTIONS)
    parser.add_argument(
        "target", nargs="?", help="A path for add, a skill name (or folder, for test) otherwise."
    )
    parser.add_argument(
        "--project",
        action="store_true",
        help="add: put the skill in this folder's .agents/skills instead of your own skills.",
    )
    test = parser.add_argument_group("test")
    test.add_argument(
        "--model", help="The model to test on, as in the app (default: the app's default)."
    )
    test.add_argument(
        "--runs", type=int, default=3, help="Runs per trigger query (default %(default)s)."
    )
    test.add_argument(
        "--epochs", type=int, default=1, help="Runs per case and arm (default %(default)s)."
    )
    only = test.add_mutually_exclusive_group()
    only.add_argument("--triggers-only", action="store_true", help="Only the trigger queries.")
    only.add_argument("--cases-only", action="store_true", help="Only the cases.")
    test.add_argument(
        "--grader", help="The model that judges assertions (default: the one under test)."
    )
    test.add_argument("--log-dir", type=Path, help="Where the eval logs go.")
    add_workspace_flags(parser)
    return parser


def run(args: argparse.Namespace) -> int:
    ws = workspace_root()
    if args.action == "list":
        return _list(ws)
    if not args.target:
        what = "a folder, .zip or SKILL.md" if args.action == "add" else "a skill name"
        print(f"error: `makker skills {args.action}` needs {what}.", file=sys.stderr)
        return 2
    try:
        if args.action == "test":
            return _test(args.target, ws, args)
        if args.action == "add":
            return _add(Path(args.target).expanduser(), ws, project=args.project)
        if args.action == "remove":
            return _remove(args.target, ws)
        return _set_enabled(args.target, ws, enabled=args.action == "enable")
    except (SkillInstallError, ValueError) as exc:  # SkillTestError is a ValueError
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _sources(ws: Path) -> list[tuple[str, str]]:
    return skill_sources(plugins=collect_skill_dirs(listing.layers(ws)), workspace=ws)


def _list(ws: Path) -> int:
    sources = _sources(ws)
    states = skill_states(sources)
    width = max((len(state.skill.name) for state in states), default=0) + 2
    for folder, label in sources:
        here = [state for state in states if state.skill.source == label]
        print(f"{label}  {tilde(folder)}" + ("" if here else "  (none)"))
        for state in here:
            skill = state.skill
            text = skill.description
            if len(text) > 70:
                text = text[:69] + "…"
            note = state.note
            print(f"  {skill.name:<{width}}{text}" + (f"  [{note}]" if note else ""))
    print(
        "\nAdd your own with `makker skills add <folder|zip>` (`--project` for this "
        "folder only), or put a skill folder in one of the folders above."
    )
    return 0


def _add(source: Path, ws: Path, *, project: bool) -> int:
    dest = project_skills_dir(ws) if project else user_skills_dir()
    for skill in install_skills(source, dest):
        print(f"Added {skill.name} to {tilde(skill.path.parent)}.")
        for problem in skill.problems:
            print(f"  note: {problem}")
    if not project:
        print("It is yours in every folder. Makker uses it from the next message.")
    else:
        print("It belongs to this folder. Makker uses it from the next message.")
    return 0


def _remove(name: str, ws: Path) -> int:
    roots = [project_skills_dir(ws), user_skills_dir()]
    try:
        removed = remove_skill(name, roots)
    except SkillInstallError:
        skills = scan_skills(_sources(ws))
        elsewhere = next((s for s in skills if s.name == name), None)
        if elsewhere is None:
            raise SkillInstallError(f"no skill named {name!r}") from None
        raise SkillInstallError(
            f"{name!r} is a {elsewhere.source} skill ({tilde(elsewhere.path.parent)}), "
            f"which `makker skills` doesn't remove. Turn it off with "
            f"`makker skills disable {name}`."
        ) from None
    print(f"Removed {name} ({tilde(removed)}).")
    return 0


def _set_enabled(name: str, ws: Path, *, enabled: bool) -> int:
    skills = scan_skills(_sources(ws))
    if enabled and name not in disabled_skills():
        print(f"{name} is not turned off.")
        return 0
    if not enabled and not any(s.name == name for s in skills):
        raise SkillInstallError(f"no skill named {name!r}")
    set_skill_enabled(name, enabled)
    print(f"Turned {name} {'on' if enabled else 'off'} in every folder.")
    return 0


def _test(target: str, ws: Path, args: argparse.Namespace) -> int:
    """Run a skill's tests: its trigger queries, then its cases with it and without."""
    from makker.agent.skills import read_skill
    from makker.eval.skill_tests import (
        arm_environment,
        bench_tasks,
        bundled_skill_names,
        case_tasks,
        load_skill_tests,
        render_comparison,
        render_triggers,
        skill_arms,
        trigger_results,
        trigger_task,
    )
    from makker.interfaces.cli.eval import (
        eval_log_dir,
        eval_models,
        finish_eval,
        prepare_eval_environment,
        run_eval,
    )
    from makker.surfaces import EVAL_SURFACES

    folder = Path(target).expanduser()
    if (folder / "SKILL.md").is_file():
        skill = read_skill(folder / "SKILL.md")
    else:
        skill = next((s for s in _in_use(ws) if s.name == target), None)
        if skill is None:
            raise SkillInstallError(f"no skill named {target!r} here")
    folder = skill.path.parent.resolve()
    plugins, bundled = _home_of(folder, ws)
    tests = load_skill_tests(folder)
    bench = bench_tasks(skill.name) if bundled and not args.triggers_only else []
    queries = tests.queries if not args.cases_only else ()
    cases = tests.cases if not args.triggers_only else ()
    if not (queries or cases or bench):
        print(
            f"{skill.name} has no tests to run. Add trigger queries in "
            f"{tilde(folder / 'evals' / 'eval_queries.json')} or cases in "
            f"{tilde(folder / 'evals' / 'evals.json')}.",
            file=sys.stderr,
        )
        return 2
    models = eval_models(args.model)
    if len(models) > 1:
        raise ValueError("a skill is tested on one model at a time.")
    prepare_eval_environment(EVAL_SURFACES[0])
    grader = _grader(args.grader) if cases else None
    log_dir = eval_log_dir(args.log_dir)
    # A skill that comes with Makker is in every run, and turned off for the one
    # without; any other is added for the run with it.
    with_skill, without = skill_arms(skill.name if bundled else str(folder))
    print(
        f"Testing {skill.name} ({tilde(folder)}) on {models[0]}, "
        f"with {', '.join(plugins) or 'no plugins'}."
    )
    if skill.name in bundled_skill_names() and not bundled:
        print("It replaces the built-in skill of that name, which the run without it uses.")

    logs: list = []
    failed = False
    if queries:
        with arm_environment(with_skill):
            run = run_eval(
                [trigger_task(tests, plugins=plugins, runs=args.runs)],
                models=models,
                log_dir=log_dir,
            )
        logs += run
        results = trigger_results(run)
        failed |= not all(r.passed for r in results)
        print(f"\nTrigger queries ({args.runs} runs each)\n" + render_triggers(results))
    if cases or bench:
        compared: dict[str, list] = {}
        for arm in (with_skill, without):
            # Built again for each arm: a task runs once.
            tasks = [
                *case_tasks(tests, plugins=plugins, grader=grader),
                *(bench_tasks(skill.name) if bench else []),
            ]
            with arm_environment(arm):
                compared[arm.label] = run_eval(
                    tasks,
                    models=models,
                    log_dir=log_dir,
                    epochs=args.epochs,
                    metadata={"skill_arm": arm.label},
                )
        logs += [log for run in compared.values() for log in run]
        failed |= _any_failed(compared[with_skill.label])
        print("\nCases\n" + render_comparison(compared, skill=skill.name))
    finish_eval(logs, log_dir)
    return 1 if failed or any(log.status != "success" for log in logs) else 0


def _in_use(ws: Path) -> list:
    """The skills a session here would load, by name, whether on or off."""
    from makker.agent.skills import scan_skills, winning_skills

    return winning_skills(scan_skills(_sources(ws)))


def _home_of(folder: Path, ws: Path) -> tuple[list[str], bool]:
    """The plugins to test a skill on, and whether a session has the skill without
    adding it: the plugin it comes with, else the folder's, else the eval's default."""
    from makker.eval.solver import DEFAULT_PLUGINS
    from makker.paths import SHARED_SKILLS_DIR
    from makker.plugins.finding import available

    for name, plugin in available(ws).items():
        if any(folder.is_relative_to(d.resolve()) for d in plugin.skill_dirs):
            return _anywhere([name], ws), True
    bundled = folder.is_relative_to(SHARED_SKILLS_DIR.resolve())
    return _anywhere(list(listing.project_list(ws) or DEFAULT_PLUGINS), ws), bundled


def _anywhere(entries: list[str], ws: Path) -> list[str]:
    """``entries`` as a session in another folder finds them: the test runs in a
    scratch folder, where the project's own plugins and a relative path are not."""
    from makker.plugins.finding import find
    from makker.plugins.folder import ORIGIN_PATH, ORIGIN_PROJECT, PluginError

    found = []
    for entry in entries:
        try:
            plugin = find(entry, ws)
        except PluginError:
            found.append(entry)  # said where the session starts
            continue
        local = plugin.origin in (ORIGIN_PROJECT, ORIGIN_PATH)
        found.append(str(plugin.path) if local else entry)
    return found


def _grader(model: str | None) -> str | None:
    """The grader as a Makker model id, refused up front when its key is missing."""
    if model is None:
        return None
    from makker.eval.solver import makker_model
    from makker.interfaces.cli.eval import eval_models
    from makker.models import key_env_var

    grader = makker_model(eval_models(model)[0])
    if grader and (var := key_env_var(grader)) and not os.environ.get(var):
        raise ValueError(f"the grader {grader} needs {var}; add it with `makker key`.")
    return grader


def _any_failed(logs: list) -> bool:
    """Whether a case failed, failed to run, or could not be graded."""
    from makker.eval.report import _classify

    def failed(sample: Any) -> bool:
        scores = sample.scores or {}
        verdict = _classify(sample, {k: str(v.value) for k, v in scores.items()})[0]
        ungraded = any(str(score.value) == "N" for score in scores.values())
        return verdict == "fail" or sample.error is not None or ungraded

    return any(failed(s) for log in logs for s in log.samples or [])
