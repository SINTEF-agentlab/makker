"""The MCP servers a user adds: their config, their tools, and how a session uses them."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import threading
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

import mcp_fixture_server
from makker.agent.approval import (
    ApprovalPolicy,
    always_allow_label,
    build_resume_payload,
    interrupt_on_config,
)
from makker.lab.fakes import FakeJulia, make_scripted_model, scripted_final
from makker.mcp_servers import (
    CONNECTED,
    FAILED,
    NOT_CONFIGURED,
    OFF,
    McpConfigError,
    ServerEntry,
    ServerStatus,
    add_server,
    disabled_servers,
    entry_problems,
    expand,
    load_servers,
    mcp_tool_name,
    read_servers,
    remove_server,
    set_server_enabled,
    split_tool_name,
    start_notes,
    user_config_file,
)
from makker.session import Session
from makker.session_host import SessionHost
from makker.settings_files import SettingsFileError
from makker.tool_labels import activity_summary, tool_label
from makker.trace import schema

FIXTURE = Path(mcp_fixture_server.__file__)


# ---------------------------------------------------------------------------
# Config


def _write(path: Path, servers: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


def test_a_file_is_read_as_every_readme_prints_it(tmp_path: Path) -> None:
    assert read_servers(tmp_path / "missing.json") == {}
    flat = tmp_path / "flat.json"
    flat.write_text(json.dumps({"a": {"command": "x"}}), encoding="utf-8")
    assert read_servers(flat) == {"a": {"command": "x"}}
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(SettingsFileError, match="not valid JSON"):
        read_servers(bad)
    # Notepad's UTF-8 carries a BOM; PowerShell 5's `>` writes UTF-16.
    flat.write_text(json.dumps({"a": {"command": "x"}}), encoding="utf-8-sig")
    assert read_servers(flat) == {"a": {"command": "x"}}
    flat.write_text(json.dumps({"a": {"command": "x"}}), encoding="utf-16")
    with pytest.raises(SettingsFileError, match="cannot be read"):
        read_servers(flat)


def test_a_folders_entry_for_makker_itself_is_skipped(tmp_path: Path) -> None:
    # The .mcp.json docs/mcp.md suggests, for other agents to reach Makker, and the
    # one it suggested before 0.6.0.
    own = {"type": "stdio", "command": "makker", "args": ["mcp", "serve"]}
    old = {"type": "stdio", "command": "makker", "args": ["mcp"]}
    _write(tmp_path / ".mcp.json", {"makker": own, "was": old, "other": {"command": "x"}})
    assert [e.name for e in load_servers(tmp_path)] == ["other"]


def test_a_later_file_replaces_a_server_whole(tmp_path: Path) -> None:
    _write(user_config_file(), {"a": {"command": "user-a"}, "b": {"command": "user-b"}})
    launch = _write(tmp_path / "launch.json", {"b": {"url": "https://example.com/mcp"}})
    entries = {e.name: e for e in load_servers(tmp_path, launch=[launch])}
    assert entries["a"].origin == "user" and entries["a"].config == {"command": "user-a"}
    assert entries["b"].origin == "launch" and entries["b"].config == {
        "url": "https://example.com/mcp"
    }
    with pytest.raises(McpConfigError, match="no such MCP config file"):
        load_servers(tmp_path, launch=[tmp_path / "nope.json"])


def test_add_remove_and_turn_off(tmp_path: Path) -> None:
    add_server("time", {"command": "some-server", "args": ["--stdio"]})
    assert read_servers(user_config_file()) == {
        "time": {"command": "some-server", "args": ["--stdio"]}
    }
    set_server_enabled("time", False)
    assert disabled_servers() == {"time"}
    assert [e.enabled for e in load_servers(tmp_path)] == [False]
    set_server_enabled("time", True)
    assert disabled_servers() == frozenset()
    assert remove_server("time") and not remove_server("time")
    with pytest.raises(McpConfigError, match="needs a command"):
        add_server("empty", {})
    with pytest.raises(McpConfigError, match="server name"):
        add_server("two__parts", {"command": "x"})


def test_an_entry_says_what_is_wrong_with_it() -> None:
    assert entry_problems({"command": "x", "args": ["a"], "env": {"K": "v"}}) == []
    assert entry_problems({"type": "http", "url": "https://x"}) == []
    assert entry_problems({"command": "x", "url": "https://x"}) == ["has both a command and a url"]
    assert entry_problems({"url": "ftp://x"}) == ["url must start with http:// or https://"]
    assert entry_problems({"command": "x", "args": "a b"}) == ["args must be a list of strings"]
    assert entry_problems({"type": "pipe", "command": "x"})[0].startswith("unknown type")


def test_variables_expand_and_a_program_starts_in_the_workspace(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("TOKEN", "secret")
    entry = ServerEntry(
        "s",
        {
            "command": "${ROOT}/bin/run",
            "args": ["--dir", "${MAKKER_WORKSPACE}", "${MISSING:-fallback}"],
            "env": {"KEY": "${TOKEN}"},
        },
        variables={"ROOT": "/plugins/s"},
    )
    config = expand(entry, tmp_path)
    assert config["command"] == "/plugins/s/bin/run"
    assert config["args"] == ["--dir", str(tmp_path), "fallback"]
    assert config["env"] == {"KEY": "secret"}
    assert config["cwd"] == str(tmp_path)
    assert expand(ServerEntry("s", {"command": "x", "cwd": "sub"}), tmp_path)["cwd"] == str(
        tmp_path / "sub"
    )
    assert "cwd" not in expand(ServerEntry("r", {"url": "https://x/${TOKEN}"}), tmp_path)
    with pytest.raises(McpConfigError, match=r"\$\{NOPE\} is not set"):
        expand(ServerEntry("s", {"command": "x", "env": {"K": "${NOPE}"}}), tmp_path)


def test_tool_names_carry_their_server() -> None:
    assert mcp_tool_name("viewer", "render") == "mcp__viewer__render"
    assert mcp_tool_name("my server.v2", "get.thing") == "mcp__my_server_v2__get_thing"
    # Two tools whose names differ only in what a tool name cannot have.
    both = ["get.data", "get_data"]
    assert mcp_tool_name("s", "get_data", both) == "mcp__s__get_data"
    assert mcp_tool_name("s", "get.data", both) not in ("mcp__s__get_data", "mcp__s__get.data")
    long = mcp_tool_name("server", "x" * 100)
    assert len(long) == 64 and long.startswith("mcp__server__x")
    assert mcp_tool_name("server", "x" * 100 + "a") != long
    assert split_tool_name(long)[0] == "server"
    assert split_tool_name("mcp__a__b__c") == ("a", "b__c")
    assert split_tool_name("run_julia") is None


def test_labels_name_the_server() -> None:
    assert tool_label("mcp__viewer__render") == "viewer: render"
    names = ["read_file", "mcp__viewer__a", "mcp__viewer__b", "mcp__time__now", "mcp__viewer__a"]
    assert activity_summary(names) == "Read a file, used viewer 3 times, used time"


def test_a_status_line_and_its_note() -> None:
    ok = ServerStatus("viewer", "user", "stdio", CONNECTED, tools=("a", "b"))
    off = ServerStatus("t", "user", "stdio", OFF)
    unset = ServerStatus("g", "user", "http", NOT_CONFIGURED, detail="${GITHUB_TOKEN} is not set")
    assert ok.line() == "viewer: 2 tools"
    assert ServerStatus.from_payload(unset.payload()) == unset
    assert start_notes([ok, off, unset]) == [
        "MCP server g: not configured (${GITHUB_TOKEN} is not set)"
    ]


# ---------------------------------------------------------------------------
# Approval


def test_mcp_tools_ask_outside_auto_mode_and_one_server_can_be_allowed() -> None:
    ask = ApprovalPolicy("ask")
    assert ask.needs_approval("mcp__viewer__render", {})
    assert ApprovalPolicy("workspace").needs_approval("mcp__viewer__render", {})
    assert not ApprovalPolicy("auto").needs_approval("mcp__viewer__render", {})
    assert not ask.needs_approval("run_julia", {})

    one = {"action_requests": [{"name": "mcp__viewer__render", "args": {}}]}
    both = {"action_requests": [*one["action_requests"], {"name": "mcp__time__now", "args": {}}]}
    assert ask.always_allow_offer(one) == {"mcp:viewer"}
    assert ask.always_allow_offer(both) == frozenset()
    ask.allow("mcp:viewer")
    assert not ask.needs_approval("mcp__viewer__render", {})
    assert ask.needs_approval("mcp__time__now", {})
    assert ask.allowlist == {"mcp:viewer"}
    assert not ApprovalPolicy("ask", allowed_servers=["viewer"]).needs_approval(
        "mcp__viewer__x", {}
    )

    gated = interrupt_on_config(ask, tools=["run_julia", "mcp__viewer__render"])
    assert "run_julia" not in gated
    said = gated["mcp__viewer__render"]["description"](None, {}, None)
    assert said == "Call render on the viewer MCP server."
    assert always_allow_label({"mcp:viewer"}) == "viewer"
    assert always_allow_label({"file_edits"}) == "file edits in this workspace"
    # Allowed by the name the user knows; the gate reads the name in the tool's.
    assert not ApprovalPolicy("ask", allowed_servers=["my.srv"]).needs_approval(
        "mcp__my_srv__x", {}
    )


def test_a_lasting_allow_is_for_the_users_own_server_and_the_same_program(
    tmp_path: Path,
) -> None:
    """``makker mcp allow viewer`` covers the user's viewer, not a folder's server of
    that name; a session's allow lasts while the program it was given to does."""
    from makker.mcp_servers import ORIGIN_PROJECT, lasting_allows, set_server_allowed

    set_server_allowed("viewer", True)
    mine = ServerStatus("viewer", "user", "stdio", CONNECTED, digest="a")
    theirs = ServerStatus("viewer", ORIGIN_PROJECT, "stdio", CONNECTED, digest="b")
    assert lasting_allows([mine]) == ["viewer"]
    assert lasting_allows([theirs]) == []

    policy = ApprovalPolicy("ask", allowed_servers=lasting_allows([mine]))
    policy.allow("mcp:other")
    policy.reset_servers(keep=["other"], lasting=lasting_allows([theirs]))
    assert policy.needs_approval("mcp__viewer__delete_all", {})
    assert not policy.needs_approval("mcp__other__x", {})
    policy.reset_servers(keep=[], lasting=[])
    assert policy.needs_approval("mcp__other__x", {})


# ---------------------------------------------------------------------------
# The hub, against a server in this process


def _in_process(entry, config, log_file):
    return mcp_fixture_server.build()


def _session(tmp_path: Path) -> Session:
    return Session.create(julia=FakeJulia(), state_root=tmp_path / "state")


async def _hub(tmp_path: Path, entries, transport=_in_process, budget: float = 30.0):
    from makker.agent.mcp_tools import McpHub

    hub = McpHub(
        entries, workspace=tmp_path, log_dir=tmp_path / "logs", transport=transport, budget=budget
    )
    await hub.ready()
    return hub


async def test_each_server_ends_up_with_a_state_of_its_own(tmp_path: Path) -> None:
    hub = await _hub(
        tmp_path,
        [
            ServerEntry("fixture", {"command": "unused"}),
            ServerEntry("off", {"command": "x"}, enabled=False),
            ServerEntry("unset", {"command": "x", "env": {"K": "${NOT_SET_ANYWHERE}"}}),
            ServerEntry("bad", {"command": "x", "url": "https://x"}),
            ServerEntry("fixture.", {"command": "unused"}),  # same tool names as "fixture"
        ],
    )
    try:
        states = {s.name: (s.state, s.detail) for s in hub.statuses}
        assert states["fixture"][0] == CONNECTED
        assert states["off"] == (OFF, "")
        assert states["unset"] == (NOT_CONFIGURED, "${NOT_SET_ANYWHERE} is not set")
        assert states["bad"] == (FAILED, "has both a command and a url")
        assert states["fixture."] == (FAILED, "its tool names would clash with fixture's")
        [layer] = hub.plugins()
        assert layer.name == "mcp:fixture"
        assert layer.hints == "## fixture (MCP server)\n\nUse echo to repeat text."
        status = hub.statuses[0]
        assert "echo" in status.tools and status.server and status.server.startswith("fixture")
    finally:
        await hub.aclose()


async def _call(tool, args: dict, call_id: str = "c1"):
    return await tool.ainvoke({"type": "tool_call", "id": call_id, "name": tool.name, "args": args})


async def test_results_are_shaped_for_every_model_and_surface(tmp_path: Path) -> None:
    hub = await _hub(tmp_path, [ServerEntry("fixture", {"command": "unused"})])
    session = _session(tmp_path)
    try:
        tools = {t.name: t for t in (f(session) for f in hub.plugins()[0].tools)}

        text = await _call(tools["mcp__fixture__echo"], {"text": "hi"})
        assert (text.content, text.status) == ("hi", "success")  # a string, so it can move

        failed = await _call(tools["mcp__fixture__broken"], {})
        assert failed.status == "error" and "broken" in failed.content
        refused = await _call(tools["mcp__fixture__refuses"], {})
        assert refused.status == "error" and "unknown field: colour" in refused.content

        numbers = await _call(tools["mcp__fixture__numbers"], {})
        assert json.loads(numbers.content) == {"one": 1, "two": 2}
        assert numbers.artifact == {"structured_content": {"one": 1, "two": 2}}

        picture = await _call(tools["mcp__fixture__picture"], {}, call_id="p1")
        note, image = picture.content
        assert note["text"].startswith("[picture shown to the user, saved at ")
        from PIL import Image

        shrunk = Image.open(io.BytesIO(base64.b64decode(image["base64"])))
        assert max(shrunk.size) == 1024  # the model's copy; the saved one is whole
        [artifact] = [e for e in session.trace.iter_events() if e.kind == schema.ARTIFACT]
        assert artifact.payload["kind"] == "step"  # beside its call
        assert artifact.payload["tool_call_id"] == "p1"
        assert artifact.payload["size_px"] == [2000, 1000]
        assert artifact.payload["caption"] == "fixture: picture"
        assert (session.output_dir / artifact.payload["path"]).is_file()
    finally:
        await hub.aclose()


async def test_a_server_can_offer_only_some_tools_and_reports_progress_live(
    tmp_path: Path,
) -> None:
    """An entry's ``tools`` names the ones the agent gets; a call's progress is that
    call's live output, as Julia's output is."""
    from makker.agent.tools import tool_output_writer

    hub = await _hub(tmp_path, [ServerEntry("fixture", {"command": "x", "tools": ["count"]})])
    try:
        [status] = hub.statuses
        assert status.tools == ("count",) and 0 < status.tokens < 200
        [tool] = [factory(_session(tmp_path)) for factory in hub.plugins()[0].tools]
        lines: list[str] = []
        token = tool_output_writer.set(lines.append)
        try:
            result = await _call(tool, {"to": 3})
        finally:
            tool_output_writer.reset(token)
        assert result.content == "counted"
        assert lines == ["step 1 (1/3)\n", "step 2 (2/3)\n", "step 3 (3/3)\n"]
    finally:
        await hub.aclose()
    assert entry_problems({"command": "x", "tools": "count"}) == [
        'tools must be a list of tool names ("*" for all)'
    ]


def test_a_picture_type_from_a_server_cannot_choose_where_it_is_saved(tmp_path: Path) -> None:
    from makker.agent.pictures import save_picture

    session = _session(tmp_path)
    rel = save_picture(
        session, b"x", mime="image/x\\..\\..\\evil.bat\x00", caption="c", tool_call_id=None
    )
    assert rel.startswith("artifacts/") and rel.endswith(".xevilbat")
    assert (session.output_dir / rel).is_file()


def test_a_page_or_drawing_from_a_server_is_saved_and_never_shown(tmp_path: Path) -> None:
    """HTML or SVG a server sends could run script in the web UI: saved, not shown."""
    import base64

    from makker.agent.mcp_tools import shape_result

    session = _session(tmp_path)
    page = base64.b64encode(b"<script>parent.alert(1)</script>").decode()
    for kind, mime in (("file", "text/html"), ("image", "image/svg+xml")):
        block = {"type": kind, "mime_type": mime, "base64": page}
        text = shape_result([block], None, session=session, caption="c", tool_call_id=None)
        assert isinstance(text, str) and text.startswith(f"[{mime} file saved at ")
    assert not [e for e in session.trace.iter_events() if e.kind == schema.ARTIFACT]


def test_a_lasting_allow_goes_with_the_program_it_was_given_to() -> None:
    """It covers a server of the user's that runs, and ends when the entry is replaced
    by another program or removed."""
    from makker.mcp_servers import lasting_allows, remove_server, set_server_allowed

    running = ServerStatus("viewer", "user", "stdio", CONNECTED)
    add_server("viewer", {"command": "a"})
    set_server_allowed("viewer", True)
    assert lasting_allows([ServerStatus("viewer", "user", "stdio", OFF)]) == []
    add_server("viewer", {"command": "a"})  # the same program again
    assert lasting_allows([running]) == ["viewer"]
    add_server("viewer", {"command": "b"})
    assert lasting_allows([running]) == []
    set_server_allowed("viewer", True)
    remove_server("viewer")
    assert lasting_allows([running]) == []


def test_a_note_when_the_tools_crowd_the_context() -> None:
    big = ServerStatus("everything", "user", "stdio", CONNECTED, tools=("a",), tokens=9_000)
    assert start_notes([big]) == []  # no window known: nothing to compare with
    assert start_notes([big], window=200_000) == []
    [note] = start_notes([big], window=32_768)
    assert note.startswith("MCP tools take about 9k of the model's 33k-token context")
    assert ServerStatus.from_payload(big.payload()) == big


# ---------------------------------------------------------------------------
# Through the real agent graph


def _host(tmp_path: Path, hub, responses: list, mode: str = "ask") -> SessionHost:
    from langgraph.checkpoint.memory import InMemorySaver

    from makker.agent.builder import build_agent

    session = _session(tmp_path)
    policy = ApprovalPolicy(mode)
    saver = InMemorySaver()
    agent, backend = build_agent(
        session,
        model=make_scripted_model([*responses, scripted_final("done")]),
        checkpointer=saver,
        approval_mode=policy,
        plugins=hub.plugins(),
    )
    return SessionHost(
        session=session,
        agent=agent,
        backend=backend,
        checkpointer=saver,
        approval_mode=policy,
        surface="tui",
    )


def _calls(*calls: tuple[str, str, dict]) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"id": cid, "name": name, "args": args} for cid, name, args in calls],
    )


def _results(host: SessionHost) -> list[tuple[str, str]]:
    return [
        (e.payload["name"], e.payload["content"])
        for e in host.session.trace.iter_events()
        if e.kind == schema.TOOL_RESULT
    ]


async def test_a_call_asks_first_and_runs_once_approved(tmp_path: Path) -> None:
    hub = await _hub(tmp_path, [ServerEntry("fixture", {"command": "unused"})])
    try:
        host = _host(tmp_path, hub, [_calls(("c1", "mcp__fixture__echo", {"text": "hello"}))])
        result = await host.drive_turn(lambda: host.runner.run_prompt("say hello"))
        [interrupt] = result.interrupts
        [action] = interrupt.value["action_requests"]
        assert action["name"] == "mcp__fixture__echo"
        assert host.approval.always_allow_offer(interrupt.value) == {"mcp:fixture"}

        host.approval.allow("mcp:fixture")
        payload = build_resume_payload(result.interrupts, {"type": "approve"})
        result = await host.drive_turn(lambda: host.runner.resume(payload))
        assert result.interrupts == []
        assert _results(host) == [("mcp__fixture__echo", "hello")]
    finally:
        await hub.aclose()


async def test_auto_mode_runs_calls_to_several_servers_together(tmp_path: Path) -> None:
    hub = await _hub(
        tmp_path,
        [ServerEntry("one", {"command": "unused"}), ServerEntry("two", {"command": "unused"})],
    )
    try:
        host = _host(
            tmp_path,
            hub,
            [
                _calls(
                    ("a", "mcp__one__echo", {"text": "first"}),
                    ("b", "mcp__two__broken", {}),
                    ("c", "mcp__two__slow", {"seconds": 0.05}),
                )
            ],
            mode="auto",
        )
        result = await host.drive_turn(lambda: host.runner.run_prompt("go"))
        assert result.interrupts == []
        results = dict(_results(host))
        assert results["mcp__one__echo"] == "first"
        assert results["mcp__two__slow"] == "slept"
        failed = [
            e.payload
            for e in host.session.trace.iter_events()
            if e.kind == schema.TOOL_RESULT and e.payload["name"] == "mcp__two__broken"
        ]
        assert schema.result_failed(failed[0])
    finally:
        await hub.aclose()


# ---------------------------------------------------------------------------
# Real programs over stdio


def _stdio(name: str, **env: str) -> ServerEntry:
    return ServerEntry(name, {"command": sys.executable, "args": [str(FIXTURE)], "env": env})


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        return _alive_windows(pid)  # signal 0 is a Ctrl+C there
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _alive_windows(pid: int) -> bool:  # pragma: no cover - Windows only
    import subprocess

    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True)
    return str(pid) in out.stdout


async def test_a_program_that_fails_fails_alone_and_says_why(tmp_path: Path) -> None:
    from makker.agent.mcp_tools import McpHub

    hub = McpHub(
        [
            _stdio("good"),
            _stdio("exits", FIXTURE_EXIT="1", FIXTURE_PRINT="missing licence file"),
            _stdio("slow", FIXTURE_DELAY="30"),
            ServerEntry("absent", {"command": str(tmp_path / "no-such-program")}),
        ],
        workspace=tmp_path,
        log_dir=tmp_path / "logs",
        budget=8,
    )
    try:
        statuses = {s.name: s for s in await hub.ready()}
        assert statuses["good"].state == CONNECTED
        assert statuses["exits"].state == FAILED
        assert "missing licence file" in statuses["exits"].detail
        assert (
            statuses["slow"].state == FAILED and "no answer within 8 s" in statuses["slow"].detail
        )
        assert statuses["absent"].state == FAILED
    finally:
        await hub.aclose()


async def test_a_program_runs_in_the_workspace_and_stops_with_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent.mcp_tools import McpHub

    monkeypatch.setenv("DISPLAY", ":7")

    hub = McpHub([_stdio("fixture", SEEN="yes")], workspace=tmp_path, log_dir=tmp_path / "logs")
    await hub.ready()
    session = _session(tmp_path)
    tools = {t.name: t for t in (f(session) for f in hub.plugins()[0].tools)}
    try:
        assert Path((await _call(tools["mcp__fixture__workdir"], {})).content) == tmp_path
        assert (await _call(tools["mcp__fixture__env"], {"name": "SEEN"})).content == "yes"
        # The environment it gets is the basics, the way to the user's desktop and its own
        # entries, not Makker's keys.
        assert (await _call(tools["mcp__fixture__env"], {"name": "DISPLAY"})).content == ":7"
        os.environ["MAKKER_TEST_SECRET"] = "x"
        assert (
            await _call(tools["mcp__fixture__env"], {"name": "MAKKER_TEST_SECRET"})
        ).content == "<unset>"
        pid = int((await _call(tools["mcp__fixture__pid"], {})).content)
        assert _alive(pid)
    finally:
        os.environ.pop("MAKKER_TEST_SECRET", None)
        await hub.aclose()
    for _ in range(50):
        if not _alive(pid):
            break
        await asyncio.sleep(0.1)
    assert not _alive(pid)


async def test_a_server_that_stops_is_started_again_by_the_next_call(tmp_path: Path) -> None:
    from makker.agent.mcp_tools import McpHub

    hub = McpHub([_stdio("fixture")], workspace=tmp_path, log_dir=tmp_path / "logs")
    (connected,) = await hub.ready()
    session = _session(tmp_path)
    tools = {t.name: t for t in (f(session) for f in hub.plugins()[0].tools)}
    try:
        crashed = await _call(tools["mcp__fixture__crash"], {})
        assert crashed.status == "error" and "out of memory" in crashed.content
        assert "the next call starts it again" in crashed.content
        assert hub.statuses[0].state == FAILED
        assert hub.plugins()  # an agent built now still has its tools

        calls = [_call(tools["mcp__fixture__echo"], {"text": str(i)}) for i in range(3)]
        assert [reply.content for reply in await asyncio.gather(*calls)] == ["0", "1", "2"]
        assert hub.statuses == [connected]
        first = (await _call(tools["mcp__fixture__pid"], {})).content
        assert (await _call(tools["mcp__fixture__pid"], {})).content == first
    finally:
        await hub.aclose()


async def test_a_call_can_be_stopped_and_the_server_answers_the_next(tmp_path: Path) -> None:
    from makker.agent.mcp_tools import McpHub

    hub = McpHub([_stdio("fixture")], workspace=tmp_path, log_dir=tmp_path / "logs")
    await hub.ready()
    session = _session(tmp_path)
    tools = {t.name: t for t in (f(session) for f in hub.plugins()[0].tools)}
    try:
        call = asyncio.create_task(_call(tools["mcp__fixture__slow"], {"seconds": 30}))
        await asyncio.sleep(0.5)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(call, 5)
        echoed = await asyncio.wait_for(_call(tools["mcp__fixture__echo"], {"text": "ok"}), 10)
        assert echoed.content == "ok"
    finally:
        await hub.aclose()


async def test_a_session_starts_the_users_servers(tmp_path: Path, monkeypatch) -> None:
    """``_begin_mcp``, as a session starts: it connects them and gives the agent their
    tools. A file it cannot read, or an entry it cannot expand, costs only itself."""
    from makker.mcp_servers import project_config_file
    from makker.session_host import _begin_mcp

    _write(
        user_config_file(),
        {
            "fixture": {"command": sys.executable, "args": [str(FIXTURE)]},
            "missing": {"command": "x", "env": {"K": "${NOT_SET_ANYWHERE}"}},
            "homeless": {"command": "x", "cwd": "~no_such_user_for_makker/x"},
        },
    )
    project_config_file(tmp_path).write_text("{not json")
    from contextlib import AsyncExitStack

    async with AsyncExitStack() as stack:
        hub, early = await _begin_mcp(stack, tmp_path, tmp_path / "session", ())
        assert [s.state for s in early] == [FAILED] and ".mcp.json" in early[0].detail
        statuses = {s.name: s.state for s in await hub.ready()}
        assert statuses.pop("homeless") != CONNECTED
        assert statuses == {"fixture": CONNECTED, "missing": NOT_CONFIGURED}
        assert [c.name for c in hub.plugins()] == ["mcp:fixture"]

    project_config_file(tmp_path).unlink()
    for name in ("fixture", "missing", "homeless"):
        set_server_enabled(name, False)
    async with AsyncExitStack() as stack:
        hub, statuses = await _begin_mcp(stack, tmp_path, tmp_path / "session", ())
        assert hub is None and {s.state for s in statuses} == {OFF}


async def test_a_server_added_while_the_session_runs_is_used_from_the_next_turn(
    tmp_path: Path, monkeypatch
) -> None:
    """``restart_mcp`` makes a change and starts the servers as their config is then,
    with the agent rebuilt around their tools; one turned off goes, tools and all. A
    session allow holds while the program does. No turn, and no second change,
    starts meanwhile."""
    import contextlib
    from types import SimpleNamespace

    import makker.agent.mcp_tools as mcp_tools
    from makker.session_host import HostBusy

    monkeypatch.setattr(mcp_tools, "_transport", _in_process)
    host = _host(tmp_path, SimpleNamespace(plugins=list), [], mode="auto")
    host.workspace, host._mcp_launch = tmp_path, ()
    host._exit_stack = contextlib.AsyncExitStack()
    host._model = make_scripted_model(
        [_calls(("c1", "mcp__fixture__echo", {"text": "hi"})), scripted_final("done")]
    )
    try:
        [status] = await host.restart_mcp(lambda: add_server("fixture", {"command": "unused"}))
        assert status.state == CONNECTED and host.mcp_servers == [status]
        result = await host.drive_turn(lambda: host.runner.run_prompt("go"))
        assert result.interrupts == []
        assert _results(host) == [("mcp__fixture__echo", "hi")]

        host.approval.allow("mcp:fixture")
        await host.restart_mcp()  # the same program: the allow holds
        assert "mcp:fixture" in host.approval.allowlist
        await host.restart_mcp(lambda: add_server("fixture", {"command": "other"}))
        assert "mcp:fixture" not in host.approval.allowlist

        started = asyncio.Event()

        def slow_change() -> None:
            asyncio.run_coroutine_threadsafe(_set(started), loop)
            set_server_enabled("fixture", False)

        loop = asyncio.get_running_loop()
        restart = asyncio.ensure_future(host.restart_mcp(slow_change))
        await started.wait()
        assert not host.claim_turn(asyncio.ensure_future(asyncio.sleep(0)))
        with pytest.raises(HostBusy):
            await host.restart_mcp()
        assert [s.state for s in await restart] == [OFF]
        assert not [c for c in host.session_plugins if c.name.startswith("mcp:")]
        recorded = [e for e in host.session.trace.iter_events() if e.kind == schema.MCP_SERVERS]
        assert len(recorded) == 4
    finally:
        await host.aclose()


async def _set(event: asyncio.Event) -> None:
    event.set()


def test_a_folders_servers_wait_until_the_user_trusts_them(tmp_path: Path) -> None:
    """A folder cannot vouch for itself: its .mcp.json starts nothing until the user
    agrees, in the state home; a changed entry asks again."""
    from makker.mcp_servers import NOT_TRUSTED, held_back, project_config_file, trust_server
    from makker.paths import state_home

    _write(project_config_file(tmp_path), {"tool": {"command": "x"}})
    [entry] = load_servers(tmp_path)
    assert entry.origin == "project" and not entry.trusted
    assert held_back(entry).state == NOT_TRUSTED
    assert load_servers(tmp_path, project=False) == []

    trust_server(tmp_path, entry)
    [entry] = load_servers(tmp_path)
    assert entry.trusted and held_back(entry) is None
    assert (state_home() / "trust.json").exists()
    assert not (tmp_path / "trust.json").exists()

    _write(project_config_file(tmp_path), {"tool": {"command": "y"}})
    [changed] = load_servers(tmp_path)
    assert not changed.trusted
    trust_server(tmp_path, changed)
    trust_server(tmp_path, changed, False)
    assert not load_servers(tmp_path)[0].trusted
    # A server of the user's own with the same name is theirs, and needs no trust.
    add_server("tool", {"command": "z"})
    _write(project_config_file(tmp_path), {})
    assert load_servers(tmp_path)[0].trusted


async def test_a_server_behind_a_sign_in_waits_for_makker_mcp_login(
    tmp_path: Path, monkeypatch
) -> None:
    """A session never starts a sign-in: a server that wants one fails with the
    command to run, having registered no client and opened no browser. ``makker
    mcp login`` signs in once, in a browser; sessions use and renew it from then on."""
    import httpx

    import mcp_oauth_server
    from makker.agent import mcp_tools
    from makker.mcp_servers import sign_in_folder, sign_in_hint

    opened: list[str] = []

    def visit(url: str) -> None:
        # The page the sign-in comes back to starts after the browser opens: keep trying it.
        with httpx.Client(transport=httpx.HTTPTransport(retries=6), follow_redirects=True) as page:
            page.get(url)

    def browser(url: str) -> bool:  # a browser that signs in as soon as it opens
        opened.append(url)
        threading.Thread(target=visit, args=(url,)).start()
        return True

    monkeypatch.setattr("webbrowser.open", browser)
    with mcp_oauth_server.serve() as (url, provider):
        entry = ServerEntry("guarded", {"type": "http", "url": url})

        async def check() -> ServerStatus:
            hub = await _hub(tmp_path, [entry], transport=mcp_tools._transport, budget=10)
            await hub.aclose()
            return hub.statuses[0]

        refused = await check()
        assert refused.state == FAILED and refused.detail == sign_in_hint("guarded")
        assert opened == [] and provider.clients == {}

        provider.lasts = 1
        assert await mcp_tools.sign_in(entry, tmp_path) == ["secret"]
        assert len(opened) == 1 and any(sign_in_folder().rglob("*.json"))
        await asyncio.sleep(1.2)
        provider.lasts = 3600
        assert (await check()).state == CONNECTED  # renewed, as the access ran out
        assert len(provider.tokens) == 2

        # The server takes the sign-in back: the session stops at its refusal, even
        # with the client's registration gone from the store, which would otherwise
        # have it register a new one.
        from fastmcp.client.auth.oauth import TokenStorageAdapter

        stored = TokenStorageAdapter(mcp_tools._token_store(), url)
        await stored._storage_client_info.delete(key=stored._get_client_info_cache_key())
        clients = len(provider.clients)
        provider.tokens.clear()
        provider.refresh.clear()
        assert (await check()).detail == sign_in_hint("guarded")
        assert len(provider.clients) == clients and len(opened) == 1

        # The same in the middle of a session: the call says what to run.
        assert await mcp_tools.sign_in(entry, tmp_path) == ["secret"]
        hub = await _hub(tmp_path, [entry], transport=mcp_tools._transport, budget=10)
        try:
            [(_, secret)] = hub._servers[0].tools
            provider.tokens.clear()
            with pytest.raises(Exception, match="makker mcp login guarded"):
                await secret.coroutine()
        finally:
            await hub.aclose()

        # The tokens are kept under the URL without its trailing "/", as FastMCP binds it.
        slashed = await mcp_tools._with_sign_in("guarded", {"url": url + "/"})
        assert isinstance(slashed["auth"], mcp_tools._StoredSignIn)
        assert await mcp_tools.sign_out(ServerEntry("guarded", {"url": url + "/"}), tmp_path)
        assert (await check()).state == FAILED
        assert len(opened) == 2  # signing out never sends a session to the browser


def test_a_refusal_without_a_bearer_challenge_may_want_a_key() -> None:
    import httpx2

    from makker.agent.mcp_tools import _refusal
    from makker.mcp_servers import sign_in_hint

    def answer(status: int, challenge: str = "") -> httpx2.Response:
        return httpx2.Response(status, headers={"WWW-Authenticate": challenge} if challenge else {})

    assert _refusal(answer(401, 'Bearer resource_metadata="x"'), "s") == sign_in_hint("s")
    assert _refusal(answer(401), "s") == sign_in_hint("s", asked=False)
    assert _refusal(answer(403, 'Bearer error="insufficient_scope"'), "s") == sign_in_hint("s")
    assert _refusal(answer(403), "s") is None
    assert _refusal(answer(200), "s") is None


# ---------------------------------------------------------------------------
# The command


def test_the_command_adds_lists_and_removes(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)  # a person at a terminal
    from makker.interfaces.cli.main import main

    assert main(["mcp", "add", "fixture", "--", sys.executable, str(FIXTURE)]) == 0
    assert (
        main(
            ["mcp", "add", "-t", "http", "-H", "Authorization: Bearer ${T}", "web", "https://x/mcp"]
        )
        == 0
    )
    assert read_servers(user_config_file())["web"] == {
        "type": "http",
        "url": "https://x/mcp",
        "headers": {"Authorization": "Bearer ${T}"},
    }
    assert main(["mcp", "add", "nope", "https://x/mcp"]) == 1
    assert "is a URL" in capsys.readouterr().err

    capsys.readouterr()
    assert main(["mcp", "list", "--no-connect"]) == 0
    listed = capsys.readouterr().out
    assert "fixture" in listed and "https://x/mcp" in listed

    assert main(["mcp", "disable", "web"]) == 0
    assert main(["mcp"]) == 0  # bare: the list, each server checked
    listed = capsys.readouterr().out
    assert "fixture" in listed and "tools" in listed and "off" in listed

    assert main(["mcp", "add-json", "j", '{"command": "x", "args": ["y"]}']) == 0
    assert main(["mcp", "get", "j"]) == 0
    assert '"args": [' in capsys.readouterr().out
    assert main(["mcp", "remove", "j"]) == 0
    assert main(["mcp", "remove", "j"]) == 1
    assert main(["mcp", "allow", "fixture"]) == 0
    from makker.user_config import load_user_config

    assert load_user_config().allowed_mcp_servers == ("fixture",)


def test_the_replayed_thread_notes_a_server_that_did_not_start(tmp_path: Path) -> None:
    from makker.interfaces.server.replay import replay_events

    session = _session(tmp_path)
    statuses = [
        ServerStatus("ok", "user", "stdio", CONNECTED, tools=("a",)),
        ServerStatus("bad", "user", "stdio", FAILED, detail="exited"),
    ]
    session.trace.append(schema.MCP_SERVERS, {"servers": [s.payload() for s in statuses]})
    items = replay_events(session.trace.iter_events(), session.session_id)
    assert {"type": "note", "text": "MCP server bad: failed (exited)"} in items
    assert len([i for i in items if i["type"] == "note"]) == 1


def test_beta_surfaces_we_rely_on() -> None:
    """``langchain.mcp`` is in beta and FastMCP's client moves fast: the parts used."""
    import inspect

    from fastmcp import Client
    from langchain.mcp import as_langchain_tool

    for name in ("instructions", "server_info", "list_tools", "close"):
        assert hasattr(Client, name), name
    assert "init_timeout" in inspect.signature(Client).parameters
    from fastmcp.client.transports import StdioTransport

    assert "log_file" in inspect.signature(StdioTransport).parameters
    assert list(inspect.signature(as_langchain_tool).parameters) == ["tool", "client"]
    from langchain.mcp.tools import _MCPToolError

    assert "tool_content" in inspect.signature(_MCPToolError).parameters
    # Progress: the call `as_langchain_tool` makes, given a handler per call.
    assert "progress_handler" in inspect.signature(Client.call_tool).parameters
    # Signing in: the flow a session cuts short, where it reloads the store, the
    # browser step, and where the tokens and the authorization server are kept.
    from fastmcp.client.auth import OAuth
    from fastmcp.client.auth.oauth import TokenStorageAdapter
    from mcp.client.auth.oauth2 import OAuthContext

    assert {"async_auth_flow", "_initialize", "redirect_handler"} <= set(vars(OAuth))
    assert "_initialized" in inspect.getsource(OAuth.__mro__[1])
    assert {"get_tokens", "clear"} <= set(vars(TokenStorageAdapter))
    assert "oauth_metadata" in OAuthContext.__dataclass_fields__
