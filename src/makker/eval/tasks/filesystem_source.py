"""Per-simulator filesystem round-trip against the real installed env.

The :mod:`~makker.eval.tasks.filesystem` suite is hermetic (no simulator
environment); this is its realism counterpart, the way
:mod:`~makker.eval.tasks.search_source` is to
:mod:`~makker.eval.tasks.search`. Each sample instantiates the simulator's
Julia environment (``needs_env``), so the file tools, the read-only depot
guard, and the loaded simulator stack are all present, and checks that the path
model still holds with them in play: inspect the installed package source at its
real path, then write a workspace file by a relative path. The first
run on a cold depot is slow, so this is the opt-in realism layer rather than
part of the fast default::

    uv run makker eval filesystem_source

Grading is structural and robust to upstream churn: the workspace output file
must exist and the answer must name the package whose source path was found
(``pkgdir`` reports it for whatever version is installed). Exact paths and
filenames inside the depot are deliberately not pinned, since they move with
each release and the Julia depot hashes them.
"""

from __future__ import annotations

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import includes

from makker.eval.scorers import (
    no_interpreters_via_execute,
    no_unresolvable_path_in_julia,
    used_any_tool,
    workspace_file_exists,
)
from makker.eval.solver import load_eval_credentials, makker_solver
from makker.plugins import environments

load_eval_credentials()

_SIMULATORS = ("jutuldarcy", "battmo", "fimbul", "mocca")


@task
def filesystem_source() -> Task:
    """Read installed source at its real path, then write a workspace file, per simulator."""
    samples = []
    for sim in _SIMULATORS:
        package = environments.get(sim).julia.package
        samples.append(
            Sample(
                id=f"fss-{sim}-source-to-workspace",
                input=(
                    f"The {package} package is installed in this environment. Find its "
                    "source directory using the path supplied in the session context, look "
                    "in its `src` folder, and write the directory's path and the names of "
                    "the files directly in `src` to a new workspace file "
                    f"`notes/{package}_source.txt`. Reply with the path you wrote."
                ),
                # The reported source path always contains the package name, so a
                # correct round-trip names it. The path itself is not pinned.
                target=package,
                metadata={"skills": ["workspace-and-source"], "needs_env": True, "plugins": [sim]},
            )
        )
    return Task(
        dataset=samples,
        solver=makker_solver(),
        scorer=[
            includes(),
            workspace_file_exists("notes/*_source.txt"),
            # Listing `src` in the shell looks at the source as well as `ls` does.
            used_any_tool(["read_file", "grep", "glob", "ls", "execute"]),
            no_unresolvable_path_in_julia(),
            no_interpreters_via_execute(),
        ],
        time_limit=2400,
        token_limit=2_000_000,
        message_limit=60,
    )


TASKS = [filesystem_source]
