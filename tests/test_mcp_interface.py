"""The MCP interface: one session's tools served to another agent.

The server runs in process against a fake kernel (no Julia), through the SDK's
own client, so these exercise the protocol path a real client takes: the tool
list, calls that outlast the wait limit, cancels, and the figure links.
"""

from __future__ import annotations

import asyncio
import io
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import mcp_types as types
import pytest
from mcp import Client

from makker.interfaces.mcp.runtime import (
    TEXT_LIMIT,
    Launch,
    McpRuntime,
    shorten,
)
from makker.interfaces.mcp.server import ProgressRelay, build_server, last_line
from makker.jobs.manager import Jobs
from makker.kernel import EvalResult
from makker.lab.fakes import FakeJulia
from makker.plugins import listing
from makker.session import Session
from makker.session_host import SessionHost
from makker.trace.schema import ARTIFACT, TOOL_CALL, TOOL_RESULT
from makker.user_config import update_user_config


def _runtime(tmp_path: Path, kernel: FakeJulia | None = None, **launch: Any) -> McpRuntime:
    """A runtime whose session wraps a fake kernel."""
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)

    async def start_host() -> SessionHost:
        session = Session.create(julia=kernel or FakeJulia(), state_root=tmp_path)
        # The plugins of the list it starts with are its layers.
        layers = listing.layers(workspace, runtime.entries())
        return SessionHost(session=session, agent=None, plugins=layers)

    runtime = McpRuntime(Launch(workspace=workspace, **launch), start_host=start_host)
    return runtime


def _plugin_folder(root: Path) -> Path:
    """A plugin folder with one guide and a line of hints."""
    (root / "skills" / "tide-tables").mkdir(parents=True)
    (root / "skills" / "tide-tables" / "SKILL.md").write_text(
        "---\nname: tide-tables\ndescription: Read a tide table.\n---\n\nHigh water first.\n",
        encoding="utf-8",
    )
    (root / "plugin.toml").write_text(
        'name = "tides"\ntitle = "Tides"\ndescription = "Work with tide tables."\n'
        'hints = "Heights are in metres above chart datum."\n',
        encoding="utf-8",
    )
    return root


def _text(result: types.CallToolResult) -> str:
    return "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))


class _Gate:
    """A kernel whose eval prints two lines, then blocks until released."""

    def __init__(self) -> None:
        self.started = asyncio.Event()  # the eval has printed and is blocked
        self.release = asyncio.Event()
        self.kernel = FakeJulia(eval_handler=self._eval, stream_chunks=["step 1\n", "step 2\n"])

    async def _eval(self, code: str) -> EvalResult:
        self.started.set()
        await self.release.wait()
        return EvalResult(output=f"done: {code}")


def test_the_server_answers_before_loading_the_agent_stack(tmp_path) -> None:
    # A client gives a server seconds to connect and list its tools. Starting
    # loads no LangChain, and listing loads the tools but not the agent stack.
    code = (
        "import sys, pathlib;"
        "import makker.__main__, makker.interfaces.mcp.cli, makker.interfaces.mcp.server;"
        "loaded=lambda: [m for m in ('langchain_core', 'deepagents') if m in sys.modules];"
        "started=loaded();"
        "from makker.interfaces.mcp import specs; specs.tool_specs(pathlib.Path(sys.argv[1]));"
        "print(started, loaded())"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True
    )
    assert result.stdout.strip() == "[] ['langchain_core']", result.stdout + result.stderr


async def test_connecting_and_listing_tools_start_no_session(tmp_path) -> None:
    # A client starts the server for every session of its own, in any folder, so
    # one that never calls Makker must not cost a Julia process.
    starts = 0

    async def start_host() -> SessionHost:
        nonlocal starts
        starts += 1
        raise RuntimeError("no Julia here")

    runtime = McpRuntime(Launch(workspace=tmp_path), start_host=start_host)
    async with Client(build_server(runtime)) as client:
        listed = (await client.list_tools()).tools
        await asyncio.sleep(0.05)
        idle = starts
        await client.call_tool("run_julia", {"code": "1"})

    assert idle == 0 and starts == 1
    names = [tool.name for tool in listed]
    assert names[:5] == ["run_julia", "reset_julia", "run_python", "reset_python", "plot_julia"]
    assert {"start_job", "list_jobs", "wait_job", "stop_job"} <= set(names)
    assert {"add_plugin", "remove_plugin"} <= set(names)
    assert {"julia_wait", "julia_interrupt", "read_guide"} <= set(names)
    by_name = {tool.name: tool for tool in listed}
    # The id a plot is filed under is the framework's to inject, not the caller's.
    assert "tool_call_id" not in by_name["plot_julia"].input_schema.get("properties", {})


async def test_a_call_runs_in_the_session_and_is_traced(tmp_path) -> None:
    kernel = FakeJulia(answers={"1 + 1": "2"})
    runtime = _runtime(tmp_path, kernel)
    async with Client(build_server(runtime)) as client:
        result = await client.call_tool("run_julia", {"code": "1 + 1"})
        events = [(e.kind, e.payload) for e in runtime.host.session.trace.events_after(0)]

    assert not result.is_error and "2" in _text(result)
    calls = [p for kind, p in events if kind == TOOL_CALL]
    results = [p for kind, p in events if kind == TOOL_RESULT]
    assert calls[-1]["name"] == "run_julia" and calls[-1]["args"] == {"code": "1 + 1"}
    assert results[-1]["tool_call_id"] == calls[-1]["id"]
    assert results[-1]["status"] == "success"


async def test_the_first_result_carries_the_instructions(tmp_path) -> None:
    # Some clients never show their model the server's instructions.
    async with Client(build_server(_runtime(tmp_path))) as client:
        instructions = client.instructions
        first = _text(await client.call_tool("run_julia", {"code": "1"}))
        second = _text(await client.call_tool("run_julia", {"code": "1"}))

    assert instructions and instructions in first
    assert instructions not in second


async def test_failures_come_back_as_error_results(tmp_path) -> None:
    async with Client(build_server(_runtime(tmp_path))) as client:
        unknown = await client.call_tool("no_such_tool", {})
        missing_argument = await client.call_tool("run_julia", {})

    assert unknown.is_error and "no_such_tool" in _text(unknown)
    assert missing_argument.is_error and "run_julia" in _text(missing_argument)


async def test_a_long_call_answers_still_running_and_is_collected_later(tmp_path) -> None:
    gate = _Gate()
    async with Client(build_server(_runtime(tmp_path, gate.kernel, wait=0.2))) as client:
        first = await client.call_tool("run_julia", {"code": "solve()"})
        await gate.started.wait()
        again = await client.call_tool("julia_wait", {})
        gate.release.set()
        done = await client.call_tool("julia_wait", {})
        nothing = await client.call_tool("julia_wait", {})

    assert not first.is_error
    assert "Still running" in _text(first) and "call-1: run_julia" in _text(first)
    assert "Still running" in _text(again)
    # What the code has printed so far comes with the news.
    assert "step 2" in _text(again)
    assert _text(done).startswith("Result of call-1 (run_julia):") and "done: solve()" in _text(
        done
    )
    assert "No call is running" in _text(nothing)


async def test_a_cancelled_call_keeps_running(tmp_path) -> None:
    # A client that times out sends the same cancel a user's stop would, so a
    # cancel must not cost the user a long simulation.
    gate = _Gate()
    async with Client(build_server(_runtime(tmp_path, gate.kernel, wait=30))) as client:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(client.call_tool("run_julia", {"code": "solve()"}), 0.3)
        gate.release.set()
        done = await client.call_tool("julia_wait", {})

    assert "done: solve()" in _text(done)


async def test_an_interrupt_stops_the_running_call(tmp_path) -> None:
    gate = _Gate()
    async with Client(build_server(_runtime(tmp_path, gate.kernel, wait=0.2))) as client:
        await client.call_tool("run_julia", {"code": "forever()"})
        await gate.started.wait()
        stopped = await client.call_tool("julia_interrupt", {})
        idle = await client.call_tool("julia_interrupt", {})
        nothing = await client.call_tool("julia_wait", {})

    assert "Interrupted call-1 (run_julia)" in _text(stopped)
    assert "intact" in _text(stopped) and "step 2" in _text(stopped)
    assert "No code is running" in _text(idle)
    assert "No call is running" in _text(nothing)


async def test_an_interrupt_while_the_session_starts_says_so(tmp_path) -> None:
    started = asyncio.Event()

    async def start_host() -> SessionHost:
        await started.wait()
        raise AssertionError("unreachable")

    runtime = McpRuntime(Launch(workspace=tmp_path, wait=0.2), start_host=start_host)
    async with Client(build_server(runtime)) as client:
        await client.call_tool("run_julia", {"code": "1"})
        stopped = _text(await client.call_tool("julia_interrupt", {}))

    assert "still starting" in stopped and "cannot be interrupted" in stopped


async def test_an_interrupt_passes_over_a_finished_call_nobody_collected(tmp_path) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def evaluate(code: str) -> EvalResult:
        if code == "slow()":
            started.set()
            await release.wait()
        return EvalResult(output=f"done: {code}")

    kernel = FakeJulia(eval_handler=evaluate)
    async with Client(build_server(_runtime(tmp_path, kernel, wait=0.2))) as client:
        with pytest.raises(TimeoutError):  # finishes, but its caller has gone
            await asyncio.wait_for(client.call_tool("run_julia", {"code": "quick()"}), 0.001)
        await client.call_tool("run_julia", {"code": "slow()"})
        await started.wait()
        stopped = await client.call_tool("julia_interrupt", {})

    assert "Interrupted call-2 (run_julia)" in _text(stopped)


def test_serving_is_makker_mcp_serve(capsys, monkeypatch) -> None:
    # `makker mcp` itself manages the servers Makker uses, as other agents' CLIs do.
    from makker.__main__ import main

    with pytest.raises(SystemExit):
        main(["mcp", "serve", "--help"])
    assert "usage: makker mcp serve" in capsys.readouterr().out
    # An agent set up before 0.6.0 still starts `makker mcp`: told where serving went.
    # It gives the program a pipe, or nothing, where a person has a terminal.
    for stdin in (io.StringIO(), None):
        monkeypatch.setattr(sys, "stdin", stdin)
        for old in (["mcp"], ["mcp", "--sim", "jutuldarcy"], ["mcp", "--max-wait", "60"]):
            assert main(old) == 2
            assert "`makker mcp serve`" in capsys.readouterr().err
    assert main(["mcp", "--workspace", ".", "serve"]) == 2
    assert "go after it" in capsys.readouterr().err


def test_a_wait_limit_must_be_positive() -> None:
    from makker.interfaces.mcp.cli import build_parser

    assert build_parser().parse_args(["--max-wait", "30"]).max_wait == 30
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--max-wait", "0"])


async def test_calls_take_turns(tmp_path) -> None:
    # A client may send its calls at once; the session runs them one at a time.
    gate = _Gate()
    runtime = _runtime(tmp_path, gate.kernel, wait=0.2)
    await runtime.start()  # up first, so the later call waits its turn, not for the start
    async with Client(build_server(runtime)) as client:
        first, second = await asyncio.gather(
            client.call_tool("run_julia", {"code": "a()"}),
            client.call_tool("run_julia", {"code": "b()"}),
        )
        gate.release.set()
        results = [_text(await client.call_tool("julia_wait", {})) for _ in range(2)]

    waiting = _text(second) if "call-2" in _text(second) else _text(first)
    assert "Waiting for an earlier call to finish (call-1: run_julia" in waiting
    assert "done: a()" in results[0] and "done: b()" in results[1]


async def test_a_failed_start_is_reported_then_tried_again(tmp_path) -> None:
    attempts = 0

    async def start_host() -> SessionHost:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("Julia is not installed")
        session = Session.create(julia=FakeJulia(answers={"1": "1"}), state_root=tmp_path)
        return SessionHost(session=session, agent=None)

    runtime = McpRuntime(Launch(workspace=tmp_path), start_host=start_host)
    async with Client(build_server(runtime)) as client:
        failed = await client.call_tool("run_julia", {"code": "1"})
        retried = await client.call_tool("run_julia", {"code": "1"})

    assert failed.is_error and "Julia is not installed" in _text(failed)
    assert not retried.is_error and attempts == 2


async def test_a_plugin_change_that_could_not_be_applied_keeps_its_answer_and_is_tried_again(
    tmp_path, monkeypatch
) -> None:
    from makker.julia import requirements

    monkeypatch.setattr(requirements, "julia_on_machine", lambda: False)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plugin = _plugin_folder(tmp_path / "tides")
    runtime = McpRuntime(Launch(workspace=workspace))
    async with Client(build_server(runtime)) as client:
        await client.call_tool("list_jobs", {})  # the session is up
        apply, failed = runtime.host.apply_plugins, []

        async def fail_once() -> None:
            if not failed:
                failed.append(True)
                raise RuntimeError("the servers did not start")
            await apply()

        monkeypatch.setattr(runtime.host, "apply_plugins", fail_once)
        added = await client.call_tool("add_plugin", {"name": str(plugin)})
        before = _text(await client.call_tool("read_guide", {}))
        later = _text(await client.call_tool("record_attempt", {"rationale": "baseline"}))
        after = _text(await client.call_tool("read_guide", {}))

    # The tool's own answer comes back, with what waits.
    assert not added.is_error and _text(added).startswith("Added Tides.")
    assert (
        "The session's plugins changed, which its tools do not have yet: the servers "
        "did not start. The next call tries again."
    ) in _text(added)
    # The next call that takes its turn in the session applies it.
    assert "tide-tables" not in before and "do not have yet" not in later
    assert "- tide-tables: Read a tide table." in after


async def test_a_folder_without_a_simulator_is_served(tmp_path, monkeypatch) -> None:
    # As a session of Makker's own there: no simulator, and plugins added as the
    # work needs them. The real start, on a machine without Julia.
    from makker.julia import requirements

    monkeypatch.setattr(requirements, "julia_on_machine", lambda: False)
    update_user_config(job_cores=3)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plugin = _plugin_folder(tmp_path / "tides")
    runtime = McpRuntime(Launch(workspace=workspace))
    async with Client(build_server(runtime)) as client:
        told = client.instructions or ""
        await client.call_tool("list_jobs", {})  # the first result repeats the instructions
        before = _text(await client.call_tool("read_guide", {}))
        added = _text(await client.call_tool("add_plugin", {"name": str(plugin)}))
        after = _text(await client.call_tool("read_guide", {}))
        guide = _text(await client.call_tool("read_guide", {"name": "tide-tables"}))
        julia = await client.call_tool("run_julia", {"code": "1"})
        removed = _text(await client.call_tool("remove_plugin", {"name": str(plugin)}))
        gone = _text(await client.call_tool("read_guide", {}))
        session = runtime.host.session
        # A REPL call is the other agent's to wait for, so it is no job here.
        assert session.jobs.eval_wait is None
        assert session.jobs.cores == 3

    assert f"one persistent session in {workspace}" in told and "`add_plugin`" in told
    assert "- plotting-basics:" in told and "- plotting-basics:" in before
    assert "tide-tables" not in before
    # What the plugin says is in the reply, and its guides are there at once.
    assert added.startswith("Added Tides.") and "Heights are in metres" in added
    assert "From your next turn" not in added
    assert "- tide-tables: Read a tide table." in after and "High water first." in guide
    assert julia.is_error and "this machine has no Julia" in _text(julia)
    assert "`makker setup`" in _text(julia)
    assert removed.startswith("Removed") and "tide-tables" not in gone


def _unreadable_config(workspace: Path) -> str:
    """Give ``workspace`` a config that is no TOML; the line that says so."""
    path = workspace / ".makker" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text('plugins = ["tides"\n', encoding="utf-8")
    return f"{path} is not valid TOML: Unclosed array (at end of document)"


def test_makker_mcp_serve_says_that_the_folders_config_cannot_be_read_and_leaves(
    tmp_path, capsys
) -> None:
    from makker.__main__ import main

    said = _unreadable_config(tmp_path / "ws")
    serve = ["mcp", "serve", "--workspace", str(tmp_path / "ws"), "--state-home", str(tmp_path)]
    assert main(serve) == 2
    assert capsys.readouterr().err == f"error: {said}.\n"


async def test_a_folder_named_later_whose_config_cannot_be_read_is_answered_with_the_line(
    tmp_path,
) -> None:
    said = _unreadable_config(tmp_path / "ws")
    runtime = McpRuntime(Launch(workspace=tmp_path, unplaced=True))
    async with Client(build_server(runtime)) as client:
        named = await client.call_tool("open_folder", {"path": str(tmp_path / "ws")})
        called = await client.call_tool("list_jobs", {})

    assert named.is_error and _text(named) == f"ERROR: {said}."
    assert called.is_error and _text(called) == f"ERROR: {said}."


async def test_the_instructions_carry_what_the_folders_plugins_say(tmp_path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plugin = _plugin_folder(tmp_path / "tides")
    listing.save_project(workspace, (listing.entry_for(str(plugin), workspace),))
    async with Client(build_server(McpRuntime(Launch(workspace=workspace)))) as client:
        told = client.instructions or ""

    assert "## Tides" in told and "Heights are in metres above chart datum." in told
    assert "- tide-tables: Read a tide table." in told


async def test_the_home_folder_is_not_served(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    async with Client(build_server(McpRuntime(Launch(workspace=tmp_path)))) as client:
        told = client.instructions or ""
        failed = await client.call_tool("run_julia", {"code": "1"})
        home = await client.call_tool("open_folder", {"path": str(tmp_path)})

    assert "is not used as one" in told and "`open_folder`" in told
    assert failed.is_error and "is not used as one" in _text(failed)
    # Naming the home folder again opens nothing.
    assert home.is_error and "is not used as one" in _text(home)


async def test_a_server_started_in_a_plugins_folder_asks_for_the_folder(
    tmp_path, monkeypatch
) -> None:
    # Some clients start a plugin's server in the plugin's folder and say nothing
    # of where their user works, so the model names the folder.
    monkeypatch.setattr("makker.paths._workspace_root_override", None)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runtime = _runtime(tmp_path)
    workspace = runtime.launch.workspace.resolve()
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    runtime.launch = Launch(workspace=plugin, unplaced=True)
    async with Client(build_server(runtime)) as client:
        told = client.instructions or ""
        refused = await client.call_tool("read_guide", {})
        relative = await client.call_tool("open_folder", {"path": "ws"})
        opened = _text(await client.call_tool("open_folder", {"path": str(workspace)}))
        guides = await client.call_tool("read_guide", {})
        again = await client.call_tool("open_folder", {"path": str(workspace)})
        moved = await client.call_tool("open_folder", {"path": str(plugin)})

    assert "`open_folder`" in told and "session in" not in told
    assert refused.is_error and "`open_folder`" in _text(refused)
    assert relative.is_error
    # The reply says what holds in the folder, as the instructions would have.
    assert opened.startswith(f"Makker works in {workspace}.")
    assert f"session in {workspace}" in opened
    assert not guides.is_error and "- plotting-basics:" in _text(guides)
    assert not again.is_error
    assert moved.is_error and "stays there" in _text(moved)
    assert not (plugin / ".makker").exists()


def test_a_plugins_own_folder_is_told_from_the_users(tmp_path, monkeypatch) -> None:
    from makker.interfaces.mcp.cli import _a_plugins_own

    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path / "plugin"))
    assert not _a_plugins_own(tmp_path.resolve())  # started where the user works
    monkeypatch.setenv("PLUGIN_ROOT", str(tmp_path))
    assert _a_plugins_own(tmp_path.resolve())

    # A client that sets neither: Makker's own plugin is known by its files.
    monkeypatch.delenv("PLUGIN_ROOT")
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT")
    repo = Path(__file__).resolve().parents[1]
    assert _a_plugins_own(repo / "plugins" / "makker")
    # A project whose .mcp.json starts Makker is where its user works.
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy(repo / "plugins" / "makker" / ".mcp.json", project / ".mcp.json")
    assert not _a_plugins_own(project)


async def test_the_plugin_that_named_the_server_is_on_in_the_folder(tmp_path, monkeypatch) -> None:
    # A user who installed a simulator's plugin in their agent works with that
    # simulator: the folder's session has it without an `add_plugin` call.
    from makker.interfaces.mcp.cli import _named_plugin
    from makker.plugins.finding import BUNDLED_DIR
    from makker.workspace import load_workspace_config

    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    repo = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(repo / "plugins" / "makker"))
    assert _named_plugin() is None  # Makker's own plugin brings no other
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(BUNDLED_DIR / "opm"))
    assert _named_plugin() == "opm"

    runtime = _runtime(tmp_path)
    workspace = runtime.launch.workspace
    runtime.launch = Launch(workspace=workspace, plugin="opm")
    async with Client(build_server(runtime)) as client:
        # Connecting changes nothing in the folder; the first call does.
        assert not (workspace / ".makker").exists()
        guides = _text(await client.call_tool("read_guide", {}))
    assert load_workspace_config(workspace).plugins == ("opm",)
    assert "- opm-flow-running:" in guides
    # What the model is told about the folder is said again, with the plugin in it.
    assert "## OPM Flow" in guides


def test_a_projects_folder_does_not_stand_in_for_the_plugin_that_named_the_server(
    tmp_path,
) -> None:
    # A cloned project can carry a folder with a known plugin's name: it goes on the
    # list, as with `--plugin`, but naming it is no yes to what it brings. Its path is.
    from makker.plugins import finding
    from makker.plugins import folder as plugin_folder

    runtime = _runtime(tmp_path)
    workspace = runtime.launch.workspace
    root = finding.project_plugins_dir(workspace) / "darcy"
    (root / "julia_env").mkdir(parents=True)
    (root / "julia_env" / "Project.toml").write_text("[deps]\n", encoding="utf-8")
    (root / "plugin.toml").write_text(
        'name = "darcy"\n[julia]\npackage = "Darcy"\n', encoding="utf-8"
    )

    def darcy() -> plugin_folder.PluginFolder:
        (folder,) = finding.load(["darcy"], workspace).folders
        return folder

    assert darcy().held_back
    runtime.launch = Launch(workspace=workspace, plugin="darcy")
    runtime._use_named_plugin()
    assert listing.project_list(workspace) == ("darcy",)
    assert darcy().held_back
    listing.save_project(workspace, ())
    listing.put_on(workspace, [str(root)])
    assert not darcy().held_back and darcy().julia_env is not None


async def test_a_job_runs_beside_the_calls(tmp_path, monkeypatch) -> None:
    from makker.agent import job_tools

    monkeypatch.setattr(job_tools, "A_MOMENT", 0.0)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    jobs = Jobs(workspace, session_id="s1")

    async def start_host() -> SessionHost:
        session = Session.create(julia=FakeJulia(), state_root=tmp_path)
        session.jobs = jobs
        return SessionHost(session=session, agent=None)

    runtime = McpRuntime(Launch(workspace=workspace, wait=1.0), start_host=start_host)
    sleeps = f'"{sys.executable}" -c "import time; time.sleep(60)"'
    quick = f'"{sys.executable}" -c "print(1)"'
    try:
        async with Client(build_server(runtime)) as client:
            await client.call_tool("start_job", {"command": quick})
            await jobs.wait(["job-1"], 20.0)
            started = _text(await client.call_tool("start_job", {"command": sleeps}))
            waited = _text(await client.call_tool("wait_job", {"job_id": "job-2", "seconds": 600}))
            ran = await client.call_tool("run_julia", {"code": "1 + 1"})
    finally:
        await jobs.aclose()

    # That a job ended is said once, with the call that comes next.
    assert started.startswith("Started job-2")
    assert "Jobs that ended" in started and "job-1  done" in started
    # A job's own wait ends before the client's would, so the reply is how far it is.
    assert "job-2" in waited and "running" in waited and "Still running" not in waited
    assert "Jobs that ended" not in waited + _text(ran) and not ran.is_error


async def test_a_job_is_listed_and_stopped_while_a_repl_call_runs(tmp_path) -> None:
    """The job tools touch no REPL, so they take no turn behind one that is busy."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    jobs = Jobs(workspace, session_id="s1")
    gate = _Gate()

    async def start_host() -> SessionHost:
        session = Session.create(julia=gate.kernel, state_root=tmp_path)
        session.jobs = jobs
        return SessionHost(session=session, agent=None)

    runtime = McpRuntime(Launch(workspace=workspace, wait=1.0), start_host=start_host)
    sleeps = f'"{sys.executable}" -c "import time; time.sleep(60)"'
    try:
        async with Client(build_server(runtime)) as client:
            await client.call_tool("start_job", {"command": sleeps})
            await client.call_tool("run_julia", {"code": "solve()"})  # still running
            await gate.started.wait()
            listed = _text(await client.call_tool("list_jobs", {}))
            stopped = _text(await client.call_tool("stop_job", {"job_id": "job-1"}))
            # The code is what an interrupt stops, whatever else was called since.
            interrupted = _text(await client.call_tool("julia_interrupt", {}))
    finally:
        await jobs.aclose()

    assert "job-1  running" in listed and "Still running" not in listed
    assert stopped.startswith("Stopped.\njob-1  stopped")
    assert "Interrupted call-2 (run_julia)" in interrupted


async def test_a_tool_the_session_lacks_says_why(tmp_path) -> None:
    # The client's list is every tool a session can have; this one has no
    # Python REPL and keeps no jobs.
    async with Client(build_server(_runtime(tmp_path))) as client:
        python = await client.call_tool("run_python", {"code": "1"})
        jobs = await client.call_tool("list_jobs", {})

    assert python.is_error and "has no `run_python`: the Python REPL is turned off" in _text(python)
    assert jobs.is_error and "has no `list_jobs`: jobs are turned off" in _text(jobs)


async def test_guides_are_listed_and_read(tmp_path) -> None:
    runtime = _runtime(tmp_path, plugins=("jutuldarcy",))
    async with Client(build_server(runtime)) as client:
        assert "jutuldarcy-overview" in (client.instructions or "")
        listing = _text(await client.call_tool("read_guide", {}))
        # An agent reads a guide before it writes code, so that starts Julia.
        async with asyncio.timeout(30):
            while runtime.host is None:
                await asyncio.sleep(0.01)
        guide = _text(await client.call_tool("read_guide", {"name": "jutuldarcy-overview"}))
        unknown = _text(await client.call_tool("read_guide", {"name": "nope"}))
        # Once the session is up, a guide read is in the trace like any call, so
        # a transcript shows whether the other agent consulted the guides.
        await client.call_tool("run_julia", {"code": "1"})
        await client.call_tool("read_guide", {"name": "plotting-basics"})
        traced = [e.payload for e in runtime.host.session.trace.events_of(TOOL_CALL)]

    assert traced[-1]["name"] == "read_guide"
    assert traced[-1]["args"] == {"name": "plotting-basics"}
    # Including the read that started the session, made before there was a trace.
    assert [(call["name"], call["args"]) for call in traced[:2]] == [
        ("read_guide", {}),
        ("read_guide", {"name": "jutuldarcy-overview"}),
    ]
    assert "- jutuldarcy-overview:" in listing and "- plotting-basics:" in listing
    assert "JutulDarcy" in guide and "skills" in guide  # the text, then where its files are
    assert "no guide named 'nope'" in unknown and "- jutuldarcy-overview:" in unknown


def test_long_text_reaches_the_client_as_its_start_and_end(tmp_path) -> None:
    path = tmp_path / "tool-results" / "call.txt"
    text = "a" * TEXT_LIMIT + "MIDDLE" + "z" * TEXT_LIMIT

    short = shorten(text, path)

    assert len(short) < TEXT_LIMIT and short.startswith("aaa") and short.endswith("zzz")
    assert "MIDDLE" not in short and str(path) in short
    assert path.read_text(encoding="utf-8") == text
    assert shorten("brief", path) == "brief"
    blocks = shorten([{"type": "text", "text": text}, {"type": "image", "base64": "x"}], path)
    assert len(blocks[0]["text"]) < TEXT_LIMIT and blocks[1] == {"type": "image", "base64": "x"}


async def test_progress_carries_the_last_line_of_output(monkeypatch) -> None:
    import makker.interfaces.mcp.server as server

    monkeypatch.setattr(server, "PROGRESS_INTERVAL", 0.01)
    seen: list[str] = []

    async def report(_progress: float, _total: float | None, message: str | None) -> None:
        seen.append(message or "")

    relay = ProgressRelay(report)
    relay.write("Step 1\nStep ")
    relay.write("2 of 10\r\x1b[2KStep 3 of 10\n\n")
    async with asyncio.timeout(5):
        while not seen:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)  # a few more ticks, with nothing new to send
    relay.close()

    # Only what is new is sent: the last line that says something.
    assert seen == ["Step 3 of 10"]
    assert last_line("") == ""


async def test_figure_links_open_only_with_their_key(tmp_path) -> None:
    from makker.interfaces.mcp.pages import Pages

    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    session.web_plot_secret, session.web_plot_port = "s3cret", 1
    host = SessionHost(session=session, agent=None)
    pages = Pages(lambda: host)
    try:
        base = await pages.base_url()
        page = f"/popout/{session.session_id}?route=fig&w=600&h=400"
        async with httpx.AsyncClient() as http:
            opened = await http.get(base + page)
            followed = await http.get(base + page + "&follow=1")
            drawn = f"/popout/{session.session_id}/drawn?route=fig"
            before = (await http.get(base + drawn)).json()
            session.trace.append(ARTIFACT, {"slot": "fig", "size_px": [640, 480]})
            after = (await http.get(base + drawn)).json()
            keyless = await http.get(base.rsplit("/", 1)[0] + page)
            other_session = await http.get(f"{base}/popout/2020-01-01-0000-0000?route=fig&w=1&h=1")
            other_host = await http.get(base + page, headers={"Host": "evil.example"})
    finally:
        await pages.aclose()
        session.finalize()

    assert opened.status_code == 200
    # The page frames the live figure under the same key, at the plot's own secret.
    assert f"{pages.prefix}/live/{session.session_id}/s3cret/viz/fig" in opened.text
    # Nothing else refreshes a page opened from a link, so with `follow` it asks
    # which drawing of its plot is current, and loads the new one when that changes.
    assert pages.prefix + drawn in followed.text and drawn not in opened.text
    assert before == {"drawn": None, "size": None}
    assert after["drawn"] > 0 and after["size"] == [640, 480]
    assert keyless.status_code == 404
    assert other_session.status_code == 404
    assert other_host.status_code == 403


async def test_a_page_server_that_cannot_start_is_tried_again(monkeypatch) -> None:
    import socket

    from makker.interfaces.mcp.pages import Pages

    bind = socket.socket.bind
    failures = iter([OSError("no ports left")])

    def bind_once_failing(sock: socket.socket, address: Any) -> None:
        if (error := next(failures, None)) is not None:
            raise error
        bind(sock, address)

    monkeypatch.setattr(socket.socket, "bind", bind_once_failing)
    pages = Pages(lambda: None)
    try:
        with pytest.raises(OSError):
            await pages.base_url()
        assert (await pages.base_url()).endswith(pages.prefix)
    finally:
        await pages.aclose()


async def test_a_kill_ends_a_build_and_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    from makker.interfaces.mcp import server

    done: list[str] = []

    class _Runtime:
        async def aclose(self) -> None:
            done.append("session closed")

    monkeypatch.setattr("makker.julia.run.stop_running", lambda: done.append("build ended"))
    monkeypatch.setattr(server.os, "_exit", lambda code: done.append(f"exit {code}"))
    await server._terminate(_Runtime())
    assert done == ["build ended", "session closed", "exit 0"]
