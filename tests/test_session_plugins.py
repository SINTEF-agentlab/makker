"""A session's own plugin list: changed by the user, and by the agent in a turn."""

from __future__ import annotations

import asyncio
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from makker.lab.fakes import ScriptedChatModel, make_scripted_model, scripted_final
from makker.plugins import listing
from makker.plugins.folder import PluginError
from makker.session_host import HostBusy, SessionHost
from makker.trace.schema import PLUGINS, TOOL_RESULT
from makker.workspace import load_workspace_config


def _guide_plugin(root: Path, name: str = "tides") -> Path:
    """A plugin folder with one guide and a line of hints."""
    (root / "skills" / "tide-tables").mkdir(parents=True)
    (root / "skills" / "tide-tables" / "SKILL.md").write_text(
        "---\nname: tide-tables\ndescription: Read a tide table.\n---\n\nBody.\n",
        encoding="utf-8",
    )
    (root / "plugin.toml").write_text(
        f'name = "{name}"\ntitle = "Tides"\ndescription = "Work with tide tables."\n'
        'hints = "Heights are in metres above chart datum."\n',
        encoding="utf-8",
    )
    return root


async def _start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: list[Any], **kwargs: Any
) -> tuple[SessionHost, list[list[str]]]:
    """A general session on a scripted model; each build's plugin layers are noted."""
    from makker.agent import builder as builder_mod

    real, builds = builder_mod.build_agent, []
    model = make_scripted_model(script)

    def build(session: Any, **kw: Any):
        builds.append([p.name for p in kw["plugins"] if p.title])
        return real(session, **{**kw, "model": model})

    monkeypatch.setattr(builder_mod, "build_agent", build)
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    host = await SessionHost.start(
        workspace=workspace,
        state_root=tmp_path / "state",
        surface="cli",
        approval_mode="auto",
        **{"mcp": False, **kwargs},
    )
    return host, builds


async def test_the_user_changes_a_sessions_plugins_between_turns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _guide_plugin(tmp_path / "tides")
    host, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    try:
        workspace = host.workspace
        assert host.plugin_entries == () and builds == [[]]

        entries = await host.change_plugins(add=str(plugin))
        entry = listing.entry_for(str(plugin), workspace)
        assert entries == host.plugin_entries == (entry,)
        # The agent is rebuilt on it at once, and it is the project's list too.
        assert builds[-1] == ["tides"] and host.session.label == "Tides"
        assert load_workspace_config(workspace).plugins == (entry,)
        assert listing.recorded(host.session.state_dir) == (entry,)
        [change] = host.session.trace.events_of(PLUGINS)
        assert change.payload == {
            "plugins": [entry],
            "added": str(plugin),
            "removed": None,
            "by": "user",
        }

        assert await host.change_plugins(add=str(plugin)) == (entry,)  # already there
        assert len(builds) == 2

        assert await host.change_plugins(remove=str(plugin)) == ()
        assert builds[-1] == [] and load_workspace_config(workspace).plugins == ()

        with pytest.raises(PluginError, match="no plugin named `nothing`"):
            await host.change_plugins(add="nothing")
        with pytest.raises(PluginError, match="not among"):
            await host.change_plugins(remove="tides")
        # A second change while one is made is told so.
        host._rebuilding = True
        with pytest.raises(HostBusy, match="changing its plugins or tools"):
            await host.change_plugins(add=str(plugin))
    finally:
        host._rebuilding = False
        await host.aclose()


async def test_a_plugin_the_user_adds_while_a_turn_runs_joins_when_it_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The user is not held up while a plugin is made ready: the change is made
    # beside the turn, and the agent the turn runs on is kept to its end.
    plugin = _guide_plugin(tmp_path / "tides")
    host, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    try:
        host._driving = 1  # a turn under way
        entry = listing.entry_for(str(plugin), host.workspace)
        assert await host.change_plugins(add=str(plugin)) == (entry,)
        assert builds == [[]] and host.plugins_waiting and host.changing is False
        host._driving = 0
        # The flag clears as the rebuild begins: the watch has ended with it.
        await asyncio.wait_for(host._applying, 5)
        assert builds[-1] == ["tides"] and not host.plugins_waiting
    finally:
        host._driving = 0
        await host.aclose()


async def test_the_agent_adds_a_plugin_and_gets_it_from_its_next_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _guide_plugin(tmp_path / "tides")
    call = AIMessage(
        content="",
        tool_calls=[{"id": "p1", "name": "add_plugin", "args": {"name": str(plugin)}}],
    )
    host, builds = await _start(monkeypatch, tmp_path, [call, scripted_final("added")])
    try:
        tools = host.agent.nodes["tools"].bound.tools_by_name
        assert {"add_plugin", "remove_plugin"} <= set(tools)
        # What can be added is in the tool's own description.
        assert "Can be added:" in tools["add_plugin"].description
        assert "- opm: OPM Flow." in tools["add_plugin"].description

        await host.drive_turn(lambda: host.runner.run_prompt("work with the tide tables"))

        [result] = host.session.trace.events_of(TOOL_RESULT)
        reply = result.payload["content"]
        assert reply.startswith("Added Tides.") and "Heights are in metres" in reply
        assert "- tide-tables: Read a tide table." in reply and "SKILL.md" in reply
        assert "From your next turn: its place in your instructions." in reply
        # Rebuilt once, when the turn ended.
        assert builds == [[], ["tides"]]
        assert host.session.trace.events_of(PLUGINS)[0].payload["by"] == "agent"
        described = host.agent.nodes["tools"].bound.tools_by_name["add_plugin"].description
        assert "tides" not in described  # no longer something to add
    finally:
        await host.aclose()


async def test_a_plugin_folder_added_mid_session_is_offered_from_the_next_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker.agent import builder as builder_mod
    from makker.lab.fakes import ScriptedChatModel

    offered: list[str] = []

    class Recording(ScriptedChatModel):
        def bind_tools(self, tools, **kwargs):  # type: ignore[override]
            offered.extend(t.description for t in tools if getattr(t, "name", "") == "add_plugin")
            return self

    real = builder_mod.build_agent
    model = Recording(responses=[scripted_final("one"), scripted_final("two")])
    monkeypatch.setattr(
        builder_mod, "build_agent", lambda session, **kw: real(session, **{**kw, "model": model})
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    host = await SessionHost.start(
        workspace=workspace,
        state_root=tmp_path / "state",
        surface="cli",
        approval_mode="auto",
        mcp=False,
    )
    try:
        await host.drive_turn(lambda: host.runner.run_prompt("one"))
        # The user puts a plugin in the project's plugin folder between messages.
        from makker.plugins.finding import project_plugins_dir

        _guide_plugin(project_plugins_dir(workspace) / "tides")
        await host.drive_turn(lambda: host.runner.run_prompt("two"))
        assert len(offered) == 2
        assert "- tides: Tides." not in offered[0]
        assert "- tides: Tides. Work with tide tables." in offered[1]
    finally:
        await host.aclose()


async def test_a_plugin_change_that_could_not_be_applied_is_tried_again_at_the_next_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _guide_plugin(tmp_path / "tides")
    call = AIMessage(
        content="",
        tool_calls=[{"id": "p1", "name": "add_plugin", "args": {"name": str(plugin)}}],
    )
    script = [call, scripted_final("added"), scripted_final("there")]
    host, builds = await _start(monkeypatch, tmp_path, script)
    try:
        rebuild, failed = host.reconfigure, []

        def fail_once(**kwargs: Any) -> None:
            if not failed:
                failed.append(True)
                raise RuntimeError("no agent could be built")
            rebuild(**kwargs)

        monkeypatch.setattr(host, "reconfigure", fail_once)
        result = await host.drive_turn(lambda: host.runner.run_prompt("work with the tide tables"))
        # The turn ends as it did, on the agent as it was, and the change waits.
        assert result.messages[-1].text == "added" and builds == [[]]
        assert host.plugin_problems == [
            "the session's plugins changed, which its agent does not have yet: "
            "no agent could be built"
        ]

        await host.drive_turn(lambda: host.runner.run_prompt("read the table"))
        assert builds == [[], ["tides"]] and host.plugin_problems == []
    finally:
        await host.aclose()


async def test_a_plugins_servers_that_could_not_be_started_are_started_at_the_next_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker import session_host

    plugin = _guide_plugin(tmp_path / "tides")
    (plugin / ".mcp.json").write_text('{"tables": {"command": "tide-tables"}}', encoding="utf-8")
    host, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")], mcp=True)
    try:
        started: list[Any] = []

        async def begin(stack: Any, workspace: Path, state: Path, launch: Any, plugins: Any):
            started.append(plugins)
            if len(started) == 1:
                raise RuntimeError("the servers did not start")
            return None, []

        monkeypatch.setattr(session_host, "_begin_mcp", begin)
        with pytest.raises(RuntimeError, match="the servers did not start"):
            await host.change_plugins(add=str(plugin))
        await host.drive_turn(lambda: host.runner.run_prompt("read the table"))
        assert started == [host.plugin_entries, host.plugin_entries]
        assert builds[-1] == ["tides"]
    finally:
        await host.aclose()


async def test_the_use_of_the_users_programs_is_a_setting_and_on_no_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker import session_host
    from makker.user_config import update_user_config

    served: list[list[str]] = []

    async def begin(stack: Any, workspace: Path, state: Path, launch: Any, plugins: Any):
        served.append([server.name for server in listing.servers(plugins, workspace)])
        return None, []

    monkeypatch.setattr(session_host, "_begin_mcp", begin)
    monkeypatch.setattr(listing, "has_display", lambda: True)
    update_user_config(computer_use=True)
    host, _ = await _start(monkeypatch, tmp_path, [scripted_final("done")], mcp=True)
    try:
        assert served == [["computer"]] and host.plugin_entries == ()
        assert "computer-use" in [plugin.name for plugin in host.session_plugins]
        assert not [offer for offer in listing.offers(host.workspace) if "computer" in offer.name]

        update_user_config(computer_use=False)
        await host.apply_plugins()
        assert served == [["computer"], []]
        assert "computer-use" not in [plugin.name for plugin in host.session_plugins]
    finally:
        await host.aclose()

    # Where nobody asked for MCP servers, as in an evaluation, it is left out.
    update_user_config(computer_use=True)
    host, _ = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    assert "computer-use" not in [plugin.name for plugin in host.session_plugins]
    await host.aclose()


async def test_a_plugin_another_one_brought_is_said_to_come_with_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tides = _guide_plugin(tmp_path / "tides")
    kit = tmp_path / "kit"
    kit.mkdir()
    (kit / "plugin.toml").write_text(
        f'name = "kit"\ntitle = "Kit"\nplugins = ["{tides.as_posix()}"]\n', encoding="utf-8"
    )
    call = AIMessage(
        content="", tool_calls=[{"id": "p1", "name": "add_plugin", "args": {"name": str(tides)}}]
    )
    host, _ = await _start(monkeypatch, tmp_path, [call, scripted_final("added")])
    try:
        await host.change_plugins(add=str(kit))
        with pytest.raises(PluginError, match="comes with Kit, and goes when it does"):
            await host.change_plugins(remove=tides.as_posix())
        await host.drive_turn(lambda: host.runner.run_prompt("work with the tide tables"))
        [result] = host.session.trace.events_of(TOOL_RESULT)
        assert "tides was already in this session" in result.payload["content"]
    finally:
        await host.aclose()


async def test_an_ordinary_turn_only_adds_to_what_the_model_was_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Claude's earlier thinking is left out, without an error, once anything
    before it changes: fine for a new plugin or a resume, not at every turn."""
    sent: list[list[Any]] = []
    tools: list[Any] = []

    def bind_tools(self: Any, bound: Any, **_: Any) -> Any:
        tools.append([convert_to_openai_tool(tool) for tool in bound])
        return self

    def generate(self: Any, messages: list[Any], *args: Any, **kwargs: Any) -> Any:
        sent.append([(m.type, m.text, getattr(m, "tool_calls", None)) for m in messages])
        return real(self, messages, *args, **kwargs)

    real = ScriptedChatModel._generate
    monkeypatch.setattr(ScriptedChatModel, "_generate", generate)
    monkeypatch.setattr(ScriptedChatModel, "bind_tools", bind_tools)
    call = AIMessage(content="", tool_calls=[{"id": "l1", "name": "ls", "args": {"path": "."}}])
    script = [call, scripted_final("one"), scripted_final("two")]
    host, _ = await _start(monkeypatch, tmp_path, script)
    try:
        for prompt in ("list the files", "and now?"):
            await host.drive_turn(lambda prompt=prompt: host.runner.run_prompt(prompt))
    finally:
        await host.aclose()
    assert len(sent) == 3 and sent[0][0][0] == "system"
    for before, after in pairwise(sent):
        assert after[: len(before)] == before
    assert tools and all(each == tools[0] for each in tools)


async def test_a_resumed_session_has_the_plugins_it_had(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _guide_plugin(tmp_path / "tides")
    host, _ = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    await host.change_plugins(add=str(plugin))
    sid, entries = host.session_id, host.plugin_entries
    await host.aclose()
    # The project moves on; the session keeps its own list.
    listing.save_project(tmp_path / "ws", ())

    resumed, builds = await _start(
        monkeypatch, tmp_path, [scripted_final("done")], session_id=sid, resume=True
    )
    try:
        assert resumed.plugin_entries == entries and builds == [["tides"]]
    finally:
        await resumed.aclose()
    fresh, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    try:
        assert fresh.plugin_entries == () and builds == [[]]
    finally:
        await fresh.aclose()


def test_the_approval_card_says_what_a_plugin_is_and_starts(tmp_path: Path) -> None:
    from makker.approval_preview import _plugin_sections

    plugin = _guide_plugin(tmp_path / "tides")
    (plugin / ".mcp.json").write_text(
        '{"mcpServers": {"tide-server": {"command": "tides", "args": ["--serve"]}}}',
        encoding="utf-8",
    )
    card = "\n".join(_plugin_sections(str(plugin), tmp_path))
    assert card.startswith("`Tides`, from ")
    # What it starts comes first, what it says of itself after.
    assert card.index("MCP server `tide-server`: `tides --serve`") < card.index(
        "Work with tide tables."
    )
    assert "no plugin named" in "\n".join(_plugin_sections("nothing", tmp_path))

    from makker.approval_preview import _tool_sections

    simulator = {"name": "jutuldarcy"}
    card = "\n".join(_tool_sections("add_plugin", simulator, workspace_root=tmp_path))
    assert "Its Julia packages are installed in the project" in card and "Julia again" not in card
    asked = {**simulator, "restart": True}
    card = "\n".join(_tool_sections("add_plugin", asked, workspace_root=tmp_path))
    assert "Starts Julia again: what the REPL holds is lost." in card


async def test_two_plugins_added_at_once_both_stay_and_the_project_keeps_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio

    first = _guide_plugin(tmp_path / "tides")
    second = _guide_plugin(tmp_path / "waves", name="waves")
    host, _ = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    try:
        workspace = host.workspace
        # Meanwhile the project's list moved on: `makker plugins add` elsewhere.
        listing.save_project(workspace, ("opm",))
        # The agent's two calls in one message run at once.
        await asyncio.gather(
            host.change_plugins(add=str(first), by="agent"),
            host.change_plugins(add=str(second), by="agent"),
        )
        added = {listing.entry_for(str(p), workspace) for p in (first, second)}
        assert set(host.plugin_entries) == added
        assert set(load_workspace_config(workspace).plugins) == {"opm", *added}
    finally:
        await host.aclose()


def test_a_relative_plugin_path_is_the_workspaces_whatever_the_process_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    _guide_plugin(workspace / "mine", name="mine")
    elsewhere = tmp_path / "server"
    (elsewhere / "mine").mkdir(parents=True)  # a folder of that name where the server runs
    monkeypatch.chdir(elsewhere)
    for written in ("mine", "./mine", "mine/"):
        entry = listing.entry_for(written, workspace)
        assert entry == listing.entry_for(str(workspace / "mine"), workspace), written
        assert listing.with_plugin((), written, workspace) == (entry,)
        assert listing.entry_of((entry,), written, workspace) == entry


async def test_a_change_under_way_is_named_and_no_mcp_restart_runs_beside_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    from makker.interfaces.server.routes.plugins import _listing

    plugin = _guide_plugin(tmp_path / "tides")
    host, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    entered, release = threading.Event(), threading.Event()
    agree = listing.trust

    def slow(*args: Any) -> None:  # a plugin's packages, made for minutes
        entered.set()
        release.wait(10)
        agree(*args)

    monkeypatch.setattr(listing, "trust", slow)
    try:
        change = asyncio.ensure_future(host.change_plugins(add=str(plugin)))
        await asyncio.to_thread(entered.wait, 10)
        # A page that comes back meanwhile shows what is being added.
        assert host.changing_plugin == {"name": str(plugin), "on": True}
        assert _listing(host)["changing"] == {"name": str(plugin), "on": True}
        # The change rebuilds the agent at its end: an MCP restart beside it is refused.
        with pytest.raises(HostBusy, match="changing its plugins"):
            await host.restart_mcp()
        release.set()
        await change
        assert host.changing_plugin is None and _listing(host)["changing"] is None
        assert builds[-1] == ["tides"]
    finally:
        release.set()
        await host.aclose()


async def test_a_turn_that_starts_while_a_change_reads_the_approvals_is_not_rebuilt_under(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker import session_host

    monkeypatch.setattr(session_host, "_IDLE_POLL_S", 0.01)
    plugin = _guide_plugin(tmp_path / "tides")
    host, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    reads = 0

    async def pending() -> list[Any]:
        nonlocal reads
        reads += 1
        if reads == 2:  # the read at the change's end: a prompt comes meanwhile
            host._driving = 1  # a turn under way
        return []

    monkeypatch.setattr(host, "pending_interrupts", pending)
    try:
        await host.change_plugins(add=str(plugin))
        assert builds == [[]] and host.plugins_waiting
        host._driving = 0
        await asyncio.wait_for(host._applying, 5)
        assert builds[-1] == ["tides"]
    finally:
        host._driving = 0
        await host.aclose()


async def test_the_agents_change_in_a_stopped_turn_is_applied_when_it_ends_and_said(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker import session_host

    monkeypatch.setattr(session_host, "_IDLE_POLL_S", 0.01)
    plugin = _guide_plugin(tmp_path / "tides")
    host, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    said: list[str] = []

    async def told() -> None:
        said.append("applied")

    host.on_plugins_applied = told
    try:

        async def adds_then_stopped() -> None:
            await host.change_plugins(add=str(plugin), by="agent")
            assert builds == [[]] and host.plugins_waiting
            raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await host.drive_turn(adds_then_stopped)
        await asyncio.wait_for(host._applying, 5)
        assert builds[-1] == ["tides"] and not host.plugins_waiting and said == ["applied"]
    finally:
        await host.aclose()


async def test_the_agents_change_outside_a_turn_is_left_to_its_caller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Another agent's call over MCP: the server applies it after the call, and
    # nothing beside it rebuilds the agent at the same time.
    plugin = _guide_plugin(tmp_path / "tides")
    host, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    try:
        await host.change_plugins(add=str(plugin), by="agent")
        assert builds == [[]] and host.plugins_waiting and host._applying is None
    finally:
        await host.aclose()


async def test_changes_during_a_turn_share_one_watch_that_reads_no_state_while_it_waits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from makker import session_host

    monkeypatch.setattr(session_host, "_IDLE_POLL_S", 0.01)
    tides = _guide_plugin(tmp_path / "tides")
    waves = _guide_plugin(tmp_path / "waves", name="waves")
    host, builds = await _start(monkeypatch, tmp_path, [scripted_final("done")])
    waiting: list[str] = []
    reads: list[int] = []

    async def pending() -> list[str]:
        reads.append(1)
        return list(waiting)

    monkeypatch.setattr(host, "pending_interrupts", pending)
    try:
        host._driving = 1  # a turn under way
        await host.change_plugins(add=str(tides))
        watch = host._applying
        await host.change_plugins(add=str(waves))
        assert host._applying is watch and not watch.done()

        # The turn stops at an approval that stays open: read once, not on every look.
        waiting.append("approval")
        reads.clear()
        host._driving = 0
        await asyncio.sleep(0.3)
        assert len(reads) == 1 and builds == [[]] and host.plugins_waiting

        async def answered_then_stopped() -> None:
            waiting.clear()
            raise asyncio.CancelledError

        # The answer runs the turn on, and it is stopped: the change is applied.
        with pytest.raises(asyncio.CancelledError):
            await host.drive_turn(answered_then_stopped)
        await asyncio.wait_for(watch, 5)
        assert builds[-1] == ["tides", "waves"] and not host.plugins_waiting
    finally:
        host._driving = 0
        await host.aclose()


def test_the_agent_is_not_offered_a_project_plugin_it_has_by_its_path(tmp_path: Path) -> None:
    from makker.agent.plugin_tools import _can_be_added
    from makker.plugins.finding import project_plugins_dir

    folder = project_plugins_dir(tmp_path) / "tides"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text('name = "tides"\ntitle = "Tides"\n', encoding="utf-8")
    assert "- tides:" in _can_be_added(tmp_path, ())
    assert "- tides:" not in _can_be_added(tmp_path, (listing.entry_for(str(folder), tmp_path),))
