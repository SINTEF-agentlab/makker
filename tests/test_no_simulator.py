"""A project without a simulator: a session with no Julia in it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from makker.agent.prompts import assemble_session_prompt
from makker.session import Session
from makker.session_host import SessionHost
from makker.workspace import WorkspaceConfig, write_workspace_config


def _no_julia(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("a session without a simulator touched Julia")


def test_without_julia_the_prompt_offers_none_and_says_how_the_machine_gets_it() -> None:
    prompt = assemble_session_prompt([], workspace=Path("/work"), python=True, resumed=True)
    assert "run_julia" not in prompt and "Julia session" not in prompt
    assert "this session has none. `makker setup`" in prompt
    assert "`run_python`" in prompt and "the Python session was started again" in prompt

    shell_only = assemble_session_prompt([], workspace=Path("/work"), surface="web")
    assert "run_julia" not in shell_only and "run_python" not in shell_only
    assert "In the shell a relative path" in shell_only and "a session or" not in shell_only


def test_in_the_browser_the_agent_is_told_it_chooses_what_is_shown_large() -> None:
    web = assemble_session_prompt([], workspace=Path("/work"), python=True, surface="web")
    assert "small beside that step" in web and "To show one large" in web
    assert "`![caption](path)`" in web
    assert "`show` a picture, a film or an HTML page" in web
    # A terminal shows no picture in a reply, so nothing is said of linking one.
    terminal = assemble_session_prompt([], workspace=Path("/work"), python=True)
    assert "![caption]" not in terminal and "`show` hands the user a picture" in terminal


def test_the_agent_gets_the_tools_of_the_repls_it_has(tmp_path: Path) -> None:
    from makker.agent.builder import build_agent
    from makker.lab.fakes import make_scripted_model, scripted_final

    session = Session.create(julia=None, state_root=tmp_path)
    session.python = object()
    agent, backend = build_agent(session, model=make_scripted_model([scripted_final("done")]))
    names = set(agent.nodes["tools"].bound.tools_by_name)

    assert {"run_python", "reset_python", "record_attempt", "write_report"} <= names
    # A Julia call says what brings Julia, so the user hears it whatever the model
    # makes of the prompt's note; nothing else of Julia's is there.
    assert {n for n in names if "julia" in n or "plot" in n} == {"run_julia"}
    # With no Julia REPL to point at, the shell runs `julia` like any program.
    assert "run_julia" not in backend.default.execute("julia --version").output
    assert session.display_name == "Python"


async def test_a_julia_call_without_julia_says_what_brings_it(tmp_path: Path) -> None:
    from makker.agent.tools import NO_JULIA_REPLY, session_tools

    session = Session.create(julia=None, state_root=tmp_path)
    (run_julia,) = [t for t in session_tools(session) if t.name == "run_julia"]
    reply = await run_julia.ainvoke(
        {"type": "tool_call", "id": "c1", "name": "run_julia", "args": {"code": "2 + 2"}}
    )
    assert reply.status == "error" and reply.content == NO_JULIA_REPLY
    assert "`makker setup`" in reply.content


async def test_a_session_without_a_simulator_starts_no_julia(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import makker.kernel as kernel_mod
    from makker.agent import builder as builder_mod
    from makker.julia import prepared
    from makker.julia import requirements as requirements_mod
    from makker.plugins import base as plugins_mod
    from makker.trace.schema import SESSION_START

    workspace = tmp_path / "ws"
    workspace.mkdir()
    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=workspace)
    for module, name in (
        (requirements_mod, "require_julia"),
        (kernel_mod, "JuliaKernel"),
        (prepared, "project_env"),
        (builder_mod, "resolve_package_sources"),
    ):
        monkeypatch.setattr(module, name, _no_julia)
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [])
    built: dict[str, Any] = {}
    monkeypatch.setattr(
        builder_mod, "build_agent", lambda session, **kw: (built.update(kw), (object(), None))[1]
    )

    host = await SessionHost.start(workspace=workspace, state_root=tmp_path, surface="tui")
    try:
        session = host.session
        assert session.julia is None
        assert session.python is not None  # the session's one REPL
        assert session.jobs is not None  # work that outlives a call
        assert session.display_name == "OPM Flow"
        assert host.warmup_task is None
        assert [e.name for e in built["plugins"]] == ["opm"]
        [start] = [e for e in session.trace.iter_events() if e.kind == SESSION_START]
        assert start.payload["plugins"] == ["opm"]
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
    monkeypatch.setenv("MAKKER_JOBS", "0")  # and so can jobs

    host = await SessionHost.start(
        workspace=workspace, state_root=tmp_path, surface="tui", discover=False
    )
    try:
        assert host.session.python is None and host.session.julia is None
        assert host.session.jobs is None
    finally:
        await host.aclose()


async def test_a_session_in_an_empty_folder_leaves_no_file_unless_it_made_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent import builder as builder_mod
    from makker.plugins import base as plugins_mod

    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [])
    monkeypatch.setattr(builder_mod, "build_agent", lambda session, **kw: (object(), None))

    async def session_in(workspace: Path, *, writes: bool) -> None:
        workspace.mkdir()
        monkeypatch.setattr("makker.paths._workspace_root_override", workspace)
        host = await SessionHost.start(
            workspace=workspace, state_root=tmp_path / "state", surface="tui"
        )
        try:
            assert host.session.python is not None and host.session.julia is None
            assert host.session.output_dir.is_dir()
            if writes:
                (host.session.output_dir / "artifacts" / "plot.png").write_bytes(b"png")
        finally:
            await host.aclose()

    await session_in(tmp_path / "quiet", writes=False)
    assert list((tmp_path / "quiet").iterdir()) == []

    await session_in(tmp_path / "busy", writes=True)
    assert len(list((tmp_path / "busy").rglob("plot.png"))) == 1


def test_run_starts_in_an_empty_folder_and_writes_nothing_to_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.interfaces.cli import run as run_mod

    started: list[Any] = []

    async def fake_session(args: Any, config: Any, *, resume_id: Any = None) -> int:
        started.append(config.plugins)
        return 0

    monkeypatch.setattr(run_mod, "_run_session", fake_session)
    monkeypatch.setattr("makker.update_check.notify_at_launch", lambda: None)

    assert run_mod.dispatch(run_mod.build_parser().parse_args(["hello"])) == 0
    assert started == [()]
    # The test's data folder is in it; the session wrote nothing else.
    assert [item.name for item in tmp_path.iterdir()] in ([], ["state"])


def test_a_home_folder_made_a_project_on_purpose_is_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.interfaces.cli._helpers import not_a_project

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert "home folder" in (not_a_project(tmp_path) or "")
    assert not_a_project(tmp_path / "work") is None
    assert "not used as one" in (not_a_project(Path(tmp_path.anchor)) or "")

    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=tmp_path)
    assert not_a_project(tmp_path) is None


def test_doctor_checks_a_folder_without_a_simulator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from makker.interfaces.cli import doctor

    monkeypatch.setattr(doctor, "check_julia", _no_julia)
    monkeypatch.setattr(doctor, "_check_model_and_key", lambda report, model: None)

    # An empty folder is a general session, and nothing about it fails.
    doctor.run(doctor.build_parser().parse_args([]))
    out = capsys.readouterr().out
    assert "none (a general session)" in out and "Python REPL" in out
    assert "none: sessions here work in Python, and `makker setup` fetches Julia" in out

    write_workspace_config(WorkspaceConfig(plugins=("opm",)), workspace=tmp_path)
    doctor.run(doctor.build_parser().parse_args([]))
    out = capsys.readouterr().out
    assert "OPM Flow" in out and "Python REPL" in out
