"""``makker skills``: list, add, remove, and turn skills on and off.

Skills are folders with a ``SKILL.md`` (see ``makker.agent.skills`` for where
Makker finds them). Every change counts from the agent's next message, in a
session that is already running too.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path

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
from makker.interfaces.cli._helpers import add_workspace_flags, folder_simulator
from makker.paths import workspace_root
from makker.simulators import registry

ACTIONS = ("list", "add", "remove", "enable", "disable")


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
            "  makker skills remove my-skill"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("action", nargs="?", default="list", choices=ACTIONS)
    parser.add_argument("target", nargs="?", help="A path for add, a skill name otherwise.")
    parser.add_argument(
        "--project",
        action="store_true",
        help="add: put the skill in this folder's .agents/skills instead of your own skills.",
    )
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
        if args.action == "add":
            return _add(Path(args.target).expanduser(), ws, project=args.project)
        if args.action == "remove":
            return _remove(args.target, ws)
        return _set_enabled(args.target, ws, enabled=args.action == "enable")
    except SkillInstallError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _sources(ws: Path) -> list[tuple[str, str]]:
    name = folder_simulator(None, ws)
    adapter = registry.get(name) if name in registry.names() else None
    return skill_sources(adapter, workspace=ws)


def _list(ws: Path) -> int:
    sources = _sources(ws)
    states = skill_states(sources)
    width = max((len(state.skill.name) for state in states), default=0) + 2
    for folder, label in sources:
        here = [state for state in states if state.skill.source == label]
        print(f"{label}  {_short(folder)}" + ("" if here else "  (none)"))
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
        print(f"Added {skill.name} to {_short(str(skill.path.parent))}.")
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
            f"{name!r} is a {elsewhere.source} skill ({_short(str(elsewhere.path.parent))}), "
            f"which `makker skills` doesn't remove. Turn it off with "
            f"`makker skills disable {name}`."
        ) from None
    print(f"Removed {name} ({_short(str(removed))}).")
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


def _short(path: str) -> str:
    with contextlib.suppress(ValueError):
        return str(Path("~") / Path(path).relative_to(Path.home()))
    return path
