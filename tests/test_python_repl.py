"""The session's Python REPL: its environment, its tools, and the settings around it."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from makker.agent.tools import make_reset_python_tool, make_run_python_tool, session_tools
from makker.lab.fakes import FakeJulia, make_fake_adapter
from makker.python.env import ensure_python_env, env_python, python_env_dir
from makker.python.session import PythonRepl
from makker.session import Session
from makker.workspace import WorkspaceConfig, load_workspace_config, write_workspace_config


def _this_python(made: bool = False):
    """Stand in for making an environment: the interpreter running the tests."""
    calls: list[Path] = []

    def prepare(workspace: Path) -> tuple[Path, bool]:
        calls.append(workspace)
        return Path(sys.executable), made

    return prepare, calls


def _session(tmp_path: Path, repl: PythonRepl | None) -> Session:
    session = Session.create(
        julia=FakeJulia(),
        state_root=tmp_path / "state",
        simulator=make_fake_adapter(tmp_path),
        session_id="python-test",
    )
    session.python = repl
    return session


async def _call(tool, **args) -> str:
    msg = await tool.ainvoke({"type": "tool_call", "name": tool.name, "id": "c1", "args": args})
    return str(getattr(msg, "content", msg))


async def test_the_repl_starts_on_its_first_call_in_the_workspace(tmp_path: Path) -> None:
    prepare, calls = _this_python()
    repl = PythonRepl(tmp_path, prepare=prepare, env={"MAKKER_TEST_VALUE": "7"})
    try:
        assert repl.kernel is None and calls == []
        r = await repl.eval("import os\n(os.getcwd(), os.environ['MAKKER_TEST_VALUE'])")
        assert calls == [tmp_path] and repl.kernel is not None
        assert str(tmp_path.resolve().name) in (r.value_repr or "") and "'7'" in r.value_repr
        # Figures are drawn off screen unless the session says otherwise.
        assert (await repl.eval("os.environ['MPLBACKEND']")).value_repr == "'Agg'"
        await repl.eval("x = 1")
        assert calls == [tmp_path]  # made once
    finally:
        await repl.aclose()
    assert repl.kernel is None


async def test_run_python_returns_output_and_reports_a_new_environment_once(
    tmp_path: Path,
) -> None:
    prepare, _ = _this_python(made=True)
    repl = PythonRepl(tmp_path, prepare=prepare)
    session = _session(tmp_path, repl)
    run = make_run_python_tool(session)
    try:
        first = await _call(run, code="x = 20\nprint('hi')\nx + 1")
        assert first.startswith("hi\n21") and "Made this project's Python environment" in first
        second = await _call(run, code="x * 2")
        assert second == "40"

        failed = await _call(run, code="print('before')\n1 / 0")
        assert failed.startswith("before\nERROR: Traceback") and "ZeroDivisionError" in failed

        assert "restarted" in (await _call(make_reset_python_tool(session))).lower()
        assert "NameError" in await _call(run, code="x")
    finally:
        await repl.aclose()


async def test_run_python_explains_an_environment_that_cannot_be_made(tmp_path: Path) -> None:
    def prepare(workspace: Path) -> tuple[Path, bool]:
        raise RuntimeError("`uv` is not on PATH")

    session = _session(tmp_path, PythonRepl(tmp_path, prepare=prepare))
    out = await _call(make_run_python_tool(session), code="1")
    assert out.startswith("ERROR: the Python session is unavailable") and "uv" in out


def test_the_python_tools_are_offered_only_with_a_python_repl(tmp_path: Path) -> None:
    prepare, _ = _this_python()
    without = {tool.name for tool in session_tools(_session(tmp_path, None), surface="cli")}
    assert "run_julia" in without and not {"run_python", "reset_python"} & without
    with_python = _session(tmp_path / "b", PythonRepl(tmp_path, prepare=prepare))
    names = [tool.name for tool in session_tools(with_python, surface="cli")]
    assert {"run_python", "reset_python"} <= set(names)
    assert set(names) - {"run_python", "reset_python"} == without


def test_workspace_config_carries_the_python_setting(tmp_path: Path) -> None:
    assert load_workspace_config(tmp_path).python is None
    write_workspace_config(WorkspaceConfig(simulator="battmo", python=True), workspace=tmp_path)
    loaded = load_workspace_config(tmp_path)
    assert loaded.python is True and loaded.simulator == "battmo"
    # Unset stays unwritten, so other rewrites of the file do not invent it.
    write_workspace_config(WorkspaceConfig(simulator="battmo"), workspace=tmp_path)
    assert "[python]" not in (tmp_path / ".makker" / "config.toml").read_text(encoding="utf-8")


def test_the_shell_refuses_python_only_when_told_to(tmp_path: Path) -> None:
    from makker.agent.backend import WorkspaceShellBackend

    refusing = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False, refuse_python=True)
    for command in ("python script.py", "cd x && python3 -c 'print(1)'", "pip install numpy"):
        result = refusing.execute(command)
        assert result.exit_code == 2 and "run_python" in result.output, command
    assert refusing.execute("echo python").exit_code == 0  # a word, not a launch

    default = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False)
    assert default.execute(f'"{sys.executable}" -c "print(1)"').exit_code == 0


@pytest.mark.skipif(shutil.which("uv") is None, reason="requires `uv` on PATH")
async def test_a_real_environment_is_made_once_and_packages_install_into_it(
    tmp_path: Path,
) -> None:
    python, made = ensure_python_env(tmp_path)
    assert made and python == env_python(python_env_dir(tmp_path)) and python.exists()
    assert ensure_python_env(tmp_path) == (python, False)

    repl = PythonRepl(tmp_path)
    try:
        r = await repl.eval("import sys\nsys.prefix")
        assert ".makker" in (r.value_repr or "") and "python-env" in r.value_repr
        # A pip line with nothing to download: it has to reach this environment.
        r = await repl.eval("%pip list")
        assert r.error is None and "pip" in r.output
    finally:
        await repl.aclose()
