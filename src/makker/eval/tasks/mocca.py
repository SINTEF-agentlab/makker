"""Mocca suite: CO2-capture workflows against the real environment.

These instantiate the Mocca workspace environment (``needs_env``), so the
first run on a cold depot takes minutes. The goldens were measured directly,
without an agent, with Mocca 0.2.0 on Jutul 0.5.12 (2026-12-14).
"""

from __future__ import annotations

from inspect_ai import Task, task
from inspect_ai.dataset import Sample

from makker.eval.scorers import (
    no_interpreters_via_execute,
    no_repeated_identical_calls,
    numeric_close,
    used_tools,
)
from makker.eval.solver import load_eval_credentials, makker_solver

load_eval_credentials()


@task
def mocca() -> Task:
    # Recall-and-run: the four-step VSA run to cyclic steady state, graded on the
    # stream-integrated performance. Golden: purity 0.7955, recovery 0.3665,
    # 141.0 kWh/t, from the library process and the constructor alike. Every
    # steady-state method lands inside the tolerances (Anderson within 1e-5, the
    # mass-balance stop at 0.7944 / 0.3677 / 141.6); a fixed number of cycles does
    # not (three give 0.36 / 0.18 / 460).
    sample = Sample(
        id="mc1-vsa-steady-state",
        input=(
            "Using Mocca, run the four-step VSA process of Haghpanah et al. (2013) "
            "that comes with the package, with its default settings, to cyclic "
            "steady state. Report the CO2 purity and recovery, as fractions, and "
            "the specific energy in kWh per tonne of CO2."
        ),
        metadata={
            "skills": ["mocca-overview"],
            "answer": {
                "purity": "the CO2 purity at cyclic steady state, as a fraction",
                "recovery": "the CO2 recovery at cyclic steady state, as a fraction",
                "specific_energy": "the specific energy, in kWh per tonne of CO2",
            },
            "needs_env": True,
            "expected": "purity 0.7955, recovery 0.3665, specific energy 141.0 kWh/t",
        },
    )
    return Task(
        dataset=[sample],
        solver=makker_solver(plugins=["mocca"]),
        scorer=[
            numeric_close(0.7955, 0.005, key="purity"),
            numeric_close(0.3665, 0.005, key="recovery"),
            numeric_close(141.0, 2.0, key="specific_energy"),
            used_tools(["run_julia"]),
            no_interpreters_via_execute(),
        ],
        time_limit=2400,
        token_limit=2_000_000,
        message_limit=80,
    )


@task
def mocca_breakthrough() -> Task:
    # Read a history from the states: the breakthrough of Mocca's example
    # (adiabatic, 200 cells, its time-step targets). Golden: half the feed CO2
    # leaves the top at 524.5 s, 0.1483 at 5000 s. 100 cells (525 s) or a column
    # wall (533 s) pass; Mocca's default time steps take the 5000 s step in six
    # and put the front at 1070 s, as does an isothermal column. The product
    # valve's outlet port is the boundary, so reading it gives no CO2 at all.
    sample = Sample(
        id="mc2-breakthrough-front",
        input=(
            "Using Mocca, run the direct column breakthrough of Haghpanah et al. "
            "(2013) for 5000 s with an adiabatic column, as Mocca's breakthrough "
            "example sets it up. Report the time at which the CO2 mole fraction "
            "leaving the top of the column first reaches half of its feed value, "
            "in seconds, and the CO2 mole fraction leaving the top at the end."
        ),
        metadata={
            "skills": ["mocca-overview"],
            "answer": {
                "half_time": "when CO2 leaving the top first reaches half its feed fraction, in s",
                "final_fraction": "the CO2 mole fraction leaving the top at 5000 s",
            },
            "needs_env": True,
            "expected": "half the feed fraction at about 524 s, 0.1483 at the end",
        },
    )
    return Task(
        dataset=[sample],
        solver=makker_solver(plugins=["mocca"]),
        scorer=[
            numeric_close(524.5, 15.0, key="half_time"),
            numeric_close(0.1483, 0.002, key="final_fraction"),
            used_tools(["run_julia"]),
            no_interpreters_via_execute(),
        ],
        time_limit=2400,
        token_limit=2_000_000,
        message_limit=80,
    )


@task
def mocca_gas_transport() -> Task:
    # Compose-and-compare with a property model new in Mocca 0.2: the same
    # process at cyclic steady state with constant gas properties and with
    # Chapman-Enskog transport. Golden recoveries 0.3665 and 0.3496, three
    # tolerances apart.
    sample = Sample(
        id="mc3-chapman-enskog-recovery",
        input=(
            "Using Mocca, run four_stage_vsa_process to cyclic steady state twice: "
            "with its default constant gas properties, and with Chapman-Enskog "
            "transport properties. Report the CO2 recovery of each as a fraction, "
            "constant properties first."
        ),
        metadata={
            "skills": ["mocca-overview"],
            "answer": {
                "recovery_constant": "the CO2 recovery with constant gas properties, as a fraction",
                "recovery_chapman_enskog": "the CO2 recovery with Chapman-Enskog transport",
            },
            "needs_env": True,
            "expected": "recovery 0.3665 with constant properties, 0.3496 with Chapman-Enskog",
        },
    )
    return Task(
        dataset=[sample],
        solver=makker_solver(plugins=["mocca"]),
        scorer=[
            numeric_close(0.3665, 0.005, key="recovery_constant"),
            numeric_close(0.3496, 0.005, key="recovery_chapman_enskog"),
            used_tools(["run_julia"]),
            no_interpreters_via_execute(),
            no_repeated_identical_calls(),
        ],
        time_limit=2400,
        token_limit=2_000_000,
        message_limit=80,
    )


TASKS = [mocca, mocca_breakthrough, mocca_gas_transport]
