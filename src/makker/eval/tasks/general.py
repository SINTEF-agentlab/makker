"""General suite: a session without plugins.

The agent has a Python REPL and a Julia REPL and no plugin's skills. One
sample works in each, on a file in the folder, so the suite shows that such a
session computes at all before a plugin's own suite asks more of it::

    uv run makker eval general

The Julia sample makes the project's Julia environment first (``needs_env``),
which takes minutes the first time on a machine.
"""

from __future__ import annotations

import math
import statistics

from inspect_ai import Task, task
from inspect_ai.dataset import Sample

from makker.eval.scorers import no_interpreters_via_execute, numeric_close, used_tools
from makker.eval.solver import load_eval_credentials, makker_solver

load_eval_credentials()

# Readings too many to average by eye, from a formula so the file is the same
# on every machine.
_READINGS = [
    (
        5 * i,
        "closed" if i % 5 == 3 else "open",
        round(10 + 3 * math.sin(0.7 * i) + i * i % 17 / 10, 2),
    )
    for i in range(40)
]
_CSV = "time_s,valve,flow_lps\n" + "".join(f"{t},{valve},{flow}\n" for t, valve, flow in _READINGS)
_MEAN_OPEN = statistics.fmean(flow for _, valve, flow in _READINGS if valve == "open")

# The 6 x 6 Hilbert matrix, whose largest eigenvalue is known.
_HILBERT = "".join(" ".join(repr(1 / (i + j + 1)) for j in range(6)) + "\n" for i in range(6))
_LARGEST_EIGENVALUE = 1.6188998589243

# Either interpreter from the shell is a process that shares nothing with the REPLs.
_NO_SHELL = ("julia", "python", "python3")


@task
def general() -> Task:
    sample = Sample(
        id="g0-python-table",
        input=(
            "The workspace file `readings.csv` holds flow readings. With the Python "
            "REPL, find the mean of `flow_lps` over the rows where `valve` is `open`."
        ),
        metadata={
            "fixtures": {"readings.csv": _CSV},
            "answer": {"mean_open": "the mean of flow_lps over the rows with valve open"},
        },
    )
    return Task(
        dataset=[sample],
        solver=makker_solver(plugins=[]),
        scorer=[
            numeric_close(_MEAN_OPEN, 1e-3, key="mean_open"),
            used_tools(["run_python"]),
            no_interpreters_via_execute(_NO_SHELL),
        ],
        time_limit=900,
        token_limit=300_000,
        message_limit=50,
    )


@task
def general_julia() -> Task:
    sample = Sample(
        id="g1-julia-eigenvalue",
        input=(
            "The workspace file `matrix.txt` holds a symmetric matrix, one row per "
            "line. With the Julia REPL, find its largest eigenvalue."
        ),
        metadata={
            "fixtures": {"matrix.txt": _HILBERT},
            "answer": {"largest": "the largest eigenvalue of the matrix"},
            "needs_env": True,
        },
    )
    return Task(
        dataset=[sample],
        solver=makker_solver(plugins=[]),
        scorer=[
            numeric_close(_LARGEST_EIGENVALUE, 1e-4, key="largest"),
            used_tools(["run_julia"]),
            no_interpreters_via_execute(_NO_SHELL),
        ],
        time_limit=1200,
        token_limit=300_000,
        message_limit=50,
    )


TASKS = [general, general_julia]
