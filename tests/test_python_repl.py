"""The session's Python REPL: its environment, its tools, and the settings around it."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from venv import create as make_venv

import pytest

from _config import write_config
from makker.agent.pictures import saved_note
from makker.agent.tools import make_reset_python_tool, make_run_python_tool, session_tools
from makker.lab.fakes import FakeJulia
from makker.python.env import ensure_python_env, env_python, python_env_dir
from makker.python.repl import PythonRepl
from makker.session import Session
from makker.workspace import load_workspace_config


def _this_python(made: bool = False):
    """Stand in for making an environment: the interpreter running the tests."""
    calls: list[Path] = []

    def prepare(workspace: Path) -> tuple[Path, str | None]:
        calls.append(workspace)
        note = f"Made this project's Python environment at {workspace}." if made else None
        return Path(sys.executable), note

    return prepare, calls


def _session(tmp_path: Path, repl: PythonRepl | None) -> Session:
    session = Session.create(
        julia=FakeJulia(),
        state_root=tmp_path / "state",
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


async def test_the_repl_runs_as_in_its_environment_activated(tmp_path: Path) -> None:
    import os

    prepare, _ = _this_python()
    assert (Path(sys.executable).parent.parent / "pyvenv.cfg").is_file()  # the tests run in one
    # Started from a process that has no environment activated.
    repl = PythonRepl(
        tmp_path, prepare=prepare, env={"PATH": os.defpath}, env_remove=("VIRTUAL_ENV",)
    )
    try:
        said = await repl.eval(
            "import os, sys\n"
            "here = os.path.dirname(sys.executable)\n"
            "(os.environ.get('VIRTUAL_ENV') == os.path.dirname(here),"
            " os.environ['PATH'].split(os.pathsep)[0] == here)"
        )
        assert said.value_repr == "(True, True)"
    finally:
        await repl.aclose()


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


_TWO_FIGURES = """
import matplotlib.pyplot as plt
plt.plot([1, 2, 3])
plt.title("The fit")
plt.show()
plt.plot([3, 2, 1])  # a new figure: the first was closed when it was shown
fig, ax = plt.subplots()
ax.plot([0, 1])
print("drawn")
"""


async def test_the_repl_tells_each_time_its_variables_are_gone(tmp_path: Path) -> None:
    prepare, _ = _this_python()
    repl = PythonRepl(tmp_path, prepare=prepare)
    told: list[str] = []
    repl.on_fresh = lambda: told.append("fresh")
    try:
        await repl.eval("x = 1")
        assert told == []  # its first start is no restart
        await repl.reset()
        await repl.restart()
        assert len(told) == 2
        await repl.use(Path(sys.executable))
        assert len(told) == 3
        await repl.reset()  # the process `use` started tells too
        assert len(told) == 4
    finally:
        await repl.aclose()
    assert len(told) == 4


async def test_reset_python_starts_it_with_another_interpreter(tmp_path: Path) -> None:
    prepare, calls = _this_python()
    repl = PythonRepl(tmp_path, prepare=prepare)
    session = _session(tmp_path, repl)
    session.workspace = tmp_path
    reset = make_reset_python_tool(session)
    # A virtual environment's folder, as `uv venv` or `python -m venv` makes one.
    venv = tmp_path / "other-env"
    make_venv(venv, with_pip=False)
    try:
        said = await _call(reset, environment="other-env")
        assert said.startswith(f"Python started again with {env_python(venv)}")
        assert calls == []  # the project's environment is not made for it
        assert "other-env" in (await repl.eval("import sys\nsys.executable")).value_repr
        wrong = await _call(reset, environment="nowhere")
        assert wrong.startswith("ERROR: Python was not started on nowhere")
        assert repl.interpreter == env_python(venv)
        await _call(reset, environment="project")
        assert calls == [tmp_path] and repl.interpreter == Path(sys.executable)
    finally:
        await repl.aclose()


@pytest.mark.usefixtures("matplotlib_ready")
async def test_figures_a_call_shows_or_leaves_open_reach_the_user_and_the_model(
    tmp_path: Path,
) -> None:
    from makker.trace.schema import ARTIFACT

    prepare, _ = _this_python()
    repl = PythonRepl(tmp_path, prepare=prepare, figures_dir=tmp_path / "state" / "figures")
    session = _session(tmp_path, repl)
    run = make_run_python_tool(session)

    async def call(code: str):
        request = {"type": "tool_call", "name": "run_python", "id": "c1", "args": {"code": code}}
        return (await run.ainvoke(request)).content

    try:
        text, *pictures = await call(_TWO_FIGURES)
        shown = [event.payload for event in session.trace.events_of(ARTIFACT)]
        assert [p["caption"] for p in shown] == ["The fit", "Figure", "Figure"]
        assert all(p["mime"] == "image/png" and p["tool_call_id"] == "c1" for p in shown)
        saved = [session.output_dir / p["path"] for p in shown]
        assert all(path.is_file() for path in saved) and repl.take_figures() == []
        # Beside their call, and named as the agent names files.
        assert all(p["kind"] == "step" for p in shown)
        lines = [saved_note(session, p["path"], "figure") for p in shown]
        assert lines[0].startswith("[figure shown to the user, saved at makker-output/sessions/")
        assert text["text"] == "\n".join(["drawn", *lines])
        assert [p["type"] for p in pictures] == ["image"] * 3

        # Closed after they were shown: a call that plots nothing shows nothing.
        assert await call("plt.get_fignums()") == "[]"
        # A figure that is the call's value is shown again.
        text, picture = await call("ax.set_xlabel('x')\nfig")
        assert text["text"].startswith("<Figure size") and picture["type"] == "image"
        # A figure the code closed, or saved itself and closed, is its own business.
        assert await call("plt.plot([1]); plt.savefig('own.png'); plt.close()") == ""
        assert (tmp_path / "own.png").is_file()

        many = "for i in range(6):\n    plt.figure(); plt.plot([i])"
        text, *pictures = await call(many)
        assert len(pictures) == 4 and "[you are given the first 4 to look at]" in text["text"]
        assert len(session.trace.events_of(ARTIFACT)) == 10

        # What a failing call drew is shown too, with the error.
        with_error = await call("plt.plot([1, 2]); plt.title('Before'); 1 / 0")
        assert "ZeroDivisionError" in with_error and "[figure shown to the user" in with_error
        assert session.trace.events_of(ARTIFACT)[-1].payload["caption"] == "Before"
    finally:
        await repl.aclose()


@pytest.mark.usefixtures("matplotlib_ready")
async def test_a_python_process_the_session_starts_shows_its_figures_too(tmp_path: Path) -> None:
    prepare, _ = _this_python()
    repl = PythonRepl(tmp_path, prepare=prepare, figures_dir=tmp_path / "figures")
    (tmp_path / "plot.py").write_text(
        "import matplotlib.pyplot as plt\nplt.plot([1, 2])\nplt.show()\n"
    )
    try:
        result = await repl.eval(
            "import subprocess, sys\nsubprocess.call([sys.executable, 'plot.py'])"
        )
        assert result.value_repr == "0", result.output
        assert len(repl.take_figures()) == 1
    finally:
        await repl.aclose()


@pytest.mark.usefixtures("matplotlib_ready")
async def test_figures_reach_the_user_whatever_backend_the_code_picks(tmp_path: Path) -> None:
    prepare, _ = _this_python()
    repl = PythonRepl(tmp_path, prepare=prepare, figures_dir=tmp_path / "figures")
    agg = "import matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\n"
    try:
        result = await repl.eval(agg + "plt.plot([1, 2])\nplt.savefig('own.png')")
        assert result.error is None, result.output
        assert len(repl.take_figures()) == 1 and (tmp_path / "own.png").is_file()
        # From then on as with Makker's backend, and so again after a restart.
        await repl.eval("plt.plot([3])")
        assert len(repl.take_figures()) == 2
        await repl.restart()
        await repl.eval(agg + "plt.plot([4])")
        assert len(repl.take_figures()) == 3
    finally:
        await repl.aclose()


@pytest.mark.usefixtures("matplotlib_ready")
async def test_a_stop_while_figures_are_drawn_leaves_none_of_them_open(tmp_path: Path) -> None:
    prepare, _ = _this_python()
    repl = PythonRepl(tmp_path, prepare=prepare, figures_dir=tmp_path / "figures")
    slow = (
        "import time\nimport matplotlib.pyplot as plt\nfrom matplotlib.figure import Figure\n"
        "save = Figure.savefig\nFigure.savefig = lambda *_, **__: time.sleep(60)\n"
        "for i in range(3):\n    plt.figure(); plt.plot([i])"
    )
    try:
        await repl.eval("import matplotlib.pyplot")
        call = asyncio.create_task(repl.eval(slow))
        await asyncio.sleep(1)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert (await repl.eval("Figure.savefig = save\nplt.get_fignums()")).output == "[]"
        assert repl.take_figures() == []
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
    write_config(tmp_path, plugins=("battmo",), python={"enabled": True})
    loaded = load_workspace_config(tmp_path)
    assert loaded.python is True and loaded.plugins == ("battmo",)
    # Unset stays unwritten, so other rewrites of the file do not invent it.
    write_config(tmp_path, plugins=("battmo",))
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
    # Without the base packages, which are a download of their own.
    python, note = ensure_python_env(tmp_path, packages=())
    assert python == env_python(python_env_dir(tmp_path)) and python.exists()
    assert note == f"Made this project's Python environment at {python_env_dir(tmp_path)}."
    assert ensure_python_env(tmp_path) == (python, None)

    repl = PythonRepl(tmp_path)
    try:
        r = await repl.eval("import sys\nsys.prefix")
        assert ".makker" in (r.value_repr or "") and "python-env" in r.value_repr
        # A pip line with nothing to download: it has to reach this environment.
        r = await repl.eval("%pip list")
        assert r.error is None and "pip" in r.output
    finally:
        await repl.aclose()


def test_a_new_environment_gets_the_base_packages_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from makker.python import env

    runs: list[tuple[str, ...]] = []
    install_ok = True

    def uv(_uv: str, *args: str) -> SimpleNamespace:
        runs.append(args)
        if args[0] == "venv":
            python = env_python(Path(args[-1]))
            python.parent.mkdir(parents=True)
            python.touch()
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0 if install_ok else 1, stdout="", stderr="no network")

    monkeypatch.setattr(env, "find_uv", lambda: "uv")
    monkeypatch.setattr(env, "_uv", uv)

    python, note = ensure_python_env(tmp_path / "a")
    assert runs[1] == ("pip", "install", "--python", str(python), *env.BASE_PACKAGES)
    assert note is not None and note.endswith("with numpy, scipy, matplotlib, pandas.")

    # A failed install leaves a working environment, and the model is told.
    install_ok = False
    python, note = ensure_python_env(tmp_path / "b")
    assert python.exists() and "has none of them" in note and "no network" in note


def test_an_environment_whose_seed_failed_is_made_again_at_the_next_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline, uv writes the interpreter and then fails to seed pip into it."""
    from types import SimpleNamespace

    from makker.python import env

    offline = True

    def uv(_uv: str, *args: str) -> SimpleNamespace:
        if args[0] == "venv":
            python = env_python(Path(args[-1]))
            python.parent.mkdir(parents=True)
            python.touch()
            if offline:
                said = "Failed to install seed packages: Failed to fetch pip"
                return SimpleNamespace(returncode=1, stdout="", stderr=said)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(env, "find_uv", lambda: "uv")
    monkeypatch.setattr(env, "_uv", uv)
    with pytest.raises(env.PythonEnvError, match="Failed to fetch pip"):
        ensure_python_env(tmp_path)
    assert not python_env_dir(tmp_path).exists()

    offline = False
    python, note = ensure_python_env(tmp_path)
    assert python.exists() and note is not None and note.endswith("pandas.")


def _uv_as_it_is(runs: list[tuple[str, ...]], wait: float = 0.0):
    """Stand in for uv: it makes an environment, and none over a folder that is there."""
    import time
    from types import SimpleNamespace

    def uv(_uv: str, *args: str) -> SimpleNamespace:
        runs.append(args)
        folder = Path(args[-1])
        if folder.exists():
            said = (
                f"A virtual environment already exists at: {folder}\n\nhint: Use the `--clear` flag"
            )
            return SimpleNamespace(returncode=2, stdout="", stderr=said)
        time.sleep(wait)  # long enough for another maker to come by
        python = env_python(folder)
        python.parent.mkdir(parents=True)
        python.touch()
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    return uv


def test_an_environment_whose_interpreter_is_gone_is_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As after the project was copied from another machine, or its Python was
    removed: the folder is there, and what its interpreter was is not."""
    from makker.python import env

    runs: list[tuple[str, ...]] = []
    monkeypatch.setattr(env, "find_uv", lambda: "uv")
    monkeypatch.setattr(env, "_uv", _uv_as_it_is(runs))
    python, _ = ensure_python_env(tmp_path, packages=())
    python.unlink()
    left = python_env_dir(tmp_path) / "pyvenv.cfg"
    left.write_text("home = /gone\n", encoding="utf-8")

    again, note = ensure_python_env(tmp_path, packages=())

    assert again == python and python.exists() and not left.exists()
    assert note == f"Made this project's Python environment at {python_env_dir(tmp_path)}."


def test_two_sessions_that_start_python_together_make_one_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from makker.python import env

    runs: list[tuple[str, ...]] = []
    monkeypatch.setattr(env, "find_uv", lambda: "uv")
    monkeypatch.setattr(env, "_uv", _uv_as_it_is(runs, wait=0.3))

    with ThreadPoolExecutor(2) as sessions:
        made = list(sessions.map(lambda _: ensure_python_env(tmp_path, packages=()), range(2)))

    python = env_python(python_env_dir(tmp_path))
    # One made it and says so; the other waited and has the same interpreter.
    assert [found for found, _ in made] == [python, python] and len(runs) == 1
    assert sorted(note is None for _, note in made) == [False, True]


async def test_a_call_stopped_while_the_environment_is_made_leaves_it_to_the_next(
    tmp_path: Path,
) -> None:
    """The making goes on in its thread. The next call waits for that one, and
    has what it said of the environment."""
    import asyncio
    import threading

    release, calls = threading.Event(), []

    def prepare(workspace: Path) -> tuple[Path, str | None]:
        calls.append(workspace)
        release.wait(20)
        return Path(sys.executable), "Made this project's Python environment."

    repl = PythonRepl(tmp_path, prepare=prepare)
    try:
        first = asyncio.create_task(repl.eval("1"))
        while not calls:
            await asyncio.sleep(0.01)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(repl.eval("1 + 1"))
        await asyncio.sleep(0.1)
        release.set()
        assert (await second).value_repr == "2"
        assert calls == [tmp_path]
        assert repl.env_note == "Made this project's Python environment."
    finally:
        release.set()
        await repl.aclose()


async def test_run_python_says_why_python_could_not_be_set_up(tmp_path: Path) -> None:
    from makker.python.env import PythonEnvError

    def prepare(_workspace: Path):
        raise PythonEnvError("Python support needs uv to make the project's environment")

    session = _session(tmp_path, PythonRepl(tmp_path, prepare=prepare))
    reply = await _call(make_run_python_tool(session), code="1 + 1")
    assert reply.startswith("ERROR: Python could not be set up for this project")
    # Not the advice for a session that crashed: a reset does not bring uv.
    assert "reset_python" not in reply


async def test_the_next_call_says_that_a_stopped_one_ended_in_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise all the agent sees is that its variables are not defined."""
    import asyncio

    from makker.kernel import kernel as kernel_mod

    monkeypatch.setattr(kernel_mod, "_INTERRUPT_DRAIN_TIMEOUT", 0.5)
    repl = PythonRepl(tmp_path, prepare=lambda _: (Path(sys.executable), None))
    run = make_run_python_tool(_session(tmp_path, repl))
    stubborn = (
        "while True:\n    try:\n        time.sleep(60)\n    except KeyboardInterrupt:\n        pass"
    )
    try:
        await _call(run, code="import time\nkept = 1")
        stopped = asyncio.create_task(_call(run, code=stubborn))
        await asyncio.sleep(0.4)
        stopped.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stopped
        reply = await _call(run, code="kept")
        assert "NameError" in reply and "Python was restarted" in reply
        assert "restarted" not in await _call(run, code="1 + 1")
    finally:
        await repl.aclose()


@pytest.mark.skipif(os.name == "nt", reason="a stand-in for one of Apple's tools")
@pytest.mark.parametrize("tools", [True, False])
def test_uv_does_not_have_a_mac_offer_its_developer_tools(
    tools: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.python import env

    def run(command: list[str], **_: Any) -> SimpleNamespace:
        assert command == ["/usr/bin/xcode-select", "-p"]
        return SimpleNamespace(returncode=0 if tools else 2)

    monkeypatch.setattr(env.sys, "platform", "darwin")
    monkeypatch.setattr(env.subprocess, "run", run)
    with env._quiet_mac() as uv_env:
        if tools:
            assert uv_env is None
        else:
            assert uv_env is not None
            found = shutil.which("install_name_tool", path=uv_env["PATH"])
            assert found and os.readlink(found) == "/usr/bin/true"
            assert uv_env["UV_MANAGED_PYTHON"] == "1"
