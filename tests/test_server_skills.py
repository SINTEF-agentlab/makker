"""The Skills dialog's routes: list, view, upload, write, turn off, and remove."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from makker.agent.skills import project_skills_dir, user_skills_dir
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.lab.fakes import FakeJulia, ScriptedV3Agent
from makker.plugins.base import Plugin
from makker.session import Session
from makker.session_host import SessionHost
from makker.user_config import load_user_config


@pytest.fixture(autouse=True)
def _placeholder_key(monkeypatch) -> None:
    # Creating a session checks the default model has a key; the fake agent needs none.
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")


def _client(tmp_path: Path) -> tuple[TestClient, SessionManager]:
    async def host_factory(**kwargs) -> SessionHost:
        session = Session.create(
            julia=FakeJulia(),
            session_id=kwargs.get("session_id"),
            state_root=tmp_path,
        )
        return SessionHost(session=session, agent=ScriptedV3Agent([]))

    manager = SessionManager(host_factory=host_factory)
    return TestClient(create_app(manager)), manager


def _zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buffer.getvalue()


def _by_name(listing: dict) -> dict[str, dict]:
    return {skill["name"]: skill for skill in listing["skills"] if skill["error"] is None}


def test_the_dialog_can_add_view_turn_off_and_remove_skills(tmp_path: Path) -> None:
    client, manager = _client(tmp_path)
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        manager.get(sid).workspace = tmp_path  # type: ignore[union-attr]

        listing = client.get(f"/sessions/{sid}/skills").json()
        assert [f["scope"] for f in listing["folders"]][-3:] == ["agents", "user", "project"]
        assert _by_name(listing)["plotting-basics"]["scope"] == "bundled"

        upload = client.post(
            f"/sessions/{sid}/skills/upload",
            files={"file": ("calibrate.zip", _zip({"calibrate/SKILL.md": _skill("calibrate")}))},
            data={"scope": "project"},
        )
        assert upload.status_code == 200, upload.text
        assert _by_name(upload.json())["calibrate"]["scope"] == "project"
        assert (project_skills_dir(tmp_path) / "calibrate" / "SKILL.md").is_file()

        written = client.post(
            f"/sessions/{sid}/skills",
            json={
                "name": "plotting-basics",
                "description": "My plots: label axes with units.",
                "body": "# Plots\n\nAlways label axes.",
            },
        )
        assert written.status_code == 200, written.text
        mine = _by_name(written.json())["plotting-basics"]
        assert mine["scope"] == "user" and mine["replaces"] == ["Built-in"]
        text = (user_skills_dir() / "plotting-basics" / "SKILL.md").read_text()
        assert text.startswith("---\nname: plotting-basics\ndescription: 'My plots: label")

        page = client.get(f"/sessions/{sid}/skills/plotting-basics/page")
        assert page.status_code == 200 and "Always label axes." in page.text
        builtin = client.get(f"/sessions/{sid}/skills/plotting-basics/page?source=Built-in")
        assert "plot_julia" in builtin.text

        off = client.patch(f"/sessions/{sid}/skills/calibrate", json={"enabled": False})
        assert _by_name(off.json())["calibrate"]["enabled"] is False
        assert load_user_config().disabled_skills == ("calibrate",)

        removed = client.delete(f"/sessions/{sid}/skills/calibrate?scope=project")
        assert "calibrate" not in _by_name(removed.json())
        assert client.delete(f"/sessions/{sid}/skills/ensembles").status_code == 404


def test_the_dialog_lists_the_guides_of_the_sessions_plugins(tmp_path: Path) -> None:
    guide = tmp_path / "flow" / "skills" / "flow-running"
    guide.mkdir(parents=True)
    (guide / "SKILL.md").write_text(_skill("flow-running"), encoding="utf-8")
    layer = Plugin(name="flow", skill_dirs=((str(guide.parent), "Flow"),))

    async def host_factory(**kwargs) -> SessionHost:
        session = Session.create(julia=None, state_root=tmp_path)
        return SessionHost(session=session, agent=ScriptedV3Agent([]), plugins=[layer])

    with TestClient(create_app(SessionManager(host_factory=host_factory))) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        listing = client.get(f"/sessions/{sid}/skills").json()

    assert {"label": "Flow", "path": str(guide.parent), "scope": "bundled"} in listing["folders"]
    assert _by_name(listing)["flow-running"]["source"] == "Flow"


def test_delete_removes_the_skill_in_the_folder_asked_for(tmp_path: Path) -> None:
    """A broken project skill of the same name must not be deleted in its place."""
    client, _ = _client(tmp_path)
    broken = project_skills_dir(tmp_path) / "fit" / "SKILL.md"
    broken.parent.mkdir(parents=True)
    broken.write_text("# no frontmatter\n", encoding="utf-8")
    mine = user_skills_dir() / "fit" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text(_skill("fit"), encoding="utf-8")
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]

        assert client.delete(f"/sessions/{sid}/skills/fit?scope=user").status_code == 200

    assert not mine.exists()
    assert broken.exists()


def test_the_dialog_refuses_skills_that_would_not_load(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    with client:
        sid = client.post("/sessions", json={}).json()["session_id"]

        broken = client.post(
            f"/sessions/{sid}/skills/upload",
            files={"file": ("SKILL.md", b"# no frontmatter\n")},
        )
        assert broken.status_code == 400
        assert broken.json()["detail"] == (
            "SKILL.md: no frontmatter (a `---` block at the top with name and description)"
        )
        escape = client.post(
            f"/sessions/{sid}/skills/upload",
            files={"file": ("x.zip", _zip({"../evil/SKILL.md": _skill("evil")}))},
        )
        assert escape.status_code == 400 and "unsafe path" in escape.json()["detail"]
        bad_name = client.post(
            f"/sessions/{sid}/skills", json={"name": "My Skill", "description": "x"}
        )
        assert bad_name.status_code == 400 and "lowercase" in bad_name.json()["detail"]
        other = client.post(f"/sessions/{sid}/skills/upload", files={"file": ("a.txt", b"x")})
        assert other.status_code == 400


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: Does {name}.\n---\nSteps.\n"
