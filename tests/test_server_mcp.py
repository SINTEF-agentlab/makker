"""The MCP servers dialog's routes: list, add, trust, turn off, allow, and remove."""

from __future__ import annotations

import json
from contextlib import AsyncExitStack
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import mcp_fixture_server
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.lab.fakes import FakeJulia, make_fake_adapter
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
            simulator=make_fake_adapter(tmp_path),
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
        sid = client.post("/sessions", json={"sim": "jutuldarcy"}).json()["session_id"]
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
        manager.get(sid).set_busy(True)
        assert client.post(f"{url}/restart").status_code == 409
        assert client.patch(f"{url}/mine", json={"enabled": True}).status_code == 409
        assert client.delete(f"{url}/brought", params={"scope": "project"}).status_code == 409
        manager.get(sid).set_busy(False)
        listing = client.get(url).json()
        assert not _servers(listing)["mine"]["enabled"] and "brought" in _servers(listing)


async def test_a_prompt_sent_while_the_servers_restart_is_refused_out_loud(
    tmp_path: Path,
) -> None:
    """The host would refuse the turn without a word; the page hears why."""
    from makker.interfaces.server.stream import _SessionStream

    session = Session.create(
        julia=FakeJulia(), simulator=make_fake_adapter(tmp_path), state_root=tmp_path / "state"
    )
    host = SessionHost(session=session, agent=None, workspace=tmp_path)
    host._rebuilding = True
    stream = _SessionStream(host)
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    stream._send = send  # type: ignore[method-assign]
    await stream._start_prompt("hello")
    assert sent[-1]["type"] == "error" and "MCP servers" in sent[-1]["message"]
    assert stream._turn is None
