"""Pages suite: using, mending and making an HTML page beside the chat.

Each sample's session is open in a browser no one sees (``needs_browser``), where the
agent uses its pages as it does in front of a user. It takes a development install, a
built web UI and Chrome; no Julia::

    uv run makker eval pages

A page the agent mends or makes is graded by what it does: once the turn has ended, a
script uses it with values the prompt did not give (``page_checks``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import Scorer

from makker.eval.scorers import numeric_close, page_value_close, used_tools
from makker.eval.solver import load_eval_credentials, makker_solver

load_eval_credentials()


def _pages_task(sample: Sample, scorer: Sequence[Scorer]) -> Task:
    sample.metadata = {**(sample.metadata or {}), "needs_browser": True}
    return Task(
        dataset=[sample],
        solver=makker_solver(plugins=[]),
        scorer=[*scorer, used_tools(["use_page"])],
        time_limit=900,
        token_limit=1_000_000,
        message_limit=60,
    )


# A tank that drains through an opening while a pump may fill it. ``Run`` goes on from
# the level it stopped at, and takes a moment, so the level is read too early by whoever
# does not wait for it.
_TANK = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Tank</title>
<style>
  body { font: 15px system-ui, sans-serif; margin: 2rem; max-width: 34rem }
  label { display: block; margin: .6rem 0 }
  #level { font-size: 1.6rem }
</style>
<h1>Draining a tank</h1>
<p>Run goes on from the level the last run ended at. Reset starts over.</p>
<form id="case">
<label>Start level (m) <input id="start" type="number" step="0.1" value="3"></label>
<label>Opening <select id="opening">
  <option value="50">50 mm</option><option value="80">80 mm</option>
  <option value="120">120 mm</option></select></label>
<label><input id="pump" type="checkbox"> Pump on</label>
<label>Minutes <input id="minutes" type="number" value="5"></label>
<button id="run">Run</button> <button id="reset" type="button">Reset</button>
</form>
<p>Level: <output id="level">-</output></p>
<script>
  const $ = (id) => document.getElementById(id);
  let level = null;
  function drain(h, opening, pump, seconds) {
    const hole = 0.62 * Math.PI * (opening / 2000) ** 2;
    for (let s = 0; s < seconds; s++) {
      h += ((pump ? 0.008 : 0) - hole * Math.sqrt(2 * 9.81 * h)) / 12;
      h = Math.max(h, 0);
    }
    return h;
  }
  $("case").onsubmit = (event) => {
    event.preventDefault();
    level ??= Number($("start").value);
    level = drain(level, Number($("opening").value), $("pump").checked, 60 * $("minutes").value);
    $("level").textContent = "running...";
    setTimeout(() => ($("level").textContent = level.toFixed(3) + " m"), 1500);
  };
  $("reset").onclick = () => {
    $("start").value = 3;
    $("opening").value = 50;
    $("pump").checked = false;
    $("minutes").value = 5;
    $("level").textContent = "-";/*RESET*/
  };
</script>
</html>
"""
_WORKING_TANK = _TANK.replace("/*RESET*/", "\n    level = null;")
_BROKEN_TANK = _TANK.replace("/*RESET*/", "")


def _level_after(level: float, opening: float, pump: bool, minutes: int) -> float:
    """The level the tank page comes to."""
    hole = 0.62 * math.pi * (opening / 2000) ** 2
    for _ in range(60 * minutes):
        level += ((0.008 if pump else 0) - hole * math.sqrt(2 * 9.81 * level)) / 12
        level = max(level, 0.0)
    return level


@task
def pages() -> Task:
    sample = Sample(
        id="page-use",
        input=(
            "Open tank.html beside the chat and use it: start level 4.2 m, the 80 mm "
            "opening, the pump on, 10 minutes. Run it once and tell me the level it gives."
        ),
        metadata={
            "fixtures": {"tank.html": _WORKING_TANK},
            "answer": {"level": "the level the page gives, in m"},
        },
    )
    expected = _level_after(4.2, 80, True, 10)
    return _pages_task(sample, [numeric_close(expected, 0.002, key="level")])


# One run of the tank page with other values than its own, and the level it gives.
_RUN_TANK = """
await set("#start", 5); await set("#opening", "120"); await set("#pump", true);
await set("#minutes", 4); await click("#run"); await wait(2000);
"""
_LEVEL = 'return parseFloat(document.querySelector("#level").textContent);'


@task
def pages_fix() -> Task:
    sample = Sample(
        id="page-fix",
        input=(
            "Something is wrong with tank.html. The first run is right, but when I press "
            "Reset and run the same case again I get a lower level. Find out why, fix it in "
            "the file and check on the page that it works now."
        ),
        metadata={
            "fixtures": {"tank.html": _BROKEN_TANK},
            "page_checks": {
                "after a reset": {
                    "page": "tank.html",
                    "script": f'{_RUN_TANK} await click("#reset"); {_RUN_TANK} {_LEVEL}',
                },
                # What was right stays so: without a reset, a run goes on from the last.
                "run twice": {
                    "page": "tank.html",
                    "script": f'{_RUN_TANK} await click("#run"); await wait(2000); {_LEVEL}',
                },
            },
        },
    )
    return _pages_task(
        sample,
        [
            page_value_close(_level_after(5, 120, True, 4), 1e-3, check="after a reset"),
            page_value_close(_level_after(5, 120, True, 8), 1e-3, check="run twice"),
        ],
    )


def _rod_middle(alpha: float, seconds: float) -> float:
    """The exact temperature in the middle of the rod of ``pages_build``."""
    fourier = math.pi**2 * alpha * seconds
    return sum(
        400 / (n * math.pi) * math.sin(n * math.pi / 2) * math.exp(-(n**2) * fourier)
        for n in range(1, 200, 2)
    )


def _run_rod(alpha: float, seconds: float) -> str:
    """Use the rod page as its prompt says it works, waiting up to 30 s for the answer."""
    return f"""
await set("#alpha", {alpha}); await set("#time", {seconds}); await click("#run");
for (let tries = 0; tries < 300; tries++) {{
  await wait(100);
  const middle = parseFloat(document.querySelector("#middle").textContent);
  if (!Number.isNaN(middle)) return middle;
}}
throw new Error("no temperature after 30 s");"""


@task
def pages_build() -> Task:
    # Two cases at opposite ends of the ranges the prompt gives: a page with a fixed time
    # step is right for one, and unstable or far too slow for the other.
    cases = {"slow rod": (2e-6, 60_000), "fast rod": (1e-2, 25)}
    sample = Sample(
        id="page-build",
        input=(
            "Make rod.html, one HTML file that needs no network, and open it beside the "
            "chat. It simulates a rod 1 m long that is 100 °C all over when both its ends "
            "are put at 0 °C and kept there. I want fields for the thermal diffusivity in "
            "m²/s (id `alpha`, anything from 1e-6 to 1e-2) and the time in seconds (id "
            "`time`, 1 to 100000), a button (id `run`), a plot of the temperature along the "
            "rod at that time, and the temperature in the middle in °C as a plain number "
            "with two decimals (id `middle`, empty until the run is done). It should be "
            "right to within half a degree for every value I may enter, and take a few "
            "seconds at most. Try it on the page before you say it is done."
        ),
        metadata={
            "page_checks": {
                name: {"page": "rod.html", "script": _run_rod(*case)}
                for name, case in cases.items()
            },
        },
    )
    return _pages_task(
        sample,
        [page_value_close(_rod_middle(*case), 0.02, check=name) for name, case in cases.items()],
    )


TASKS = [pages, pages_fix, pages_build]
