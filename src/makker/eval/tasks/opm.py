"""OPM suite: a simulator that is a program, brought by a plugin.

The sample's folder lists the OPM Flow plugin, whose skills say how to run a
deck and read what Flow writes. The sample hands
over a small water-flood deck and asks for two numbers from its results::

    uv run makker eval opm

It needs OPM Flow on the machine: ``flow`` on ``PATH``, or its path in
``OPM_FLOW``. The agent installs the Python package that reads the results.
"""

from __future__ import annotations

from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import Sample

from makker.eval.scorers import numeric_close, used_any_tool
from makker.eval.solver import load_eval_credentials, makker_solver

load_eval_credentials()

# A deck of our own: oil and water in a 10 x 10 x 3 box, a water injector in one
# corner, a producer in the opposite one, two years.
_DECK = Path(__file__).parent / "_corpus" / "FLOOD.DATA"


@task
def opm() -> Task:
    # The goldens are from a trusted run of this deck in Flow 2027.04: the oil
    # produced is close to the water injected until the water breaks through,
    # late in the run, so the water cut is the value that shows the run was read
    # at its end. The tolerances absorb the solver's and a version's noise.
    sample = Sample(
        id="opm1-water-flood",
        input=(
            "Run the deck `FLOOD.DATA` in OPM Flow. Report the field's total oil "
            "production at the end of the run, in Sm3, and its water cut at the end."
        ),
        metadata={
            "plugins": ["opm"],
            "fixtures": {"FLOOD.DATA": _DECK.read_text(encoding="utf-8")},
            "answer": {
                "oil_total": "the field's total oil production at the end, in Sm3",
                "water_cut": "the field's water cut at the end, as a fraction",
            },
            "expected": "total oil production about 206 000 Sm3, water cut about 0.11",
        },
    )
    return Task(
        dataset=[sample],
        solver=makker_solver(),
        scorer=[
            numeric_close(206_043, 4_000, key="oil_total"),
            numeric_close(0.109, 0.03, key="water_cut"),
            used_any_tool(["run_python", "run_julia"]),
        ],
        time_limit=1800,
        token_limit=1_000_000,
        message_limit=80,
    )
