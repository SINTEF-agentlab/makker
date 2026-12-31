"""The Settings dialog's routes: what is saved, what counts, and what a launch fixes."""

from __future__ import annotations

from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from _config import write_config
from makker.agent.approval import ApprovalMode
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.lab.fakes import FakeJulia
from makker.paths import user_config_path
from makker.session import Session
from makker.session_host import SessionHost
from makker.user_config import load_user_config
from makker.workspace import load_workspace_config


@pytest.fixture(autouse=True)
def _environment(monkeypatch) -> None:
    monkeypatch.setattr("makker.interfaces.server.routes.settings.has_display", lambda: True)
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")
    for name in (
        "MAKKER_MODEL",
        "MAKKER_JULIA_THREADS",
        "MAKKER_MAX_LIVE_SESSIONS",
        "MAKKER_NO_UPDATE_CHECK",
        "MAKKER_SYSIMAGE",
        "OPM_FLOW",
    ):
        monkeypatch.delenv(name, raising=False)


def _client(tmp_path: Path, **launch) -> tuple[TestClient, SessionManager, list[dict]]:
    started: list[dict] = []

    async def host_factory(**kwargs) -> SessionHost:
        started.append(kwargs)
        session = Session.create(
            julia=FakeJulia(), session_id=kwargs["session_id"], state_root=tmp_path / "state"
        )
        return SessionHost(
            session=session, agent=None, workspace=tmp_path, exit_stack=AsyncExitStack()
        )

    manager = SessionManager(host_factory=host_factory)
    return TestClient(create_app(manager, **launch)), manager, started


def test_a_saved_setting_counts_from_the_next_session_and_goes_back(tmp_path: Path) -> None:
    client, _, started = _client(tmp_path)
    with client:
        before = client.get("/settings").json()
        assert before["user"]["approval_mode"] == {"value": None, "default": "ask", "set_by": None}
        assert before["project"]["folder"] == str(tmp_path)

        change = {"approval_mode": "workspace", "model": "openai:gpt-7", "julia_threads": 3}
        after = client.post("/settings", json=change).json()
        assert {name: after["user"][name]["value"] for name in change} == change
        assert after["project"]["start_model"] == "openai:gpt-7"
        client.post("/sessions", json={})
        assert started[-1]["approval_mode"] == "workspace"
        assert started[-1]["model"] == "openai:gpt-7"

        # What the request leaves out stays; null goes back to the default.
        client.post("/settings", json={"approval_mode": None})
        assert load_user_config().approval_mode is None
        assert load_user_config().julia_threads == 3


@pytest.mark.parametrize(
    "change",
    [
        {"approval_mode": "never"},
        {"julia_threads": 0},
        {"julia_threads": "many"},
        {"job_cores": 0},
        {"max_live_sessions": 0},
        {"compact_at": 30},
        {"model": "no-provider"},
    ],
)
def test_a_value_that_makes_no_sense_is_refused(tmp_path: Path, change: dict) -> None:
    client, _, _ = _client(tmp_path)
    with client:
        assert client.post("/settings", json=change).status_code in (400, 422)
    assert not user_config_path().exists()


def test_what_the_launch_fixes_is_said(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MAKKER_MAX_LIVE_SESSIONS", "9")
    monkeypatch.setenv("MAKKER_NO_UPDATE_CHECK", "1")
    client, _, _ = _client(
        tmp_path, default_model="openai:gpt-7", default_approval_mode="auto", threads="2"
    )
    with client:
        user = client.post("/settings", json={"model": "openai:gpt-6"}).json()["user"]
    fixed = {name: (each["value"], each["set_by"]) for name, each in user.items()}
    assert fixed == {
        "model": ("openai:gpt-7", "--model"),
        "approval_mode": ("auto", "--approval-mode"),
        "compact_at": (None, None),
        "julia_threads": (2, "--threads"),
        "job_cores": (None, None),
        "max_live_sessions": (9, "MAKKER_MAX_LIVE_SESSIONS"),
        "update_check": (False, "MAKKER_NO_UPDATE_CHECK"),
        "next_steps": (None, None),
        "computer_use": (None, None),
    }


def test_computer_use_is_off_until_the_user_says_so_and_then_the_open_chats_have_it(
    tmp_path: Path, monkeypatch
) -> None:
    client, manager, _ = _client(tmp_path)
    looked: list[bool | None] = []
    with client:
        host = manager.get(client.post("/sessions", json={}).json()["session_id"])
        monkeypatch.setattr(
            host, "recheck_plugins", lambda: looked.append(load_user_config().computer_use)
        )
        assert client.get("/settings").json()["user"]["computer_use"]["default"] is False
        for on in (True, False):
            user = client.post("/settings", json={"computer_use": on}).json()["user"]
            assert user["computer_use"]["value"] is on
        client.post("/settings", json={"update_check": False})
        assert looked == [True, False]

        monkeypatch.setattr("makker.interfaces.server.routes.settings.has_display", lambda: False)
        assert client.get("/settings").json()["user"]["computer_use"] is None


def test_the_projects_own_settings_go_in_its_config(tmp_path: Path) -> None:
    write_config(tmp_path, plugins=["opm"])
    client, _, _ = _client(tmp_path)
    with client:
        client.post("/settings", json={"model": "openai:gpt-6"})
        project = client.get("/settings").json()["project"]
        assert project["model"] == {"value": None, "default": "openai:gpt-6", "set_by": None}
        assert project["python_for"] == ["OPM Flow"]
        assert project["sysimage"] is None  # no image here, and nothing said of one

        change = {"model": "openai:gpt-7", "sysimage": False}
        project = client.post("/settings/project", json=change).json()["project"]
        assert project["start_model"] == "openai:gpt-7"
        assert project["sysimage"]["value"] is False
    assert load_workspace_config(tmp_path).plugins == ("opm",)


def test_a_program_is_found_where_the_user_says_and_its_sessions_look_again(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("makker.plugins.requirements.shutil.which", lambda name: None)
    flow = tmp_path / "flow.exe"
    flow.touch(mode=0o755)
    client, manager, _ = _client(tmp_path)
    looked: list[str] = []

    def programs(listing: dict) -> dict[str, dict]:
        return {program["name"]: program for program in listing["programs"]}

    with client:
        for uses in ("flow", "other"):
            sid = client.post("/sessions", json={}).json()["session_id"]
            host = manager.get(sid)
            item = SimpleNamespace(executables=(SimpleNamespace(name=uses),))
            host.plugin_folders = [(item, [])]
            monkeypatch.setattr(host, "recheck_plugins", lambda uses=uses: looked.append(uses))

        found = programs(client.get("/settings").json())["flow"]
        assert found["path"] is None and "OPM Flow" in found["used_by"]

        missing = {"name": "flow", "path": str(tmp_path / "nowhere")}
        assert client.post("/settings/programs", json=missing).status_code == 400
        assert looked == []

        saved = client.post("/settings/programs", json={"name": "flow", "path": str(flow)}).json()
        assert programs(saved)["flow"]["path"] == programs(saved)["flow"]["saved"] == str(flow)
        assert looked == ["flow"]
        gone = client.post("/settings/programs", json={"name": "flow", "path": None}).json()
        assert programs(gone)["flow"]["path"] is None


def test_the_program_of_a_plugin_named_by_its_folder_is_listed(tmp_path: Path) -> None:
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "plugin.toml").write_text(
        'name = "mine"\ntitle = "Mine"\ndescription = "x"\n[[executable]]\nname = "solver"\n'
    )
    write_config(tmp_path, plugins=["./mine"])
    client, _, _ = _client(tmp_path)
    with client:
        programs = {p["name"]: p for p in client.get("/settings").json()["programs"]}
    assert programs["solver"]["used_by"] == ["Mine"] and "flow" in programs


def test_a_reopened_chat_never_asks_less_than_the_user_chose_in_it(tmp_path: Path) -> None:
    from makker.session import resumed_approval

    client, manager, _ = _client(tmp_path)
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        host = manager.get(sid)
        host.approval.mode = ApprovalMode.AUTO
        host.set_approval_mode("ask")
    folder = host.session.state_dir
    assert resumed_approval("auto", folder) == "ask"
    # One that asks less is not brought back.
    host.set_approval_mode("auto")
    assert resumed_approval("workspace", folder) == "workspace"
    assert resumed_approval(None, folder) == "ask"
    assert resumed_approval("auto", tmp_path) == "auto"  # nothing chosen


def test_ollama_is_looked_for_where_the_user_says(tmp_path: Path, monkeypatch) -> None:
    from makker import ollama_client

    async def answers() -> bool:
        return ollama_client.host() == "http://gpu:11434"

    async def models() -> list[str]:
        return ["qwen3:0.6b"]

    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.setattr(ollama_client, "is_reachable", answers)
    monkeypatch.setattr(ollama_client, "installed_models", models)
    here = {"origin": "http://127.0.0.1:8765", "host": "127.0.0.1:8765"}
    client, _, _ = _client(tmp_path)
    with client:
        before = client.get("/ollama").json()
        assert (before["address"], before["running"]) == ("http://localhost:11434", False)
        # The client sends a hosted account's key along, as with a provider.
        assert client.post("/ollama", json={"address": "gpu"}).status_code == 403

        saved = client.post("/ollama", json={"address": "gpu"}, headers=here).json()
        assert saved["address"] == saved["saved"] == "http://gpu:11434"
        assert (saved["running"], saved["models"]) == (True, 1)
        for wrong in ("ftp://gpu", "http://", "my server", "gpu:port"):
            assert client.post("/ollama", json={"address": wrong}, headers=here).status_code == 400
        assert load_user_config().ollama_host == "http://gpu:11434"

        monkeypatch.setenv("OLLAMA_HOST", "box:1234")
        fixed = client.get("/ollama").json()
        assert (fixed["address"], fixed["set_by"]) == ("http://box:1234", "OLLAMA_HOST")
        client.post("/ollama", json={"address": None}, headers=here)
        assert load_user_config().ollama_host is None


def test_a_config_that_cannot_be_read_is_said_and_kept(tmp_path: Path) -> None:
    user_config_path().parent.mkdir(parents=True, exist_ok=True)
    user_config_path().write_text("model = ")
    client, _, _ = _client(tmp_path)
    with client:
        for answer in (client.get("/settings"), client.post("/settings", json={"model": None})):
            assert answer.status_code == 400
            assert str(user_config_path()) in answer.json()["detail"]
    assert user_config_path().read_text() == "model = "
