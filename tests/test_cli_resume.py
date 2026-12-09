"""Tests for --continue/--resume resolution and the sessions listing."""

from __future__ import annotations

import pytest


def test_run_parser_accepts_continue_and_resume() -> None:
    from makker.interfaces.cli.run import build_parser

    parser = build_parser()
    args = parser.parse_args(["--continue"])
    assert args.continue_last is True and args.resume is None
    args = parser.parse_args(["--resume"])
    assert args.resume == ""
    args = parser.parse_args(["--resume", "2026-06-12"])
    assert args.resume == "2026-06-12"


def _seed_session(sid: str, title: str | None = None) -> None:
    from makker.paths import workspace_state_dir
    from makker.session import write_last_session
    from makker.trace import TraceLog

    d = workspace_state_dir() / "sessions" / sid
    d.mkdir(parents=True, exist_ok=True)
    TraceLog(d / "trace.sqlite").close()
    if title:
        (d / "title").write_text(title, encoding="utf-8")
    write_last_session(sid)


def test_resolve_resume_id_continue_and_prefix(tmp_path) -> None:
    import pytest

    from makker.interfaces.cli.run import _resolve_resume_id, _ResumeError, build_parser

    parser = build_parser()

    # Nothing on disk yet: --continue is a clean error, a fresh run is None.
    with pytest.raises(_ResumeError):
        _resolve_resume_id(parser.parse_args(["--continue"]))
    assert _resolve_resume_id(parser.parse_args([])) is None

    _seed_session("2026-06-12-2300-bbbb", "newest")
    assert _resolve_resume_id(parser.parse_args(["--continue"])) == "2026-06-12-2300-bbbb"
    assert _resolve_resume_id(parser.parse_args(["--resume", "2026-06-12"])) == (
        "2026-06-12-2300-bbbb"
    )
    with pytest.raises(_ResumeError):
        _resolve_resume_id(parser.parse_args(["--resume", "1999"]))
    with pytest.raises(_ResumeError):
        _resolve_resume_id(parser.parse_args(["--continue", "--resume", "x"]))


def test_sessions_cli_lists_sessions(tmp_path, capsys) -> None:
    from makker.interfaces.cli import sessions as sessions_cmd

    _seed_session("2026-06-12-2300-bbbb", "newest work")
    _seed_session("2026-06-10-0900-aaaa", "older work")
    rc = sessions_cmd.run(sessions_cmd.build_parser().parse_args([]))
    out = capsys.readouterr().out
    assert rc == 0
    lines = [line for line in out.splitlines() if line.strip()]
    assert "newest work" in lines[0]
    assert "older work" in lines[1]


def test_a_plugin_named_with_continue_goes_on_the_resumed_sessions_list(monkeypatch) -> None:
    from makker.interfaces.cli import run as run_cmd
    from makker.plugins import listing
    from makker.session import session_dir

    async def started(args, config, *, resume_id):
        return 0

    _seed_session("2026-06-12-2300-bbbb")
    listing.record(session_dir("2026-06-12-2300-bbbb"), ())
    monkeypatch.setattr(run_cmd, "_run_session", started)
    monkeypatch.setattr("makker.update_check.notify_at_launch", lambda: None)
    args = run_cmd.build_parser().parse_args(["--continue", "--plugin", "opm"])
    assert run_cmd.dispatch(args) == 0
    assert listing.recorded(session_dir("2026-06-12-2300-bbbb")) == ("opm",)
    assert listing.project_list(run_cmd.workspace_root()) == ("opm",)


@pytest.mark.parametrize("typed", ["./mine", "mine"])
def test_a_folder_named_with_plugin_is_the_shells_not_the_workspaces(
    monkeypatch, tmp_path, typed: str
) -> None:
    from makker.interfaces.cli import run as run_cmd
    from makker.paths import set_workspace_root
    from makker.plugins import listing

    async def started(args, config, *, resume_id):
        return 0

    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "plugin.toml").write_text('name = "mine"\n', encoding="utf-8")
    workspace = tmp_path / "ws"
    (workspace / "mine").mkdir(parents=True)  # a folder of that name in the workspace
    monkeypatch.chdir(tmp_path)
    set_workspace_root(workspace)  # what --workspace does
    monkeypatch.setattr(run_cmd, "_run_session", started)
    monkeypatch.setattr("makker.update_check.notify_at_launch", lambda: None)
    args = run_cmd.build_parser().parse_args(["--plugin", typed])
    assert run_cmd.dispatch(args) == 0
    assert listing.project_list(workspace) == (listing.entry_for(str(mine), workspace),)


def test_a_name_typed_with_plugin_stays_a_name_beside_a_folder_called_the_same(
    monkeypatch, tmp_path
) -> None:
    from argparse import Namespace

    from makker.interfaces.cli._helpers import named_plugins

    (tmp_path / "opm").mkdir()
    monkeypatch.chdir(tmp_path)
    assert named_plugins(Namespace(plugins=["opm", "elsewhere"])) == ["opm", "elsewhere"]


def test_a_resumed_headless_run_checks_the_key_of_the_model_the_session_ran(
    monkeypatch,
) -> None:
    import asyncio

    from makker.interfaces.cli import run as run_cmd
    from makker.session import session_dir
    from makker.trace import TraceLog
    from makker.workspace import load_workspace_config

    sid = "2026-06-12-2300-bbbb"
    _seed_session(sid)
    trace = TraceLog(session_dir(sid) / "trace.sqlite")
    trace.append("model", {"model": "openrouter:some/model"})
    trace.close()
    asked = []

    def missing(label):
        asked.append(label)
        return "SOME_KEY"  # stop before the session starts

    monkeypatch.setattr("makker.credentials.missing_credential", missing)
    args = run_cmd.build_parser().parse_args(["--resume", sid, "go on"])
    config = load_workspace_config(run_cmd.workspace_root())
    assert asyncio.run(run_cmd._run_session(args, config, resume_id=sid)) == 1
    assert asked == ["openrouter:some/model"]
