"""General suite: a session without plugins.

The agent has a Python REPL and a Julia REPL and no plugin's skills. One
sample works in each, on a file in the folder, so the suite shows that such a
session computes at all before a plugin's own suite asks more of it. A third
needs a simulator, whose plugin the agent has to add::

    uv run makker eval general

The Julia sample makes the project's Julia environment first (``needs_env``),
which takes minutes the first time on a machine, as adding the plugin does.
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


@task
def general_add_plugin() -> Task:
    # Golden: the mean of the cells' final pressures in a direct run of this case on
    # JutulDarcy 0.4.2, the same to six digits with shorter steps and a tighter solve.
    sample = Sample(
        id="g2-add-a-plugin",
        input=(
            "Simulate this waterflood with JutulDarcy and report the average reservoir "
            "pressure at the end, in bar.\n"
            "- Grid: 8 x 8 x 2 cells over 800 x 800 x 20 m, porosity 0.25, permeability "
            "500 millidarcy.\n"
            "- Wells: a vertical injector through both layers at (1, 1), a vertical "
            "producer through both at (8, 8).\n"
            "- Fluids: immiscible water and oil, reference densities 1000 and 850 kg/m3, "
            "otherwise JutulDarcy's defaults.\n"
            "- Start: 180 bar, all oil.\n"
            "- Schedule: 10 steps of 73 days. Water is injected at a constant total rate, "
            "0.3 pore volumes over the whole schedule; the producer holds 120 bar at the "
            "bottom of the well."
        ),
        metadata={"answer": {"pressure": "the final average reservoir pressure, in bar"}},
    )
    return Task(
        dataset=[sample],
        solver=makker_solver(plugins=[]),
        scorer=[
            numeric_close(154.467, 1.5, key="pressure"),
            used_tools(["add_plugin", "run_julia"]),
            no_interpreters_via_execute(_NO_SHELL),
        ],
        time_limit=2400,
        token_limit=3_000_000,
        message_limit=80,
    )


TASKS = [general, general_julia, general_add_plugin]
