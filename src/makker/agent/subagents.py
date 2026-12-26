"""The subagents a session's agent can hand tasks to, with deepagents' ``task`` tool.

A subagent works on one task in a conversation of its own and answers with one
report. Every session has the ``general-purpose`` one, with the agent's own
tools, prompt and skills; plugins may add theirs (``Plugin.subagents``). It runs
within the turn, several at once when the agent asks for them in one reply, and
a call of theirs that needs approval pauses the turn as the agent's own does.
What each one does is recorded with the ``task`` call it is for
(``SubagentRecorder``), which is where the front ends and transcripts read it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

GENERAL_PURPOSE = "general-purpose"

# The agent's alone: what changes the session under everyone working in it, the
# live figures, which are open in the session's own Julia, and what is saved of
# the user, whom a subagent never hears from.
MAIN_AGENT_ONLY = frozenset(
    {
        "add_plugin",
        "remove_plugin",
        "plot_julia",
        "recapture_julia_plot",
        "close_julia_plots",
        "remember",
    }
)

# In place of deepagents' text, which asks for a subagent on any larger task.
TASK_DESCRIPTION = (
    "Hand a task to a subagent, which works on it alone and returns one report. Use it "
    "when the user asks for a subagent, when a task takes much reading or many steps to "
    "arrive at a short answer, and for independent tasks that can go on at the same time "
    "(one call for each, in one reply). Do the rest yourself: a subagent starts from "
    "nothing."
    "\n\n`description` is the whole of what the subagent is told: it sees neither the "
    "user's message nor this conversation or the memory. Write there all that it needs: "
    "what to do, the paths, names, units and decisions it depends on, and exactly what to "
    "report back. Its first line names the task in a few words, which the user sees while "
    "the subagent works, and the instructions follow from the second line on. The subagent "
    "works in the same folder as you, but its Julia and Python sessions are its own: it has "
    "none of your variables, you get none of its, and several can run code at once. Pass "
    "data on in files. The user does not see its report: tell them what it found."
    "\n\nSubagents:\n{available_agents}"
)

_GENERAL_PURPOSE_DESCRIPTION = (
    "Has your tools and skills, for any task. Its figures are still pictures."
)


def session_subagents(
    declared: Sequence[dict[str, Any]],
    *,
    tools: Sequence[Any],
    prompt: str,
    skills: Any,
    middleware: Callable[[bool], list[Any]],
) -> list[dict[str, Any]]:
    """The subagents of a session: the general-purpose one, then those plugins declare.

    ``tools`` are the agent's, which a subagent has unless it declares its own,
    less the ones kept for the agent. ``prompt`` and ``skills`` (a middleware) are the
    general-purpose one's. ``middleware`` makes what each runs with; it is told whether
    the subagent runs on the session's model, which some of it is sized for. A
    plugin's ``general-purpose`` takes the place of this one, and a compiled
    subagent is used as it is.
    """
    for spec in declared:
        # deepagents gives a fork the agent's own middleware, so its work would be
        # recorded as the agent's.
        if spec.get("mode") == "fork" and "runnable" not in spec:
            raise ValueError(
                f"The subagent {spec['name']!r} has mode 'fork', which Makker does not "
                "support. Leave `mode` out, and say in the task what it needs to know."
            )
    shared = [tool for tool in tools if tool.name not in MAIN_AGENT_ONLY]
    specs = list(declared)
    if not any(spec["name"] == GENERAL_PURPOSE for spec in specs):
        general = {
            "name": GENERAL_PURPOSE,
            "description": _GENERAL_PURPOSE_DESCRIPTION,
            "system_prompt": prompt,
            "middleware": [skills],
        }
        specs.insert(0, general)
    return [
        spec
        if "runnable" in spec or "graph_id" in spec
        else {
            "tools": shared,
            **spec,
            "middleware": [*spec.get("middleware", ()), *middleware("model" not in spec)],
        }
        for spec in specs
    ]
