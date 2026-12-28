# Testing

How the test infrastructure works: what runs where, what gates what, and
the conventions that keep an agent system testable at all.

## Three tiers

| Tier | Selected by | Needs | Time |
|---|---|---|---|
| Default | `uv run pytest -m "not integration"` | nothing beyond the venv | about a minute with `-n 4` |
| Integration | `uv run pytest -m integration` | Julia (some tests an instantiated env) | seconds to minutes |
| Live | `uv run pytest tests/live/` | a provider API key and Julia | one real agent turn |

The default run must work on a fresh clone with no Julia, no keys, and no
network. Anything that cannot promise that is marked `integration` or
lives in `tests/live/`, which a plain `pytest` leaves out. In the default
suite a session finds no Julia on the machine even where there is one, so it
runs the same everywhere; a test that wants Julia asks for it.

## Gating: tests skip themselves

Integration tests check their own prerequisites and skip with a reason
rather than fail: Julia on PATH, a plugin's `julia_env/` with a generated
`Manifest.toml`, a display or Xvfb for GL tests. This is what makes one
test suite serve three environments: a laptop without Julia, a dev box
with everything, and CI lanes that instantiate exactly what their job
needs. The simulator smoke tests are the pattern: parametrized over every
plugin that has a Julia environment, each instance skipping unless that env is
instantiated.

The live smoke test gates on a provider key, runs one real turn (read a
file, evaluate through the kernel, answer), asserts on the answer *and* on
the trace, and retries once, a deliberate compromise with model
nondeterminism. Proper repetition statistics belong to the bench, not the
test suite.

## Fakes, not mocks

`makker.lab.fakes` provides hand-written fakes (a fake plugin with Julia
packages, a fake Julia session that returns scripted results, scripted
models and agents) instead of patch-based mocks. Tests build real objects
(`Session`, backends, tools) around a fake edge, so they exercise real wiring
and survive refactors that would break patch paths. They live in the package
rather than under `tests/` because the same fakes drive the [lab](lab.md)
and the example app's test. The eval scorer tests follow the same idea: they
write a real trace database with synthetic events and run the actual scorer
against it.

## Snapshots

The renderers (the transcript, the HTML transcript, the investigation report)
are snapshot-tested with syrupy, and the lab's TUI scenarios compare against
text captures of the screen. A change to what they render shows up as a
snapshot diff in review: deliberate changes are accepted with
`--snapshot-update` (for the lab, `MAKKER_LAB_UPDATE=1`), accidental ones get
caught. Treat a snapshot update in a PR as a change to review, not noise.

## TUI tests

Every widget that renders model-controlled text gets a Textual pilot test
(drive the real app headless, press keys, assert on the screen). The
failure class this guards is real: model output containing markup-like
text can crash or corrupt a widget that renders it as markup. New TUI
surfaces ship with a pilot test that feeds them hostile text.

## Kernel tests

The Julia kernel has two layers. Unit tests drive `connection.py` over an
in-process socketpair, playing the server side byte-for-byte: framing,
routing, and failure paths with no Julia at all. Integration tests run the
real kernel: eval round-trips, fd-level output capture (C `printf`),
interrupt-under-load, and cancel recovery. The Python kernel's tests
(`test_pythonkernel.py`) run its real server in the default suite, since they
need only the Python running them. In both, two tests are the protocol's
safety net and intentionally stress race conditions
(`test_interrupt_during_heavy_printing_repeatedly`, the bounded cancel
test). Treat a flake there as a real bug until proven otherwise.

## Eval tests

`tests/test_eval_bench.py` runs entirely offline: scorers against
synthetic traces, RunConfig hashing stability, and an import-and-build of
every task suite so API drift in the entrypoint files fails fast. Live model
calls never run under pytest. They are bench runs
([evaluation](evaluation.md)). Whole eval samples on scripted models run in
the integration tier (`tests/integration/test_eval_end_to_end.py`).

## What CI runs

The default suite runs on every pull request and push to main on Linux, macOS and
Windows, with no Julia. The integration tier runs in `simulators.yml`: the
live Julia kernel and whole eval samples, then one smoke job per plugin with a
Julia environment, resolved from current upstream each time. The workflows
and what each one checks are listed under [development](development.md#ci).

The desktop app has tests of its own (`npm test` in `desktop/`): how it finds, starts
and ends Makker, against a stand-in, and the app itself in a window with the real one.

## Conventions for new tests

- Unit by default. Mark `integration` the moment a test needs Julia.
- Gate on prerequisites with a skip and a reason, never a hard fail.
- Test through public seams (`JuliaSession`, backends, `TurnRunner`), not
  internals, so implementation rewrites keep their tests.
- When a real failure surfaces in use, pin it: a regression test if it is
  mechanical, a bench task if it is behavioral.
