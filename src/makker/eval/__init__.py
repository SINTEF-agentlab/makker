"""The eval harness: run Makker under Inspect AI and grade the trace.

This package is the harness: the solver, the scorers, and RunConfig.
makker-bench is the benchmark built on it; its public suites live in
:mod:`makker.eval.tasks` and run via ``makker eval``::

    uv run makker eval canary

The agent under test runs as a session does (its own tools, skills, prompt,
trace, and the eval's ``--model`` as Makker builds it). Scorers grade the
final answer plus the session trace and workspace, so a pass means the agent
did the work, not just said so.
"""
