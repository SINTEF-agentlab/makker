"""Test-time configuration.

Loads a project-local ``.env`` so credential-gated integration tests can
discover provider keys before pytest evaluates ``skipif`` conditions, and
resets the module-level workspace / state-home overrides between tests so
state from one test cannot leak into the next.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from dotenv import load_dotenv

from makker.julia import run as julia_run
from makker.julia.requirements import check_julia as _check_julia
from makker.lab.fakes import FakeJulia, make_fake_plugin
from makker.paths import set_state_home, set_workspace_root
from makker.plugins.base import Plugin
from makker.session import Session

load_dotenv()

# Integration tests run real Julia and pay first-call compilation, which can take
# minutes (more on slow CI). The global 120 s timeout would flake them, so give them
# a large budget that only catches a genuine (infinite) deadlock. An explicit
# per-test ``@pytest.mark.timeout`` still wins.
_INTEGRATION_TIMEOUT_S = 1800


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.get_closest_marker("integration") and item.get_closest_marker("timeout") is None:
            item.add_marker(pytest.mark.timeout(_INTEGRATION_TIMEOUT_S))


@pytest.fixture(autouse=True)
def _reset_workspace_overrides(tmp_path: Path, monkeypatch):
    from makker import paths

    # Use tmp_path as workspace so session output dirs stay isolated and
    # don't pollute the project root.  Tests that need a specific workspace
    # layout use the ``workspace`` fixture which overrides these values.
    paths.set_workspace_root(tmp_path)
    paths.set_state_home(tmp_path / "state")
    # What installed packages publish is read once per process.
    from makker.plugins import base as plugins_base

    plugins_base._published.cache_clear()
    # A command run in a test without --state-home resets the override to the
    # default, which must not be the user's own data folder.
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    # Suppress OS file-open calls (image viewer, browser) during tests.
    monkeypatch.setenv("MAKKER_NO_OPEN", "1")
    # The user's ~/.agents/skills must not reach a test's agent or listing.
    monkeypatch.setattr(
        "makker.agent.skills.agents_skills_home", lambda: tmp_path / "home" / ".agents" / "skills"
    )
    yield
    paths.set_workspace_root(None)
    paths.set_state_home(None)


@pytest.fixture(scope="session")
def matplotlib_ready() -> None:
    """For a test that reads the output of a call that draws.

    Matplotlib builds its font cache at its first import on a machine, and says
    so on stderr when that takes long: a line such a test would find beside the
    call's own. Built here first, with the interpreter the Python REPL of a test
    runs on.
    """
    subprocess.run(
        [sys.executable, "-c", "import matplotlib.pyplot"], capture_output=True, check=False
    )


@pytest.fixture(autouse=True)
def _fresh_julia_check():
    """``check_julia`` is cached per process; a test that fakes Julia must not see
    another test's answer."""

    _check_julia.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_ollama_measurements():
    """What a process has measured of a local model is kept for its lifetime; a
    test that fakes the daemon must not see another test's answer."""
    from makker import ollama_client

    ollama_client._tried.clear()


@pytest.fixture(autouse=True)
def _offline_titling(monkeypatch):
    """Session titling fires after first turns; unit tests must stay off the network.

    The real function already degrades to ``None`` on failure, but attempting a
    provider call with a placeholder key is slow and unhermetic. Tests of the
    titling flow monkeypatch their own replacement over this one.
    """

    async def _no_title(model_id, conversation):
        return None

    monkeypatch.setattr("makker.agent.titling.generate_session_title", _no_title)


@pytest.fixture
def fake_julia() -> FakeJulia:
    return FakeJulia()


@pytest.fixture
def fake_adapter(tmp_path: Path) -> Plugin:
    return make_fake_plugin(tmp_path)


@pytest.fixture
def session(tmp_path: Path, fake_julia: FakeJulia, fake_adapter: Plugin) -> Session:
    return Session.create(julia=fake_julia, state_root=tmp_path, workspace=tmp_path)


@pytest.fixture
def session_with_pkg(tmp_path: Path) -> tuple[Session, FakeJulia]:
    pkg_root = tmp_path / "FakePkg"
    (pkg_root / "examples").mkdir(parents=True)
    (pkg_root / "examples" / "intro.jl").write_text(
        "using FakePkg\n# canary string\n", encoding="utf-8"
    )
    julia = FakeJulia(
        pkgdir={"FakePkg": pkg_root},
        answers={"2 + 2": "4"},
    )
    session = Session.create(julia=julia, state_root=tmp_path)
    return session, julia


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """Temporary workspace with an isolated state-home directory."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    state_home = tmp_path / "state"
    state_home.mkdir()
    set_workspace_root(ws)
    set_state_home(state_home)
    return ws


@pytest.fixture(autouse=True)
def _no_julia_unless_asked(request: pytest.FixtureRequest, monkeypatch) -> None:
    """A session without a simulator has a Julia REPL when the machine has
    Julia. The default suite runs the same with and without one, so there it has
    none unless a test asks (``julia=True``). Nor does any step start the machine's
    Julia, whose first start there can take longer than a test may."""
    if "integration" in request.keywords:
        return
    run = julia_run._run

    def without_julia(argv: list[str], **kwargs):
        if any(Path(arg).stem == "julia" for arg in argv):
            raise FileNotFoundError("the default suite starts no Julia")
        return run(argv, **kwargs)

    monkeypatch.setattr("makker.julia.requirements.julia_on_machine", lambda: False)
    monkeypatch.setattr(julia_run, "_run", without_julia)
