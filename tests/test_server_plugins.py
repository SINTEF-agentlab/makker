"""The Plugins dialog's routes: what a session works with, and turning one on or off."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.plugins.finding import project_plugins_dir
from makker.plugins.folder import AgentCanAdd
from makker.python.env import python_env_dir
from makker.session import Session
from makker.session_host import SessionHost
from makker.workspace import load_workspace_config


@pytest.fixture(autouse=True)
def _placeholder_key(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")


def _client(tmp_path: Path) -> tuple[TestClient, SessionManager]:
    async def host_factory(**kwargs) -> SessionHost:
        session = Session.create(
            julia=None,
            session_id=kwargs.get("session_id"),
            state_root=tmp_path / "state",
        )
        # No agent to rebuild: the routes and the session's list are under test.
        return SessionHost(session=session, agent=None, workspace=tmp_path)

    manager = SessionManager(host_factory=host_factory)
    return TestClient(create_app(manager)), manager


def _plugin(root: Path, name: str, title: str) -> Path:
    root.mkdir(parents=True)
    (root / "plugin.toml").write_text(
        f'name = "{name}"\ntitle = "{title}"\ndescription = "Work with tide tables."\n'
        '[python]\npackages = ["tidepackage"]\n',
        encoding="utf-8",
    )
    (root / ".mcp.json").write_text(
        '{"mcpServers": {"tide-server": {"command": "tides"}}}', encoding="utf-8"
    )
    return root


def _by_name(listing: dict) -> dict[str, dict]:
    return {plugin["name"]: plugin for plugin in listing["plugins"]}


def test_the_dialog_lists_plugins_and_turns_them_on_and_off(tmp_path: Path) -> None:
    _plugin(project_plugins_dir(tmp_path) / "tides", "tides", "Tides")
    elsewhere = _plugin(tmp_path / "elsewhere" / "currents", "currents", "Currents")
    client, manager = _client(tmp_path)
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        url = f"/sessions/{sid}/plugins"

        assert client.get(url).json()["changing"] is None  # no change under way
        listed = _by_name(client.get(url).json())
        assert listed["jutuldarcy"]["origin"] == "bundled" and not listed["jutuldarcy"]["on"]
        tides = listed["tides"]
        assert tides["label"] == "Tides" and tides["description"] == "Work with tide tables."
        assert tides["origin"] == "project" and not tides["on"] and tides["needs"] == []

        tides = _by_name(client.post(url, json={"name": "tides", "on": True}).json())["tides"]
        assert tides["on"] and tides["servers"] == ["tide-server"]
        # What it needs, and whether that is here.
        [need] = tides["needs"]
        assert need["what"] == "Python package tidepackage" and not need["ready"]
        assert need["kind"] == "package"
        assert "%pip install tidepackage" in need["detail"]
        # Installed while the session runs: the list reads it as there.
        site = python_env_dir(tmp_path) / "lib" / "python3.12" / "site-packages"
        (site / "tidepackage-1.0.dist-info").mkdir(parents=True)
        [need] = _by_name(client.get(url).json())["tides"]["needs"]
        assert need["ready"]
        assert manager.get(sid).plugin_entries == ("tides",)
        assert load_workspace_config(tmp_path).plugins == ("tides",)

        # A folder named by its path is listed under that path once it is on.
        listed = _by_name(client.post(url, json={"name": str(elsewhere), "on": True}).json())
        [by_path] = [p for p in listed.values() if p["label"] == "Currents"]
        assert by_path["on"] and by_path["origin"] == "path"
        assert by_path["servers"] == ["tide-server"]
        listed = _by_name(client.post(url, json={"name": by_path["name"], "on": False}).json())
        assert "Currents" not in {p["label"] for p in listed.values()}

        # A simulator counts from the next session: this one has no Julia for it.
        sim = _by_name(client.post(url, json={"name": "jutuldarcy", "on": True}).json())
        assert sim["jutuldarcy"]["on"] and sim["jutuldarcy"]["note"] == "From the next session"

        off = _by_name(client.post(url, json={"name": "tides", "on": False}).json())["tides"]
        assert not off["on"] and off["servers"] == []

        assert client.post(url, json={"name": "nothing", "on": True}).status_code == 400
        assert client.post(url, json={"name": "tides", "on": False}).status_code == 400
        # Added while a turn runs: on the list, and the agent gets it at the turn's end.
        manager.get(sid)._driving = 1  # a turn under way
        waits = _by_name(client.post(url, json={"name": "tides", "on": True}).json())["tides"]
        assert waits["on"] and waits["note"] == "When this turn ends"
        manager.get(sid)._driving = 0
        manager.get(sid)._rebuilding = True
        refused = client.post(url, json={"name": "tides", "on": False})
        assert refused.status_code == 409 and "changing its plugins" in refused.json()["detail"]
        manager.get(sid)._rebuilding = False
        assert client.get("/sessions/unknown/plugins").status_code == 404

        # One the agent can add (it starts Julia again) says so, for the page's button.
        async def refuse(**_: object) -> None:
            raise AgentCanAdd("JutulDarcy needs other versions: ask the agent to add it")

        manager.get(sid).change_plugins = refuse
        refused = client.post(url, json={"name": "jutuldarcy", "on": True})
        assert refused.status_code == 400
        assert refused.json()["detail"] == {
            "message": "JutulDarcy needs other versions: ask the agent to add it",
            "agent": True,
        }


def test_a_plugin_is_listed_first_with_what_it_brings_after_it(tmp_path: Path) -> None:
    _plugin(project_plugins_dir(tmp_path) / "tides", "tides", "Tides")
    suite = project_plugins_dir(tmp_path) / "zsuite"
    suite.mkdir(parents=True)
    (suite / "plugin.toml").write_text(
        'name = "zsuite"\ntitle = "Suite"\nhints = "x"\nplugins = ["tides"]\n', encoding="utf-8"
    )
    client, _ = _client(tmp_path)
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        url = f"/sessions/{sid}/plugins"
        listed = client.post(url, json={"name": "zsuite", "on": True}).json()["plugins"]
    assert [(p["name"], p["on"], p["note"]) for p in listed[:2]] == [
        ("zsuite", True, ""),
        ("tides", True, "With Suite"),
    ]
    assert not any(p["on"] for p in listed[2:])


def test_the_listing_says_which_environment_each_repl_is_on(tmp_path: Path) -> None:
    from makker.julia.repl import JuliaRepl
    from makker.python.session import PythonRepl

    async def host_factory(**kwargs) -> SessionHost:
        julia = JuliaRepl(tmp_path, start=lambda env: None)
        julia.chosen = tmp_path / "study"
        python = PythonRepl(tmp_path)
        # Julia's process has ended (`exit()` in the REPL); Python's runs.
        julia._kernel = SimpleNamespace(running=False)
        python._kernel = SimpleNamespace(running=True)
        session = Session.create(julia=julia, state_root=tmp_path / "state")
        session.python = python
        return SessionHost(session=session, agent=None, workspace=tmp_path)

    with TestClient(create_app(SessionManager(host_factory=host_factory))) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        repls = client.get(f"/sessions/{sid}/plugins").json()["repls"]
    assert repls == [
        {"name": "Julia", "environment": str(tmp_path / "study"), "running": False},
        {"name": "Python", "environment": None, "running": True},
    ]


def test_a_project_plugin_on_the_list_by_its_path_is_listed_once(tmp_path: Path) -> None:
    # The agent adds a plugin it wrote into the project by the folder's path.
    folder = _plugin(project_plugins_dir(tmp_path) / "tides", "tides", "Tides")
    client, _ = _client(tmp_path)
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        listed = client.post(f"/sessions/{sid}/plugins", json={"name": str(folder), "on": True})
        tides = [p for p in listed.json()["plugins"] if p["label"] == "Tides"]
        assert len(tides) == 1 and tides[0]["on"]
