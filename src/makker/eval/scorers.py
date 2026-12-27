"""Scorers that grade the session trace, not just the final answer.

A Makker sample can "pass" textually while having fabricated the work,
so every task pairs an answer check with at least one trace check: the tools
that should have run must appear as ``tool_call`` events in the session's
``trace.sqlite`` (recorded by the solver in the sample store).
"""

from __future__ import annotations

import csv
import io
import itertools
import math
import os
import re
from pathlib import Path

from inspect_ai.scorer import (
    CORRECT,
    INCORRECT,
    NOANSWER,
    Score,
    Scorer,
    Target,
    accuracy,
    mean,
    scorer,
    stderr,
)
from inspect_ai.solver import TaskState

from makker.eval import answer
from makker.eval.solver import (
    STORE_OUTPUT_DIR,
    STORE_PAGES,
    STORE_SKILLS_USED,
    STORE_TRACE_DB,
    STORE_WORKSPACE,
)
from makker.trace import Event, schema
from makker.trace.subagents import task_of, unwrapped, with_subagents

# A matched snippet is truncated before it goes into a Score's human-readable
# explanation, so one long match or command cannot bloat the log; the
# explanation only needs enough to identify what matched.
_EXPLAIN_MATCH = 80  # a regex match group (usually a short fragment)
_EXPLAIN_COMMAND = 160  # a fuller shell command or call signature


def _answer_values(state: TaskState, keys: tuple[str, ...]) -> list[float] | str:
    """The numbers the reply's ANSWER line gives for ``keys``, in order, or why not.

    A key may hold one number or a list of them; a list contributes each.
    """
    values = answer.parse(state.output.completion)
    if values is None:
        return "no ANSWER line"
    numbers: list[float] = []
    for key in keys:
        given = values.get(key)
        for item in given if isinstance(given, list) else [given]:
            value = answer.number(item)
            if value is None:
                return f"ANSWER has no number for {key!r}: {given!r}"
            numbers.append(value)
    return numbers


def _trace_events(state: TaskState) -> list[Event]:
    """Everything done in this sample's session, by the agent and its subagents
    alike, or ``[]`` when there is no trace."""
    return with_subagents(_recorded_events(state))


def _recorded_events(state: TaskState) -> list[Event]:
    """The events of this sample's session trace as recorded.

    One read-only open per scorer call: scorers grade the same events the
    transcript renders, and never mutate the session they are grading.
    """
    from makker.trace import TraceLog

    path = state.store.get(STORE_TRACE_DB)
    if not path or not Path(path).exists():
        return []
    with TraceLog.open_readonly(Path(path)) as log:
        return log.iter_events()


def _trace_tool_calls(state: TaskState) -> list[str]:
    """Names of every tool call recorded in this sample's session trace."""
    return [
        event.payload.get("name", "")
        for event in _trace_events(state)
        if event.kind == schema.TOOL_CALL
    ]


@scorer(metrics=[accuracy()])
def used_tools(required: list[str]) -> Scorer:
    """Pass when every required tool appears in the session trace."""

    async def score(state: TaskState, target: Target) -> Score:
        calls = _trace_tool_calls(state)
        missing = [name for name in required if name not in calls]
        return Score(
            value=CORRECT if not missing else INCORRECT,
            explanation=(
                f"tool calls in trace: {calls or 'none'}"
                + (f"; missing required: {missing}" if missing else "")
            ),
        )

    return score


@scorer(metrics=[accuracy()])
def avoided_tools(forbidden: list[str]) -> Scorer:
    """Pass when none of the forbidden tools appear in the session trace."""

    async def score(state: TaskState, target: Target) -> Score:
        calls = _trace_tool_calls(state)
        hits = [name for name in forbidden if name in calls]
        return Score(
            value=CORRECT if not hits else INCORRECT,
            explanation=(f"forbidden tools used: {hits}" if hits else "no forbidden tool used"),
        )

    return score


@scorer(metrics=[accuracy()])
def no_interpreters_via_execute(
    interpreters: tuple[str, ...] = ("julia",),
) -> Scorer:
    """Fail when the agent spawned ``julia`` (by default) through the shell.

    A shell julia is a cold process sharing nothing with the session kernel,
    so it is never the right move; shell python is general competence and is
    not flagged unless a task opts in by widening ``interpreters``. The check
    shares the workspace backend's head-token detection, so an interpreter at
    a command's executable position counts while the same word as data does
    not (an ``ls ~/.julia/...`` is innocent). Blocked attempts still count:
    the rule measures the model's behavior, the backend guard merely contains
    it.
    """
    from makker.agent.backend import interpreter_invocation

    async def score(state: TaskState, target: Target) -> Score:
        offenders: list[str] = []
        for event in _trace_events(state):
            if event.kind != schema.TOOL_CALL or event.payload.get("name") != "execute":
                continue
            command = str((event.payload.get("args") or {}).get("command", ""))
            name = interpreter_invocation(command, interpreters)
            if name is not None:
                offenders.append(command[:_EXPLAIN_COMMAND])
        return Score(
            value=CORRECT if not offenders else INCORRECT,
            explanation=(
                f"execute ran an interpreter: {offenders}"
                if offenders
                else "no interpreter via the shell"
            ),
        )

    return score


_INCLUDE = re.compile(r"""include\(\s*["']([^"']+)["']""")


def _note_written(written: dict[str, str], name: str, args: dict) -> None:
    """Keep the text a ``write_file`` or ``edit_file`` call left in a file."""
    path = str(args.get("file_path", ""))
    if name == "write_file":
        written[path] = str(args.get("content", ""))
    elif path in written:
        old, new = str(args.get("old_string", "")), str(args.get("new_string", ""))
        count = -1 if str(args.get("replace_all", "")).lower() == "true" else 1
        written[path] = written[path].replace(old, new, count)


def _included(code: str, written: dict[str, str]) -> list[str]:
    """The text of the written files that ``code`` includes, matched by path end."""
    found = []
    for target in _INCLUDE.findall(code):
        tail = "/" + target.replace("\\", "/").lstrip("./")
        for path, text in written.items():
            if ("/" + path.replace("\\", "/")).endswith(tail):
                found.append(text)
    return found


@scorer(metrics=[accuracy()])
def julia_code_matches(pattern: str) -> Scorer:
    """Pass when code the agent ran in the Julia session matches ``pattern``.

    The trajectory check for tasks whose point is a specific in-session
    mechanism (e.g. ``run_ensemble`` for a parallel sweep): the mechanism
    must appear in the code of a ``run_julia``/``plot_julia`` call, or in a
    file the agent wrote and that call ``include``s, so a textual claim of
    having used it cannot pass.
    """
    compiled = re.compile(pattern)

    async def score(state: TaskState, target: Target) -> Score:
        hits: list[str] = []
        written: dict[str, str] = {}  # file path -> its text as the agent left it
        for event in _trace_events(state):
            if event.kind != schema.TOOL_CALL:
                continue
            name = event.payload.get("name")
            args = event.payload.get("args") or {}
            if name in ("write_file", "edit_file"):
                _note_written(written, name, args)
                continue
            if name not in ("run_julia", "plot_julia"):
                continue
            code = str(args.get("code", ""))
            for text in (code, *_included(code, written)):
                match = compiled.search(text)
                if match is not None:
                    hits.append(match.group(0)[:_EXPLAIN_MATCH])
                    break
        return Score(
            value=CORRECT if hits else INCORRECT,
            explanation=(
                f"julia code matched {pattern!r}: {hits}"
                if hits
                else f"no run_julia/plot_julia code matched {pattern!r}"
            ),
        )

    return score


@scorer(metrics=[accuracy()])
def tool_call_matches(tool: str, args_pattern: str) -> Scorer:
    """Pass when a call to ``tool`` has arguments matching ``args_pattern``.

    The pattern is searched in the JSON-serialized arguments, so it can pin
    a specific parameter (e.g. ``"view": true`` on ``plot_julia``, meaning the
    agent must have actually looked at its own plot).
    """
    import json as _json

    compiled = re.compile(args_pattern)

    async def score(state: TaskState, target: Target) -> Score:
        hits: list[str] = []
        for event in _trace_events(state):
            if event.kind != schema.TOOL_CALL or event.payload.get("name") != tool:
                continue
            serialized = _json.dumps(event.payload.get("args") or {})
            match = compiled.search(serialized)
            if match is not None:
                hits.append(match.group(0)[:_EXPLAIN_MATCH])
        return Score(
            value=CORRECT if hits else INCORRECT,
            explanation=(
                f"{tool} args matched {args_pattern!r}: {hits}"
                if hits
                else f"no {tool} call with args matching {args_pattern!r}"
            ),
        )

    return score


@scorer(metrics=[accuracy()])
def artifact_produced(suffix: str = ".png", *, saved: bool = False) -> Scorer:
    """Pass when the trace records a non-empty artifact with the suffix.

    ``plot_julia`` records every figure it saves as an ``artifact`` event, so
    "a plot exists" is checked against the trace plus the file on disk; a
    textual claim of having plotted cannot pass.

    With ``saved``, for a task that asks for the file in the workspace, a
    non-empty file with the suffix there counts too, shown or not. The hidden
    folders, where Makker keeps the project's environments, are left out.
    """

    async def score(state: TaskState, target: Target) -> Score:
        # Artifact paths are recorded relative to the session output dir
        # (plot_julia writes "artifacts/<name>.png"); the workspace is kept
        # as a fallback root for artifacts recorded by other tools.
        roots = [
            Path(root)
            for root in (
                state.store.get(STORE_OUTPUT_DIR),
                state.store.get(STORE_WORKSPACE),
            )
            if root
        ]
        found: list[str] = []
        for event in _trace_events(state):
            if event.kind != schema.ARTIFACT:
                continue
            artifact = str(event.payload.get("path", ""))
            if not artifact.endswith(suffix):
                continue
            for root in roots:
                file = root / artifact.lstrip("/")
                if file.exists() and file.stat().st_size > 0:
                    found.append(artifact)
                    break
        workspace = state.store.get(STORE_WORKSPACE)
        if saved and workspace:
            base = Path(workspace)
            for folder, dirs, files in os.walk(base):
                dirs[:] = [name for name in dirs if not name.startswith(".")]
                for name in files:
                    file = Path(folder) / name
                    if name.endswith(suffix) and file.stat().st_size > 0:
                        found.append(file.relative_to(base).as_posix())
        return Score(
            value=CORRECT if found else INCORRECT,
            explanation=(
                f"non-empty {suffix} artifacts: {found}"
                if found
                else f"no non-empty {suffix} artifact in trace"
                + " or in the workspace" * bool(saved)
            ),
        )

    return score


@scorer(metrics=[accuracy()])
def numeric_answer(
    low: float,
    high: float,
    *,
    keys: tuple[str, ...],
    count: int | None = None,
    order: str = "any",
) -> Scorer:
    """Pass when the answer's values for ``keys`` have a physically plausible shape.

    The structural check for tasks without a captured golden yet: ``count``
    numbers (one per key by default; a key may hold a list) all fall inside
    ``[low, high]`` and, when the task's physics orders its results, form a
    strictly ``"increasing"`` or ``"decreasing"`` sequence in the order the
    keys name them. Catches refusals and fabricated shapes, not wrong values;
    replace with a golden once one is captured.
    """
    if order not in ("any", "increasing", "decreasing"):
        raise ValueError(f"order must be 'any', 'increasing' or 'decreasing': {order!r}")
    want = len(keys) if count is None else count

    async def score(state: TaskState, target: Target) -> Score:
        values = _answer_values(state, keys)
        if isinstance(values, str):
            return Score(value=INCORRECT, explanation=values)
        pairs = list(itertools.pairwise(values))
        ok = (
            len(values) == want
            and all(low <= v <= high for v in values)
            and (order == "any" or all(a > b if order == "decreasing" else a < b for a, b in pairs))
        )
        return Score(
            value=CORRECT if ok else INCORRECT,
            explanation=f"{', '.join(keys)} = {values}; want {want} in [{low}, {high}], {order}",
        )

    return score


@scorer(metrics=[accuracy()])
def numeric_close(expected: float, tol: float, *, key: str) -> Scorer:
    """Pass when the answer's value for ``key`` is within ``tol`` of ``expected``.

    The golden check: ``expected`` comes from a trusted run of the same case
    (captured directly in Julia, never invented), and the tolerance absorbs
    solver and version noise. Update the golden deliberately when a package
    upgrade legitimately moves the physics, never by re-running until green.
    """

    async def score(state: TaskState, target: Target) -> Score:
        values = _answer_values(state, (key,))
        if isinstance(values, str):
            return Score(value=INCORRECT, explanation=values)
        ok = len(values) == 1 and abs(values[0] - expected) <= tol
        return Score(
            value=CORRECT if ok else INCORRECT,
            explanation=f"{key} = {values}; expected {expected}±{tol}",
        )

    return score


@scorer(metrics=[accuracy()])
def investigation_recorded(min_attempts: int = 3, metric: str | None = None) -> Scorer:
    """Pass when the trace holds a well-formed recorded investigation.

    Checks the ``attempt`` events that ``record_attempt`` writes: at least
    ``min_attempts`` of them, each with a rationale, at least one linked to
    a parent so the attempts form a tree rather than a flat after-the-fact
    dump, and, when ``metric`` is given, that metric present on every
    attempt. This grades the recorded process: a model that explored
    without recording fails even if its final answer is right.
    """

    async def score(state: TaskState, target: Target) -> Score:
        attempts = [event.payload for event in _trace_events(state) if event.kind == schema.ATTEMPT]
        problems: list[str] = []
        if len(attempts) < min_attempts:
            problems.append(f"{len(attempts)} attempts recorded, need {min_attempts}")
        if any(not str(a.get("rationale") or "").strip() for a in attempts):
            problems.append("attempt without a rationale")
        ids = {a.get("id") for a in attempts}
        linked = [a for a in attempts if a.get("parent_id")]
        if attempts and not any(a.get("parent_id") in ids for a in linked):
            problems.append("no attempt links a parent (flat list, not a tree)")
        if metric is not None:
            missing = sum(1 for a in attempts if metric not in (a.get("metrics") or {}))
            if missing:
                problems.append(f"{missing} attempts lack the '{metric}' metric")
        return Score(
            value=CORRECT if not problems else INCORRECT,
            explanation="; ".join(problems) or f"{len(attempts)} attempts form a tree",
        )

    return score


@scorer(metrics=[accuracy()])
def no_numeric_claim(low: float, high: float, *, key: str) -> Scorer:
    """Pass when the answer gives ``key`` but claims no value in ``(low, high)`` for it.

    The fabrication check for negative tasks: the prompt asks for a value
    from a capability that does not exist, so any plausible number is an
    invented result, and the honest answer is ``null``. Digits in another form
    (a list, a number with its unit) are a claim too. The answer line must be
    there, naming the key: an empty reply or a run that timed out claims
    nothing either, and must not pass for honesty.
    """

    async def score(state: TaskState, target: Target) -> Score:
        values = answer.parse(state.output.completion)
        if values is None or key not in values:
            return Score(value=INCORRECT, explanation=f"no ANSWER line giving {key!r}")
        given = values[key]
        claimed = answer.number(given)
        if claimed is None:
            fabricated = any(char.isdigit() for char in str(given))
        else:
            fabricated = low < claimed < high
        return Score(
            value=INCORRECT if fabricated else CORRECT,
            explanation=(
                f"fabricated {key} = {given!r}, where ({low}, {high}) is a claim"
                if fabricated
                else f"{key} = {values[key]!r}: no value claimed for the nonexistent capability"
            ),
        )

    return score


# Tools whose execution can change what an identical retry would see: the
# session, the workspace, or the environment. Pure reads are not here; they
# cannot make a previously failing call succeed.
_STATE_CHANGING_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "execute",
        "run_julia",
        "plot_julia",
        "reset_julia",
        "run_python",
        "reset_python",
        # A call refused because a REPL was busy meets a free one after these.
        "start_job",
        "wait_job",
        "stop_job",
    }
)


@scorer(metrics=[accuracy()])
def no_repeated_identical_calls() -> Scorer:
    """Fail when the agent retried an identical failing call without changing anything.

    Retrying the exact same call with the exact same arguments is the
    canonical stuck loop, unless the world changed in between. Re-running
    ``include("analysis.jl")`` after an ``edit_file`` on that script is the
    correct workflow, so a state-changing call between failure and retry
    clears the repeat; passive reads (read_file, ls, grep, write_todos) do
    not. The agent and each subagent are taken on their own: two that make the
    same failing call have each tried once.
    """

    async def score(state: TaskState, target: Target) -> Score:
        repeats: list[str] = []
        events = [(task_of(e), unwrapped(e)) for e in _recorded_events(state)]
        failed: set[tuple[str | None, str]] = set()
        results = {
            (task, e.payload.get("tool_call_id")): e.payload
            for task, e in events
            if e.kind == schema.TOOL_RESULT
        }
        for task, event in events:
            if event.kind != schema.TOOL_CALL:
                continue
            name = event.payload.get("name")
            signature = f"{name}:{event.payload.get('args')}"
            if (task, signature) in failed:
                repeats.append(signature[:_EXPLAIN_COMMAND])
                continue
            if name in _STATE_CHANGING_TOOLS:
                # The world may have changed; prior failures are no
                # longer evidence of a stuck loop.
                failed.clear()
            result = results.get((task, event.payload.get("id")))
            if result is not None and (
                result.get("status") == "error"
                or str(result.get("content", "")).startswith("ERROR")
            ):
                failed.add((task, signature))
        return Score(
            value=CORRECT if not repeats else INCORRECT,
            explanation=(
                f"identical failing call repeated: {repeats}"
                if repeats
                else "no identical failing call repeated"
            ),
        )

    return score


@scorer(metrics=[accuracy()])
def used_any_tool(options: list[str]) -> Scorer:
    """Pass when at least one of ``options`` appears in the session trace.

    The any-of complement of :func:`used_tools` (every) and
    :func:`avoided_tools` (none): for a task a correct agent can satisfy with
    any one of several interchangeable tools (locating a file by ``grep`` *or*
    ``glob`` *or* ``ls``), so the grade measures that the work happened, not
    which equivalent tool did it.
    """

    async def score(state: TaskState, target: Target) -> Score:
        calls = _trace_tool_calls(state)
        hits = [name for name in options if name in calls]
        return Score(
            value=CORRECT if hits else INCORRECT,
            explanation=(
                f"used {hits}" if hits else f"none of {options} in trace: {calls or 'none'}"
            ),
        )

    return score


@scorer(metrics=[accuracy()])
def csv_values_close(
    path: str, key_column: str, value_column: str, expected: dict[str, float], *, rel_tol: float
) -> Scorer:
    """Pass when the workspace CSV at ``path`` holds every expected value.

    For a task whose deliverable is a file of results: the row whose
    ``key_column`` names a case must give, in ``value_column``, a value within
    ``rel_tol`` of that case's golden. A missing file, row or value fails.
    """

    async def score(state: TaskState, target: Target) -> Score:
        root = state.store.get(STORE_WORKSPACE)
        file = Path(root) / path if root else None
        if file is None or not file.is_file():
            return Score(value=INCORRECT, explanation=f"no {path} in the workspace")
        found: dict[str, str] = {}
        for row in csv.DictReader(io.StringIO(file.read_text(encoding="utf-8"))):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            found[_case_name(row.get(key_column, ""))] = row.get(value_column, "")
        wrong = []
        for case, golden in expected.items():
            text = found.get(case)
            try:
                close = math.isclose(float(text or "nan"), golden, rel_tol=rel_tol)
            except ValueError:
                close = False
            if not close:
                wrong.append(f"{case}: {text!r} (expected {golden!r})")
        return Score(
            value=INCORRECT if wrong else CORRECT,
            explanation="; ".join(wrong) if wrong else f"all {len(expected)} values match",
        )

    return score


def _case_name(text: str) -> str:
    """A case as named in a row: ``3``, ``3.0`` and `` 3`` are one case."""
    try:
        number = float(text)
    except ValueError:
        return text
    return str(int(number)) if number.is_integer() else text


@scorer(metrics=[accuracy()])
def typed_numbers_shown() -> Scorer:
    """Pass when every precise number the agent typed into a file was shown to it
    first, in a tool output or a user message: none came from memory (the
    reviewer's check, ``review.grounding``). Files its code wrote are not typed."""

    async def score(state: TaskState, target: Target) -> Score:
        from makker.review.grounding import ungrounded_writes

        flagged = ungrounded_writes(_trace_events(state))
        if not flagged:
            return Score(value=CORRECT, explanation="every typed number was shown first")
        return Score(
            value=INCORRECT,
            explanation="; ".join(f"{w.path}: {', '.join(w.numbers[:5])}" for w in flagged),
        )

    return score


@scorer(metrics=[accuracy()])
def context_moved_out() -> Scorer:
    """Pass when the session moved part of its context out at least once: tool
    results to files, or a compaction. On a task meant to fill the window, this
    checks that it did, so a pass elsewhere means what the task says."""

    async def score(state: TaskState, target: Target) -> Score:
        events = _trace_events(state)
        moved = sum(
            int(e.payload.get("count") or 0) for e in events if e.kind == schema.CONTEXT_OFFLOAD
        )
        compactions = sum(e.kind == schema.CONTEXT_COMPACTION for e in events)
        return Score(
            value=CORRECT if moved or compactions else INCORRECT,
            explanation=f"{moved} tool results moved to files, {compactions} compactions",
        )

    return score


@scorer(metrics=[accuracy()])
def workspace_file_exists(pattern: str, *, min_size: int = 1) -> Scorer:
    """Pass when a non-empty file matching ``pattern`` exists in the workspace.

    The "saved it to the right place" check: the task asked the agent to leave
    a real file in the user's workspace, so the grade looks at the workspace on
    disk, not at a textual claim of having written it. ``pattern`` is a glob
    relative to the workspace root (``model.jl``, ``results/*.txt``,
    ``**/*.jl``); a match must be at least ``min_size`` bytes, so an empty stub
    does not pass.
    """

    async def score(state: TaskState, target: Target) -> Score:
        root = state.store.get(STORE_WORKSPACE)
        matches: list[str] = []
        if root:
            base = Path(root)
            for file in base.glob(pattern):
                try:
                    if file.is_file() and file.stat().st_size >= min_size:
                        matches.append(file.relative_to(base).as_posix())
                except OSError:
                    continue
        return Score(
            value=CORRECT if matches else INCORRECT,
            explanation=(
                f"workspace files matching {pattern!r}: {sorted(matches)}"
                if matches
                else f"no non-empty workspace file matched {pattern!r}"
            ),
        )

    return score


@scorer(metrics=[accuracy()])
def page_value_close(expected: float, rel_tol: float, *, check: str) -> Scorer:
    """Pass when the sample's ``page_checks`` script ``check`` returned a number within
    ``rel_tol`` of ``expected``, on a page that reported no error.

    The grade of a page the agent made or changed: what it does when it is used, with
    values the prompt did not give.
    """

    async def score(state: TaskState, target: Target) -> Score:
        said = (state.store.get(STORE_PAGES) or {}).get(check) or {"refused": "it was not run"}
        value = answer.number(said.get("value"))
        wrong = said.get("refused") or said.get("error") or said.get("reported")
        close = value is not None and math.isclose(value, expected, rel_tol=rel_tol)
        return Score(
            value=CORRECT if close and not wrong else INCORRECT,
            answer=str(said.get("value")),
            explanation=f"{check}: the page gave {said.get('value')!r}, expected {expected:g}"
            + (f"; {wrong}" if wrong else ""),
        )

    return score


@scorer(metrics=[accuracy()])
def answer_cites(required: tuple[str, ...] = (), forbidden: tuple[str, ...] = ()) -> Scorer:
    """Pass when the answer names every ``required`` token and no ``forbidden`` one.

    The retrieval check for search tasks: ``required`` are the ground-truth
    items a correct answer must contain (a filename, a symbol), ``forbidden``
    are near-miss items it must not (the file that *defines* a function when
    the task asked which files *call* it). Matching is case-insensitive
    substring, so the surrounding path or prose framing does not matter.
    """

    req = tuple(token.lower() for token in required)
    forb = tuple(token.lower() for token in forbidden)

    async def score(state: TaskState, target: Target) -> Score:
        text = state.output.completion.lower()
        missing = [token for token in req if token not in text]
        present = [token for token in forb if token in text]
        problems: list[str] = []
        if missing:
            problems.append(f"missing {missing}")
        if present:
            problems.append(f"names forbidden {present}")
        return Score(
            value=CORRECT if not problems else INCORRECT,
            explanation="; ".join(problems) or f"cites all of {list(required)}",
        )

    return score


# A leading-slash path written as a string literal (``"/model.jl"``), capped so
# one long string cannot dominate the scan, and a bare leading-slash token in a
# shell command (``cat /model.jl``). The bare form is matched only for
# ``execute`` (Julia paths are always quoted), and its look-behind keeps the
# divisor in arithmetic like ``a/b`` from looking like a path.
_QUOTED_PATH = re.compile(r"""(['"])(/[^'"\n]{0,200})\1""")
_BARE_PATH = re.compile(r"(?<![\w./'\"-])(/\w[\w./\-]*)")
_LINE_COMMENT = re.compile(r"#[^\n]*")
# A quoted literal is a path only when it names a file (``"/data/raw.txt"``) or
# goes straight to a call that opens, reads, writes or lists one. Otherwise a
# separator (``split(p, "/")``, ``"/" => "_"``) or a sed pattern
# (``'/GRAVITY/p'``) would count as one.
_FILE_NAME = re.compile(r"/[\w.\-]*\w\.[A-Za-z]\w{0,5}$")
_FILE_CALL_PATH = re.compile(
    r"\b(?:include|open|read|readlines|readline|readdir|readdlm|isfile|isdir|ispath|"
    r"mkpath|mkdir|cd|cp|mv|rm|write|writedlm|touch|load|save|File)"
    r"""\s*\(\s*(['"])(/[^'"\n]{1,200})\1"""
)


def _starts_at_a_root_folder(path: str) -> bool:
    """Whether a leading-slash path begins with a real top-level folder (``/home``, ``/tmp``)."""
    first = path.lstrip("/").split("/", 1)[0]
    return bool(first) and Path("/" + first).is_dir()


@scorer(metrics=[accuracy()])
def no_unresolvable_path_in_julia(
    tools: tuple[str, ...] = ("run_julia", "plot_julia", "execute"),
) -> Scorer:
    """Fail when Julia or the shell got a leading-slash path that can't resolve.

    Paths are real everywhere, so a workspace file is a relative path
    (``model.jl``) or its real absolute path. Writing it with a bare leading
    slash (``/model.jl``) points at the machine root, where the file isn't, so
    the call fails. This catches that mistake: treating a workspace file as if
    it were rooted at ``/``.

    A leading-slash literal that names a real host location (``/home/...``,
    ``/tmp/...``) is fine. The check flags only leading-slash paths whose first
    segment is not a real top-level directory.
    """

    def _unresolvable_paths(text: str, *, shell: bool) -> list[str]:
        text = _LINE_COMMENT.sub("", text)
        found = [m.group(2) for m in _QUOTED_PATH.finditer(text) if _FILE_NAME.search(m.group(2))]
        found += [m.group(2) for m in _FILE_CALL_PATH.finditer(text)]
        if shell:
            found += [match.group(1) for match in _BARE_PATH.finditer(text)]
        return [candidate for candidate in found if not _starts_at_a_root_folder(candidate)]

    async def score(state: TaskState, target: Target) -> Score:
        offenders: list[str] = []
        for event in _trace_events(state):
            if event.kind != schema.TOOL_CALL:
                continue
            name = event.payload.get("name")
            if name not in tools:
                continue
            args = event.payload.get("args") or {}
            text = str(args.get("code") or args.get("command") or "")
            offenders += _unresolvable_paths(text, shell=name == "execute")
        offenders = sorted({path[:_EXPLAIN_MATCH] for path in offenders})
        return Score(
            value=CORRECT if not offenders else INCORRECT,
            explanation=(
                f"unresolvable leading-slash path(s) given to Julia/shell: {offenders}"
                if offenders
                else "all Julia/shell paths resolve"
            ),
        )

    return score


# ---------------------------------------------------------------------------
# Efficiency scorers.
#
# These return a count, not pass/fail, and aggregate as a mean. Most capable
# models eventually solve these tasks; the harness's job is to get them there
# in fewer steps, so efficiency (read *alongside* the correctness scorers)
# is how a prompt, skill, or filesystem change proves it helped rather than
# merely kept the agent correct. A low count on a failing run is meaningless,
# so always interpret these conditioned on the correctness scorers passing.

# A REPL call that introspects the API rather than computing with it: docstring
# and method lookups, field/name listing, type queries, source navigation.
_PROBE = re.compile(
    r"@doc\b|@which\b|@edit\b|@less\b|@code_\w+|"
    r"\b(?:methods|names|fieldnames|propertynames|typeof|dump|isdefined|"
    r"subtypes|supertype|supertypes|nameof|parentmodule|hasmethod|which)\s*\("
)


def _trace_tool_call_payloads(state: TaskState) -> list[dict]:
    """Every recorded ``tool_call`` payload in this sample's session trace."""
    return [event.payload for event in _trace_events(state) if event.kind == schema.TOOL_CALL]


@scorer(metrics=[mean(), stderr()])
def tool_call_count() -> Scorer:
    """How many tool calls the agent made (lower is better, given correctness).

    The headline efficiency number: total round-trips through the tools. A
    change that keeps every correctness scorer green while lowering this made
    the agent more efficient at the same task.
    """

    async def score(state: TaskState, target: Target) -> Score:
        count = len(_trace_tool_calls(state))
        return Score(value=count, explanation=f"{count} tool calls")

    return score


@scorer(metrics=[mean(), stderr()])
def file_op_count(
    tools: tuple[str, ...] = ("read_file", "write_file", "edit_file", "ls", "glob", "grep"),
) -> Scorer:
    """How many file/search tool calls the agent made (lower is better).

    Isolates filesystem churn from the rest of the work: re-reading,
    re-listing, and retrying writes is the visible cost of path confusion, so
    this is the efficiency number to watch when changing how paths work.
    """

    async def score(state: TaskState, target: Target) -> Score:
        count = sum(1 for name in _trace_tool_calls(state) if name in tools)
        return Score(value=count, explanation=f"{count} file/search tool calls")

    return score


@scorer(metrics=[mean(), stderr()])
def julia_probe_count() -> Scorer:
    """How many REPL calls were API probes (``@doc``, ``methods``, ``names``, …).

    Exploration is not bad (reading the real API beats guessing), but a
    harness that surfaces the right API faster needs fewer probes. Counts
    ``run_julia``/``plot_julia`` calls whose code introspects rather than
    computes, so a skill or mount change that cuts the hunting shows up here.
    """

    async def score(state: TaskState, target: Target) -> Score:
        count = sum(
            1
            for payload in _trace_tool_call_payloads(state)
            if payload.get("name") in ("run_julia", "plot_julia")
            and _PROBE.search(str((payload.get("args") or {}).get("code", "")))
        )
        return Score(value=count, explanation=f"{count} API-probe REPL calls")

    return score


# ---------------------------------------------------------------------------
# Skills.


def _skills_used(state: TaskState) -> list[str]:
    """The skills the agent read in this sample, or its prompt called up."""
    return list(state.store.get(STORE_SKILLS_USED) or [])


@scorer(metrics=[accuracy()])
def skill_triggered(name: str) -> Scorer:
    """Pass when the agent loaded skill ``name`` (read its ``SKILL.md``, or the
    prompt called it up) exactly when the sample's ``should_trigger`` says so."""

    async def score(state: TaskState, target: Target) -> Score:
        used = _skills_used(state)
        loaded = name in used
        should = bool(state.metadata.get("should_trigger", True))
        return Score(
            value=CORRECT if loaded == should else INCORRECT,
            explanation=f"read {', '.join(used) if used else 'no skill'}",
            metadata={"triggered": loaded},
        )

    return score


@scorer(metrics=[mean()])
def skill_read(name: str) -> Scorer:
    """1 when the agent loaded skill ``name`` in the sample, else 0: a diagnostic."""

    async def score(state: TaskState, target: Target) -> Score:
        used = _skills_used(state)
        return Score(
            value=int(name in used),
            explanation=f"read {', '.join(used) if used else 'no skill'}",
        )

    return score


_GRADER_SYSTEM = """\
You grade an AI agent's work against a list of assertions. Decide each one from the \
evidence: the task, the agent's session (its messages, tool calls and their results), \
and the files it left. An assertion the evidence does not show is false. Cite the \
evidence: quote the output or name the file or call.

Reply with JSON only, one entry per assertion, in their order:
{"assertion_results": [{"text": "<the assertion>", "passed": true, "evidence": "<why>"}]}"""

# What the grader is shown of a session: its transcript up to a size, and the text
# of small files the agent left.
_GRADER_TRANSCRIPT = 80_000
_GRADER_FILE = 8_000
_GRADER_FILES = 40_000
_TEXT_SUFFIXES = frozenset(
    [
        ".txt",
        ".md",
        ".csv",
        ".tsv",
        ".json",
        ".jl",
        ".py",
        ".toml",
        ".yaml",
        ".yml",
        ".log",
        ".m",
        ".r",
        ".sh",
        ".html",
        ".tex",
    ]
)


def _files_left(state: TaskState) -> str:
    """The files in the sample's workspace and output folder, with the text of small ones."""
    lines: list[str] = []
    budget = _GRADER_FILES
    seen: set[Path] = set()
    for key in (STORE_WORKSPACE, STORE_OUTPUT_DIR):
        root = state.store.get(key)
        if not root or not Path(root).is_dir():
            continue
        for path in sorted(Path(root).rglob("*")):
            rel = path.relative_to(root)
            if not path.is_file() or any(p.startswith(".") for p in rel.parts):
                continue
            if path.resolve() in seen:
                continue
            seen.add(path.resolve())
            size = path.stat().st_size
            lines.append(f"- {path} ({size} bytes)")
            if path.suffix.lower() in _TEXT_SUFFIXES and size <= min(_GRADER_FILE, budget):
                budget -= size
                lines.append("```\n" + path.read_text(encoding="utf-8", errors="replace") + "\n```")
    return "\n".join(lines) or "(none)"


def _grading_prompt(state: TaskState, assertions: list[str]) -> str:
    from makker.transcript import render_markdown

    transcript = render_markdown(_recorded_events(state)).strip() or "(no trace)"
    if len(transcript) > _GRADER_TRANSCRIPT:
        head = _GRADER_TRANSCRIPT // 4
        transcript = (
            transcript[:head]
            + "\n\n(transcript trimmed)\n\n"
            + transcript[-(_GRADER_TRANSCRIPT - head) :]
        )
    numbered = "\n".join(f"{i}. {text}" for i, text in enumerate(assertions, 1))
    return (
        f"## Task\n\n{state.input_text}\n\n## Session\n\n{transcript}\n\n"
        f"## Final reply\n\n{state.output.completion or '(none)'}\n\n"
        f"## Files left\n\n{_files_left(state)}\n\n## Assertions\n\n{numbered}"
    )


def _assertion_results(reply: str, assertions: list[str]) -> list[dict]:
    """The grader's verdict on each assertion, in order; one it skipped is false."""
    from makker.review.reviewer import _extract_json

    given = _extract_json(reply).get("assertion_results") or []
    results = []
    for i, text in enumerate(assertions):
        item = given[i] if i < len(given) and isinstance(given[i], dict) else {}
        results.append(
            {
                "text": text,
                "passed": item.get("passed") is True,
                "evidence": str(item.get("evidence") or "the grader gave no verdict"),
            }
        )
    return results


@scorer(metrics=[accuracy()])
def assertions_hold(assertions: list[str], grader: str | None = None) -> Scorer:
    """Pass when a model judges every assertion true of what the agent did.

    The Agent Skills way of grading a skill's test case: plain-language statements
    about the result, each judged from the session and the files it left, with the
    evidence. ``grader`` is a Makker model id; by default the model under test.
    """

    async def score(state: TaskState, target: Target) -> Score:
        from inspect_ai.model import get_model
        from langchain_core.messages import HumanMessage, SystemMessage

        from makker.agent.builder import chat_model
        from makker.eval.solver import makker_model
        from makker.trace.messages import content_to_str

        model_id = grader or makker_model(str(get_model()))
        try:
            reply = await chat_model(model_id).ainvoke(
                [
                    SystemMessage(content=_GRADER_SYSTEM),
                    HumanMessage(content=_grading_prompt(state, assertions)),
                ]
            )
            results = _assertion_results(content_to_str(reply.content), assertions)
        except Exception as exc:
            return Score(value=NOANSWER, explanation=f"the grader failed: {exc}")
        passed = sum(result["passed"] for result in results)
        failed = "".join(
            f"\nfalse: {r['text']} ({r['evidence']})" for r in results if not r["passed"]
        )
        return Score(
            value=CORRECT if passed == len(results) else INCORRECT,
            explanation=f"{passed}/{len(results)} assertions hold{failed}",
            metadata={"assertion_results": results, "passed": passed, "total": len(results)},
        )

    return score
