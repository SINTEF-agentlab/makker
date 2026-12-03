"""A project without a simulator: a session with no Julia in it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from makker.agent.prompts import assemble_session_prompt
from makker.session import Session
from makker.session_host import SessionHost
from makker.workspace import WorkspaceConfig, load_workspace_config, write_workspace_config


def _no_julia(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("a session without a simulator touched Julia")


def test_the_prompt_names_no_julia() -> None:
    prompt = assemble_session_prompt(None, workspace=Path("/work"), python=True, resumed=True)
    assert "julia" not in prompt.lower()
    assert "`run_python`" in prompt and "the Python REPL restarted" in prompt

    shell_only = assemble_session_prompt(None, workspace=Path("/work"), surface="web")
    assert "julia" not in shell_only.lower() and "run_python" not in shell_only
    assert "`write_report`" in shell_only


def test_the_agent_gets_the_tools_of_the_repls_it_has(tmp_path: Path) -> None:
    from makker.agent.builder import build_agent
    from makker.lab.fakes import make_scripted_model, scripted_final

    session = Session.create(julia=None, simulator=None, state_root=tmp_path)
    session.python = object()
    agent, backend = build_agent(session, model=make_scripted_model([scripted_final("done")]))
    names = set(agent.nodes["tools"].bound.tools_by_name)

    assert {"run_python", "reset_python", "record_attempt", "write_report"} <= names
    assert not {n for n in names if "julia" in n or "plot" in n}
    # With no Julia REPL to point at, the shell runs `julia` like any program.
    assert "run_julia" not in backend.default.execute("julia --version").output
    assert session.display_name == "Python"


async def test_a_session_without_a_simulator_starts_no_julia(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import makker.juliakernel as juliakernel_mod
    from makker.agent import builder as builder_mod
    from makker.julia import requirements as requirements_mod
    from makker.plugins import base as plugins_mod
    from makker.simulators import env_setup as env_setup_mod
    from makker.trace.schema import SESSION_START

    workspace = tmp_path / "ws"
    workspace.mkdir()
    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=workspace)
    for module, name in (
        (requirements_mod, "require_julia"),
        (juliakernel_mod, "JuliaKernel"),
        (env_setup_mod, "prepare_workspace_env"),
        (builder_mod, "resolve_package_sources"),
    ):
        monkeypatch.setattr(module, name, _no_julia)
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [])
    built: dict[str, Any] = {}
    monkeypatch.setattr(
        builder_mod, "build_agent", lambda session, **kw: (built.update(kw), (object(), None))[1]
    )

    host = await SessionHost.start(
        simulator=None, workspace=workspace, state_root=tmp_path, surface="tui"
    )
    try:
        session = host.session
        assert session.julia is None and session.simulator is None
        assert session.python is not None  # the session's one REPL
        assert session.display_name == "OPM Flow"
        assert host.warmup_task is None
        assert [e.name for e in built["plugins"]] == ["plugin:opm"]
        [start] = [e for e in session.trace.iter_events() if e.kind == SESSION_START]
        assert start.payload["simulator"] is None
    finally:
        await host.aclose()


async def test_python_can_be_turned_off_without_a_simulator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent import builder as builder_mod

    workspace = tmp_path / "ws"
    workspace.mkdir()
    write_workspace_config(WorkspaceConfig(plugins=("opm",), python=False), workspace=workspace)
    monkeypatch.setattr(builder_mod, "build_agent", lambda session, **kw: (object(), None))

    host = await SessionHost.start(
        simulator=None, workspace=workspace, state_root=tmp_path, surface="tui", discover=False
    )
    try:
        assert host.session.python is None and host.session.julia is None
    finally:
        await host.aclose()


def test_run_starts_a_folder_of_plugins_without_a_simulator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.interfaces.cli import run as run_mod

    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=tmp_path)
    started: list[Any] = []

    async def fake_session(args: Any, adapter: Any, config: Any, *, resume_id: Any = None) -> int:
        started.append(adapter)
        return 0

    monkeypatch.setattr(run_mod, "_run_session", fake_session)
    monkeypatch.setattr("makker.update_check.notify_at_launch", lambda: None)

    assert run_mod.dispatch(run_mod.build_parser().parse_args(["hello"])) == 0
    assert started == [None]


def test_init_sets_up_python_alone_and_refuses_an_empty_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli import init as init_mod
    from makker.julia import requirements as requirements_mod

    monkeypatch.setattr(requirements_mod, "require_julia", _no_julia)
    monkeypatch.setattr(init_mod, "_maybe_prompt_for_provider_key", lambda config: None)

    assert init_mod.run(init_mod.build_parser().parse_args([])) == 2
    assert "not set up" in capsys.readouterr().err

    assert init_mod.run(init_mod.build_parser().parse_args(["--python"])) == 0
    assert load_workspace_config(tmp_path).python is True


def test_the_server_starts_such_a_folder_with_no_simulator(tmp_path: Path) -> None:
    from fastapi import HTTPException

    from makker.interfaces.server.routes.models import list_simulators
    from makker.interfaces.server.routes.sessions import _bound_sim

    # An empty folder still needs a simulator named.
    with pytest.raises(HTTPException):
        _bound_sim(None, None, tmp_path)

    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=tmp_path)
    assert _bound_sim(None, None, tmp_path) is None
    assert _bound_sim(None, "jutuldarcy", tmp_path) == "jutuldarcy"

    from makker.interfaces.server.deps import ServerDefaults

    listed = list_simulators(ServerDefaults())
    assert listed["no_simulator"] is True and listed["default"] is None
    assert listed["branding"]["display_name"] == "OPM Flow"
    assert listed["branding"]["examples"]


def test_doctor_checks_a_folder_without_a_simulator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli import doctor

    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=tmp_path)
    monkeypatch.setattr(doctor, "_check_julia", _no_julia)
    monkeypatch.setattr(doctor, "_check_model_and_key", lambda report, model: None)

    doctor.run(doctor.build_parser().parse_args([]))
    out = capsys.readouterr().out
    assert "a project without Julia" in out
    assert "OPM Flow" in out and "Python REPL" in out
