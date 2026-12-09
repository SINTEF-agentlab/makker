"""RunConfig: hash every input that can change a bench score.

A score delta is only attributable when you can show what changed between
two runs. The RunConfig records a hash of each tunable input (assembled
system prompt, every skill the session loads, the instantiated Julia manifest)
plus the code version and dependency versions. Two runs that differ in
exactly one hash answer "did that change help?" mechanically; runs from a
dirty working tree are labelled so they are never mistaken for clean
comparisons.
"""

from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from importlib import metadata
from pathlib import Path
from typing import Any


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(args: list[str]) -> str | None:
    repo = Path(__file__).resolve()
    try:
        out = subprocess.run(
            ["git", "-C", str(repo.parent), *args],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except OSError:
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _dist_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _skill_hashes(sources: Sequence[tuple[str, str]]) -> dict[str, str]:
    """One hash per skill the session loads, keyed by its name.

    The hash covers every file in the skill's folder except its tests (``evals/``),
    so an edit to a reference file or script counts as a change to the skill.
    """
    from makker.agent.skills import skills_in_use

    hashes: dict[str, str] = {}
    for skill in skills_in_use(sources):
        folder = skill.path.parent
        digest = hashlib.sha256()
        for path in sorted(folder.rglob("*")):
            rel = path.relative_to(folder)
            if path.is_file() and rel.parts[0] != "evals":
                digest.update(rel.as_posix().encode("utf-8") + b"\0" + path.read_bytes())
        hashes[skill.name] = digest.hexdigest()
    return hashes


# Bumped when the tasks or their scoring change so that scores no longer compare
# with earlier runs': once per release, with its benchmark.
# 2: values are read from a final ANSWER line, not the prose.
# 3: the unit-conversion task names the injected phase and default fluids, the source
# round-trip asks for what only a look at the source shows (and accepts a shell
# listing), the Mocca honesty task is gone (models fetched unreleased Mocca code
# that has the cycle it asked for), and the plotting task fails a plot made
# without returning its image.
# 4: tasks run on plugins (OPM Flow and no-simulator tasks added); a task that names no
# language accepts the Python REPL; the filesystem write tasks accept a file written
# through the shell; the headless plot is graded by its picture; the JutulDarcy tasks
# get 3M tokens; a mechanism check reads a script the Julia session includes.
EVAL_VERSION = 4


def _julia_packages(julia_project: Path | None) -> dict[str, str | None]:
    """The version the env resolved for each package it declares.

    The goldens follow unpinned upstream packages, so a score that moves with a
    release must be traceable to the versions it ran against.
    """
    if julia_project is None:
        return {}

    from makker.workspace import project_deps, resolved_package_version

    return {
        name: resolved_package_version(julia_project, name)
        for name in sorted(project_deps(julia_project))
    }


def build_runconfig(
    plugins: Sequence[Any] = (),
    *,
    surface: str,
    julia_project: Path | None = None,
    skill_sources: Sequence[tuple[str, str]] | None = None,
    skills_under_test: Sequence[str] = (),
    session: Any = None,
) -> dict[str, Any]:
    """The attribution record for one eval run (JSON-serializable).

    ``session`` is the sample's session host, whose plugins give the skills and
    the prompt their part; without one, ``plugins`` do. ``skill_sources`` are the
    skill folders otherwise (the bundled ones and the plugins' by default), and
    ``skills_under_test`` the names a run added to them.
    """
    from makker import __version__
    from makker.agent import skills
    from makker.agent.prompts import assemble_session_prompt
    from makker.plugins.base import collect_skill_dirs, select_for_surface

    layers = select_for_surface(session.session_plugins if session else plugins, surface)
    python = session.session.python is not None if session else True
    julia = session.session.julia is not None if session else True
    if skill_sources is None:
        skill_sources = skills.skill_sources(plugins=collect_skill_dirs(layers), user_skills=False)

    manifest = (julia_project / "Manifest.toml") if julia_project else None
    return {
        "eval_version": EVAL_VERSION,
        "makker": {
            "version": __version__,
            "commit": _git(["rev-parse", "HEAD"]),
            # Tracked files only: a scratch folder beside the code is not a change to it.
            "dirty": bool(_git(["status", "--porcelain", "--untracked-files=no"]) or None),
        },
        "surface": surface,
        "prompt_sha256": _sha256_text(
            # As the agent's builder puts it together, without the session's
            # folder and paths, and without what each plugin needs on this
            # machine (where a program was found), which differs between them.
            assemble_session_prompt(
                [replace(layer, needs=()) for layer in layers],
                python=python,
                julia=julia,
                open_windows=False,
                surface=surface,
            )
        ),
        "skills_sha256": _skill_hashes(skill_sources),
        "skills_under_test": sorted(skills_under_test),
        "skills_off": sorted(skills.disabled_skills()),
        "plugins": list(session.plugin_entries) if session else [p.name for p in plugins],
        "manifest_sha256": (
            _sha256_file(manifest) if manifest is not None and manifest.exists() else None
        ),
        "julia_packages": _julia_packages(julia_project),
        "deps": {
            name: _dist_version(name)
            for name in ("deepagents", "langchain", "langgraph", "inspect-ai")
        },
        "runtime": {
            "python": sys.version.split()[0],
            "platform": platform.system().lower(),
        },
    }
