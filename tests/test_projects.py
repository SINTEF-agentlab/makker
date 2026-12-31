"""Several projects in one process: a session works in its own folder, whatever
folder the process was started in, and the folders with sessions are a list."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from makker import projects
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionManager
from makker.paths import workspace_memory_dir, workspace_state_dir
from makker.session import Session


@pytest.fixture
def folders(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    """The folder the process was started in, and another project."""
    monkeypatch.setattr("makker.paths._state_home_override", tmp_path / "state")
    here, other = (tmp_path / "here").resolve(), (tmp_path / "other").resolve()
    here.mkdir()
    other.mkdir()
    monkeypatch.setattr("makker.paths._workspace_root_override", here)
    return here, other


# --- the session's own folder -------------------------------------------------


def test_a_session_keeps_its_record_and_its_output_by_its_own_folder(
    folders: tuple[Path, Path],
) -> None:
    here, other = folders
    session = Session.create(julia=None, workspace=other)
    try:
        assert session.workspace == other
        assert session.state_dir.parent.parent == workspace_state_dir(other)
        assert session.output_dir.is_relative_to(other)
        assert not (here / "makker-output").exists()
    finally:
        session.finalize()

    again = Session.resume(julia=None, session_id=session.session_id, workspace=other)
    try:
        assert again.state_dir == session.state_dir
        assert again.output_dir == session.output_dir
    finally:
        again.finalize()
    with pytest.raises(FileNotFoundError):  # the process's folder has no such session
        Session.resume(julia=None, session_id=session.session_id)


async def test_the_agents_files_skills_and_memory_are_the_session_folders(
    folders: tuple[Path, Path],
) -> None:
    from langchain_core.messages import ToolMessage
    from langgraph.checkpoint.memory import MemorySaver

    from makker.agent.builder import build_agent
    from makker.agent.turns import TurnRunner
    from makker.lab.fakes import make_scripted_model, scripted_final, scripted_tool_call

    here, other = folders
    skill = other / ".agents" / "skills" / "local-way"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: local-way\ndescription: How this project does it.\n---\nSo.\n",
        encoding="utf-8",
    )
    session = Session.create(julia=None, workspace=other)
    model = make_scripted_model(
        [
            scripted_tool_call(
                tool_name="write_file",
                args={"file_path": "note.txt", "content": "kept"},
                tool_call_id="call_write",
            ),
            scripted_tool_call(
                tool_name="execute",
                args={"command": "cd" if os.name == "nt" else "pwd"},
                tool_call_id="call_pwd",
            ),
            scripted_final("Done."),
        ]
    )
    agent, _ = build_agent(session, model=model, approval_mode="auto", checkpointer=MemorySaver())
    runner = TurnRunner(agent, thread_id=session.session_id, trace=session.trace)
    try:
        result = await runner.run_prompt("Write the note and say where you are.")
    finally:
        session.finalize()

    assert (other / "note.txt").read_text(encoding="utf-8") == "kept"
    assert not (here / "note.txt").exists()
    shell = [m for m in result.messages if isinstance(m, ToolMessage) and m.name == "execute"]
    assert os.path.realpath(str(shell[0].content).strip().splitlines()[0]) == str(other)
    assert workspace_memory_dir(other).is_dir()
    assert not workspace_memory_dir(here).exists()
    state = await agent.aget_state({"configurable": {"thread_id": session.session_id}})
    assert "local-way" in [s["name"] for s in state.values.get("skills_metadata", [])]


# --- the list of projects -----------------------------------------------------


def test_a_folder_with_a_session_is_a_project_until_it_is_taken_off_or_gone(
    folders: tuple[Path, Path],
) -> None:
    here, other = folders
    assert projects.known() == []
    projects.record(here)
    projects.record(other)
    os.utime(workspace_state_dir(here) / "path", (1, 1))  # used long ago
    assert [p.path for p in projects.known()] == [other, here]

    projects.forget(other)
    assert [p.path for p in projects.known()] == [here]
    here.rmdir()
    assert projects.known() == []  # a folder that is gone is not listed


def test_a_folder_that_cannot_be_looked_at_leaves_the_others_listed(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """What Python 3.12 and 3.13 do for a folder under one that may not be entered."""
    third = (tmp_path / "third").resolve()
    third.mkdir()
    for folder in (*folders, third):
        projects.record(folder)
    # The one the list comes to first, whichever that is on this system.
    locked = projects._recorded(next(workspace_state_dir(third).parent.iterdir()))
    is_dir = Path.is_dir

    def refused(self: Path) -> bool:
        if self == locked:
            raise PermissionError(13, "Permission denied", str(self))
        return is_dir(self)

    monkeypatch.setattr(Path, "is_dir", refused)
    assert {p.path for p in projects.known()} == {*folders, third} - {locked}


def test_a_record_copied_from_another_place_names_no_project(
    folders: tuple[Path, Path],
) -> None:
    _, other = folders
    stray = workspace_state_dir(other).with_name("0123456789ab")
    stray.mkdir(parents=True)
    (stray / "path").write_text(f"{other}\n", encoding="utf-8")
    assert projects.known() == []


def test_a_stored_session_is_found_in_whichever_project_has_it(
    folders: tuple[Path, Path],
) -> None:
    here, other = folders
    session = Session.create(julia=None, workspace=other)
    session.finalize()
    assert projects.find_session(session.session_id, first=here) is None  # not listed yet
    projects.record(other)
    assert projects.find_session(session.session_id, first=here) == (session.state_dir, other)


# --- the server ---------------------------------------------------------------


class _Host:
    """What the routes read of a live session."""

    def __init__(self, session_id: str, workspace: Path | None) -> None:
        self.session_id, self.workspace, self.model = session_id, workspace, None
        self.attached = self.busy = self.rebuilding = self.changing = self.holds_work = False
        self.awaits_approval = self.writing_study = False

    def set_host_context(self, *_a: Any, **_k: Any) -> None:
        return None

    @property
    def session(self) -> Any:
        return self

    host_api = host_context = None

    async def aclose(self) -> None:
        return None


@pytest.fixture
def server(folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr("makker.recent_models.record_recent_model", lambda _m: None)
    started: list[dict[str, Any]] = []

    async def factory(**kwargs: Any) -> _Host:
        started.append(kwargs)
        return _Host(kwargs["session_id"] or f"new-{len(started)}", kwargs["workspace"])

    app = create_app(SessionManager(host_factory=factory), ui=False)
    with TestClient(app) as client:
        yield client, started


def test_the_list_leads_with_the_servers_folder_and_open_folder_adds_one(
    folders: tuple[Path, Path], server
) -> None:
    here, other = folders
    client, _ = server
    assert client.get("/projects").json() == {
        "projects": [{"path": str(here), "name": "here", "launch": True}],
        "needs_folder": False,
    }

    opened = client.post("/projects", json={"path": str(other)})
    assert opened.json() == {"path": str(other), "name": "other", "launch": False}
    assert [p["name"] for p in client.get("/projects").json()["projects"]] == ["here", "other"]

    assert client.post("/projects", json={"path": "other"}).status_code == 400
    assert client.post("/projects", json={"path": str(other / "none")}).status_code == 404
    assert client.post("/projects", json={"path": str(Path.home())}).status_code == 400

    assert client.delete("/projects", params={"path": str(here)}).status_code == 400
    assert client.delete("/projects", params={"path": str(other)}).json() == {"ok": True}
    assert [p["name"] for p in client.get("/projects").json()["projects"]] == ["here"]


def test_open_folder_makes_a_missing_folder_when_asked(folders: tuple[Path, Path], server) -> None:
    _, other = folders
    client, _ = server
    new = other / "studies" / "co2-study"

    assert client.post("/projects", json={"path": str(new)}).status_code == 404
    assert not new.exists()

    opened = client.post("/projects", json={"path": str(new), "create": True})
    assert opened.json() == {"path": str(new), "name": "co2-study", "launch": False}
    assert new.is_dir()
    # Not a new folder: the user is told rather than put in one with other files.
    taken = client.post("/projects", json={"path": str(other), "create": True})
    assert (taken.status_code, taken.json()["detail"]) == (409, f"{other} is already there.")
    assert client.post("/projects", json={"path": "co2", "create": True}).status_code == 400
    assert not Path("co2").exists()


def test_a_project_whose_config_cannot_be_read_is_answered_with_the_line(
    folders: tuple[Path, Path], server
) -> None:
    _, other = folders
    client, started = server
    path = other / ".makker" / "config.toml"
    path.parent.mkdir()
    path.write_text('plugins = ["tides"\n', encoding="utf-8")

    refused = client.post("/sessions", json={"workspace": str(other)})

    assert refused.status_code == 400 and started == []
    assert refused.json() == {
        "detail": f"{path} is not valid TOML: Unclosed array (at end of document)."
    }


def test_a_listed_project_downloads_as_one_zip(folders: tuple[Path, Path], server) -> None:
    import io
    import zipfile

    here, other = folders
    client, _ = server
    (here / "case.jl").write_text("run()", encoding="utf-8")
    (here / "results").mkdir()
    (here / "results" / "rates.csv").write_bytes(b"day,rate\n" * 200_000)  # several pieces
    (here / ".makker" / "python-env" / "bin").mkdir(parents=True)
    (here / ".makker" / "python-env" / "bin" / "python").write_text("", encoding="utf-8")
    (here / ".makker" / "config.toml").write_text("", encoding="utf-8")
    try:
        (here / "elsewhere").symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("this system does not let the test make a link")
    old = here / "unpacked.txt"  # dated before 1980, as an unpacked archive's can be
    old.write_text("old", encoding="utf-8")
    os.utime(old, (0, 0))

    got = client.get("/projects/archive", params={"path": str(here)})
    assert got.status_code == 200
    assert got.headers["content-disposition"] == 'attachment; filename="here.zip"'
    with zipfile.ZipFile(io.BytesIO(got.content)) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert archive.read("here/results/rates.csv") == b"day,rate\n" * 200_000
    # The Python environment is made again where it is needed.
    assert {"here/case.jl", "here/results/rates.csv", "here/.makker/config.toml"} <= names
    assert "here/unpacked.txt" in names
    assert not any("python-env" in name or "elsewhere" in name for name in names)

    # A name a header cannot carry is cut down to plain characters.
    from makker.interfaces.server.archive import download

    named = download("flóð 日本", None).headers["content-disposition"]
    assert named == 'attachment; filename="fl-----.zip"'

    # Only a project on the list.
    assert client.get("/projects/archive", params={"path": str(other)}).status_code == 404
    assert client.get("/projects/archive", params={"path": "here"}).status_code == 404


def test_a_project_download_leaves_its_keys_out(folders: tuple[Path, Path], server) -> None:
    import io
    import zipfile

    here, _ = folders
    client, _ = server
    for name in (".env", ".env.local", ".mcp.json"):
        (here / name).write_text("OPENAI_API_KEY=secret\n", encoding="utf-8")
    (here / "case").mkdir()
    (here / "case" / ".env").write_text("STEPS=4\n", encoding="utf-8")

    got = client.get("/projects/archive", params={"path": str(here)})

    with zipfile.ZipFile(io.BytesIO(got.content)) as archive:
        names = set(archive.namelist())
    # Only the project's own files with keys; a run's own settings come along.
    assert names == {"here/case/.env"}


def test_a_file_that_grows_while_it_is_read_is_cut_where_it_ended_before(tmp_path: Path) -> None:
    """Its place in the zip was made for the size it had; more would not fit a large one."""
    import io
    import zipfile

    from makker.interfaces.server.archive import _zipped

    folder = tmp_path / "run"
    folder.mkdir()
    results = folder / "results.bin"
    results.write_bytes(b"a" * (3 << 20))
    pieces = _zipped("run", folder, (), {})
    got = [next(pieces)]
    with results.open("ab") as more:  # the simulator writes on
        more.write(b"b" * (2 << 20))
    got.extend(pieces)

    with zipfile.ZipFile(io.BytesIO(b"".join(got))) as archive:
        assert archive.testzip() is None
        assert archive.read("run/results.bin") == b"a" * (3 << 20)


def test_a_typed_path_is_completed_to_the_folders_it_can_go_on_to(
    folders: tuple[Path, Path], server
) -> None:
    here, _ = folders
    client, _ = server
    (here.parent / "Odd").mkdir()
    (here.parent / ".hidden").mkdir()
    (here.parent / "other.txt").write_text("a file", encoding="utf-8")

    def names(prefix: str) -> list[str]:
        found = client.get("/folders", params={"prefix": prefix}).json()["folders"]
        return [Path(f).name for f in found]

    assert names(f"{here.parent}{os.sep}o") == ["Odd", "other"]
    assert names(f"{here.parent}{os.sep}") == ["here", "Odd", "other"]
    assert names(f"{here.parent}{os.sep}.h") == [".hidden"]
    assert names("o") == [] and names("") == []
    assert names(str(here.parent / "nowhere") + os.sep) == []


def test_a_chat_starts_in_the_project_it_names(folders: tuple[Path, Path], server) -> None:
    here, other = folders
    client, started = server

    assert client.post("/sessions", json={}).status_code == 200
    assert started[-1]["workspace"] is None

    assert client.post("/sessions", json={"workspace": str(other)}).status_code == 200
    assert started[-1]["workspace"] == other
    theirs = client.get("/start", params={"workspace": str(other)}).json()
    assert "default" not in theirs and theirs["welcome"]["display_name"] == ""

    # Naming the server's own folder is the same as naming none.
    assert client.post("/sessions", json={"workspace": str(here)}).status_code == 200
    assert started[-1]["workspace"] is None
    assert client.post("/sessions", json={"workspace": str(other / "x")}).status_code == 404


def test_history_is_a_projects_own_and_a_stored_session_resumes_in_its_folder(
    folders: tuple[Path, Path], server
) -> None:
    from makker.trace.schema import MESSAGE_USER

    here, other = folders
    client, started = server
    mine = Session.create(julia=None, workspace=here)
    theirs = Session.create(julia=None, workspace=other)
    for session, said in ((mine, "about here"), (theirs, "about there")):
        session.trace.append(MESSAGE_USER, {"content": said})
        session.finalize()
    projects.record(other)

    def titles(**params: str) -> list[str]:
        return [
            s["title"] for s in client.get("/sessions/history", params=params).json()["sessions"]
        ]

    assert titles() == ["about here"]
    assert titles(workspace=str(other)) == ["about there"]

    assert client.post(f"/sessions/{theirs.session_id}/resume", json={}).status_code == 200
    assert started[-1]["workspace"] == other
    assert client.post(f"/sessions/{mine.session_id}/resume", json={}).status_code == 200
    assert started[-1]["workspace"] is None
    # Its conversation is read from its own project's record too.
    client.delete(f"/sessions/{theirs.session_id}")
    said = client.get(f"/sessions/{theirs.session_id}/messages").json()["messages"]
    assert [m["text"] for m in said if m.get("type") == "user"] == ["about there"]


def test_started_in_the_home_folder_the_server_has_the_listed_projects_and_none_of_its_own(
    folders: tuple[Path, Path], server, monkeypatch: pytest.MonkeyPatch
) -> None:
    here, other = folders
    client, started = server
    monkeypatch.setattr(Path, "home", lambda: here)

    assert client.get("/projects").json() == {"projects": [], "needs_folder": True}
    refused = client.post("/sessions", json={})
    assert refused.status_code == 400 and "Open a folder" in refused.json()["detail"]
    assert client.post("/projects", json={"path": str(here)}).status_code == 400
    assert not started

    assert client.post("/projects", json={"path": str(other)}).status_code == 200
    assert client.get("/projects").json()["projects"] == [
        {"path": str(other), "name": "other", "launch": False}
    ]
    assert client.post("/sessions", json={"workspace": str(other)}).status_code == 200
    assert started[-1]["workspace"] == other


def test_makker_in_the_home_folder_serves_the_list_and_a_named_home_folder_is_refused(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    from makker.interfaces.cli import web

    here, _ = folders
    monkeypatch.setattr(Path, "home", lambda: here)
    monkeypatch.chdir(here)
    monkeypatch.setattr("makker.update_check.notify_at_launch", lambda: None)
    served: list[Any] = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: served.append(self))
    state = ["--state-home", str(here.parent / "state"), "--no-browser"]

    assert web.run(web.build_parser().parse_args(state)) == 1  # the stand-in never "started"
    assert len(served) == 1
    assert "open one in the window" in capsys.readouterr().err
    # A plugin named there has no project to go on, and is said to be left out.
    assert web.run(web.build_parser().parse_args([*state, "--plugin", "opm"])) == 1
    assert "--plugin is left out" in capsys.readouterr().err
    assert len(served) == 2

    assert web.run(web.build_parser().parse_args([*state, "--workspace", str(here)])) == 2
    assert len(served) == 2
    assert "not used as one" in capsys.readouterr().err
