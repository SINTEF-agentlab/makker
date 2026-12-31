"""The MCP servers dialog's routes: list, add, trust, turn off, allow, and remove."""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import mcp_fixture_server
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.lab.fakes import FakeJulia
from makker.mcp_servers import read_servers, user_config_file
from makker.session import Session
from makker.session_host import SessionHost
from makker.user_config import load_user_config


@pytest.fixture(autouse=True)
def _in_process(monkeypatch) -> None:
    import makker.agent.mcp_tools as mcp_tools

    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")
    monkeypatch.setattr(mcp_tools, "_transport", lambda *_: mcp_fixture_server.build())


def _client(tmp_path: Path) -> tuple[TestClient, SessionManager]:
    async def host_factory(**kwargs) -> SessionHost:
        session = Session.create(
            julia=FakeJulia(),
            session_id=kwargs.get("session_id"),
            state_root=tmp_path / "state",
        )
        # No agent to rebuild: the routes and the servers are what is under test.
        host = SessionHost(
            session=session, agent=None, workspace=tmp_path, exit_stack=AsyncExitStack()
        )
        host._mcp_launch = ()
        return host

    manager = SessionManager(host_factory=host_factory)
    return TestClient(create_app(manager)), manager


def _servers(listing: dict) -> dict[str, dict]:
    return {server["name"]: server for server in listing["servers"]}


def test_the_dialog_adds_trusts_turns_off_allows_and_removes(tmp_path: Path) -> None:
    client, manager = _client(tmp_path)
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        url = f"/sessions/{sid}/mcp"
        assert client.get(url).json()["servers"] == []

        listing = client.post(url, json={"name": "mine", "config": {"command": "unused"}}).json()
        mine = _servers(listing)["mine"]
        assert mine["origin"] == "user" and mine["state"] == "connected"
        assert "echo" in mine["tools"] and mine["target"] == "unused"
        assert "mine" in read_servers(user_config_file())

        # One added to this folder from the dialog is the user's choice: trusted.
        listing = client.post(
            url, json={"name": "here", "config": {"command": "unused"}, "scope": "project"}
        ).json()
        assert _servers(listing)["here"]["trusted"]
        # One the folder brings on its own is not, until the user says so.
        project = tmp_path / ".mcp.json"
        servers = json.loads(project.read_text())["mcpServers"]
        servers["brought"] = {"command": "unused", "args": ["new"]}
        project.write_text(json.dumps({"mcpServers": servers}))
        brought = _servers(client.get(url).json())["brought"]
        assert not brought["trusted"] and brought["state"] == ""
        # Trust is for the entry the dialog showed: one changed since asks again.
        shown = brought["digest"]
        assert brought["config"] == {"command": "unused", "args": ["new"]}
        refused = client.patch(f"{url}/brought", json={"trusted": True, "digest": "old"})
        assert refused.status_code == 409
        listing = client.patch(f"{url}/brought", json={"trusted": True, "digest": shown}).json()
        assert _servers(listing)["brought"]["state"] == "connected"
        # Its entry changes while it runs: the dialog shows no state for the new one.
        servers["brought"] = {"command": "unused", "args": ["newer"]}
        project.write_text(json.dumps({"mcpServers": servers}))
        brought = _servers(client.get(url).json())["brought"]
        assert not brought["trusted"] and brought["state"] == "" and brought["tools"] == []
        # A folder's server is allowed for this session only, never by name for good.
        listing = client.patch(f"{url}/brought", json={"allowed": True}).json()
        assert _servers(listing)["brought"]["allowed"]
        assert "brought" not in load_user_config().allowed_mcp_servers

        listing = client.patch(f"{url}/mine", json={"enabled": False}).json()
        assert _servers(listing)["mine"]["state"] == "off"
        # The user's own server is allowed for good.
        listing = client.patch(f"{url}/mine", json={"allowed": True}).json()
        assert _servers(listing)["mine"]["allowed"]
        assert load_user_config().allowed_mcp_servers == ("mine",)
        assert "mcp:mine" in manager.get(sid).approval.allowlist

        listing = client.delete(f"{url}/here", params={"scope": "project"}).json()
        assert "here" not in _servers(listing)
        assert client.delete(f"{url}/here", params={"scope": "project"}).status_code == 404
        assert client.delete(f"{url}/mine", params={"scope": "launch"}).status_code == 400
        assert client.patch(f"{url}/nobody", json={"enabled": True}).status_code == 404
        refused = client.post(url, json={"name": "bad name", "config": {"command": "x"}})
        assert refused.status_code == 400 and "letters, digits" in refused.json()["detail"]

        # A change waits for the turn in progress, and saves nothing until then.
        manager.get(sid)._driving = 1  # a turn under way
        assert client.post(f"{url}/restart").status_code == 409
        assert client.patch(f"{url}/mine", json={"enabled": True}).status_code == 409
        assert client.delete(f"{url}/brought", params={"scope": "project"}).status_code == 409
        manager.get(sid)._driving = 0
        listing = client.get(url).json()
        assert not _servers(listing)["mine"]["enabled"] and "brought" in _servers(listing)


def test_the_dialog_lists_what_the_sessions_own_plugins_serve(tmp_path: Path) -> None:
    # A plugin on the session's list, and not on the project's.
    folder = tmp_path / "viewer"
    folder.mkdir()
    (folder / "plugin.json").write_text(json.dumps({"name": "viewer", "version": "1"}))
    (folder / "mcp.json").write_text(json.dumps({"mcpServers": {"view": {"command": "unused"}}}))
    client, manager = _client(tmp_path)
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        manager.get(sid).plugin_entries = (str(folder),)
        url = f"/sessions/{sid}/mcp"
        view = _servers(client.post(f"{url}/restart").json())["view"]
        assert view["state"] == "not trusted"  # its folder lies in the project
        agreed = {"trusted": True, "digest": view["digest"]}
        view = _servers(client.patch(f"{url}/view", json=agreed).json())["view"]
        assert view["state"] == "connected" and "echo" in view["tools"]


async def test_a_prompt_sent_while_the_agent_is_rebuilt_waits_for_it_or_hears_why(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A rebuild takes moments, which a decision waits out; one that takes longer
    is refused out loud (the host would refuse the turn without a word). A prompt
    waits in the queue, where the user sees it and can take it back."""
    from makker.interfaces.server import stream as stream_mod

    session = Session.create(julia=FakeJulia(), state_root=tmp_path / "state")
    host = SessionHost(session=session, agent=None, workspace=tmp_path)
    stream = stream_mod._SessionStream(host)
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    stream._send = send  # type: ignore[method-assign]
    host._rebuilding = True

    async def rebuilt() -> None:
        await asyncio.sleep(0.2)
        host._rebuilding = False

    done = asyncio.ensure_future(rebuilt())
    assert not await stream._refused_while_rebuilding()
    await done
    assert host._rebuilding is False and sent == []

    monkeypatch.setattr(stream_mod, "REBUILD_WAIT_S", 0.2)
    host._rebuilding = True
    await stream._start_prompt("hello")
    assert [item.text for item in session.queue.items] == ["hello"] and sent == []
    assert await stream._refused_while_rebuilding()
    assert sent[-1]["type"] == "error"
    assert sent[-1]["message"].startswith("the session is changing its plugins or tools")
    assert stream._turn is None

    # What it answered is put to the user again: the page took the card away with the decision.
    from types import SimpleNamespace

    stream._pending = [SimpleNamespace(interrupt_id="i", value={"action_requests": []})]
    await stream._start_decision({"decision": "approve"})
    assert [message["type"] for message in sent[-2:]] == ["error", "interrupt"]
    stream._pending = []
    session.queue.clear()
    host._rebuilding = False
