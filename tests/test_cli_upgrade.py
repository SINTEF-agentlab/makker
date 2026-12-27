"""Tests for the ``makker upgrade`` subcommand."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from _config import write_config
from makker import update_check
from makker.interfaces.cli import upgrade as upgrade_cmd
from makker.update_check import InstallInfo


@pytest.fixture(autouse=True)
def _not_a_workspace(tmp_path, monkeypatch) -> None:
    """Run from an empty folder, so the environment step has nothing to update."""
    monkeypatch.setattr(upgrade_cmd, "workspace_root", lambda: tmp_path)


def _args(**overrides):
    args = upgrade_cmd.build_parser().parse_args([])
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def test_check_reports_newer(monkeypatch, capsys) -> None:
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("registry"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "9.9.9")

    code = upgrade_cmd.run(_args(check=True))
    out = capsys.readouterr().out
    assert code == 0
    assert "Latest:    9.9.9" in out
    assert "newer version is available" in out


def test_check_reports_up_to_date(monkeypatch, capsys) -> None:
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("registry"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "0.0.0")

    code = upgrade_cmd.run(_args(check=True))
    assert code == 0
    assert "latest version" in capsys.readouterr().out


def test_editable_prints_git_pull(monkeypatch, capsys) -> None:

    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("editable", Path("/repo")))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "9.9.9")

    code = upgrade_cmd.run(_args(check=False))
    out = capsys.readouterr().out
    assert code == 0
    assert "git pull && uv sync" in out


def test_registry_runs_uv_tool_upgrade(monkeypatch, capsys) -> None:
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("registry"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "9.9.9")
    monkeypatch.setattr(upgrade_cmd.shutil, "which", lambda _name: "/usr/bin/uv")
    monkeypatch.setattr(upgrade_cmd.os, "name", "posix")  # exercise the inline path

    calls: list[list[str]] = []

    def _fake_run(argv, check=False):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(upgrade_cmd.subprocess, "run", _fake_run)

    code = upgrade_cmd.run(_args(check=False))
    assert code == 0
    # The new install, not this process, updates the environment: only it has
    # the new simulator templates.
    assert calls[0] == ["uv", "tool", "upgrade", "--compile-bytecode", "makker"]
    # Not started through the `makker` launcher here, so this environment's own
    # interpreter stands in for it.
    assert calls[1][:5] == [sys.executable, "-m", "makker", "upgrade", "--env-only"]


def test_the_env_step_keeps_the_sysimage_and_state_home_flags(monkeypatch, tmp_path) -> None:
    # The new install runs the environment step, so it is told what this one was.
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("registry"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "9.9.9")
    monkeypatch.setattr(upgrade_cmd.shutil, "which", lambda _name: "/usr/bin/uv")
    monkeypatch.setattr(upgrade_cmd.os, "name", "posix")
    calls: list[list[str]] = []

    def _fake_run(argv, check=False):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(upgrade_cmd.subprocess, "run", _fake_run)

    state = tmp_path / "state"
    assert upgrade_cmd.run(_args(sysimage="off", state_home=state)) == 0
    assert calls[1][5:] == [
        "--workspace",
        str(tmp_path),
        "--state-home",
        str(state.resolve()),
        "--sysimage",
        "off",
    ]


def test_upgrade_names_the_uv_tool_this_install_lives_in(monkeypatch, tmp_path) -> None:
    # An application built on Makker carries it inside its own uv tool, and it is
    # that tool `uv tool upgrade` has to be given.
    tool = tmp_path / "tools" / "my-app"
    tool.mkdir(parents=True)
    (tool / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "my-app" }, { name = "makker" }]\n', encoding="utf-8"
    )
    monkeypatch.setattr(update_check.sys, "prefix", str(tool))
    assert update_check.uv_tool_name() == "my-app"
    assert update_check.upgrade_command(InstallInfo("registry")) == "uv tool upgrade my-app"

    monkeypatch.setattr(update_check.sys, "prefix", str(tmp_path / "not-a-tool"))
    assert update_check.uv_tool_name() == "makker"


def test_registry_windows_runs_detached(monkeypatch, capsys) -> None:
    # On Windows the running launcher is locked, so uv must run in a separate
    # process while Makker exits — not inline (which would fail the copy).
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("registry"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "9.9.9")
    monkeypatch.setattr(upgrade_cmd.shutil, "which", lambda _name: "C:/uv.exe")
    monkeypatch.setattr(upgrade_cmd.os, "name", "nt")

    popened: list[list[str]] = []

    def _fake_popen(argv, creationflags=0, close_fds=True):
        popened.append(argv)
        return object()

    def _no_run(*a, **k):
        raise AssertionError("must not run uv inline on Windows (locked exe)")

    monkeypatch.setattr(upgrade_cmd.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(upgrade_cmd.subprocess, "run", _no_run)

    code = upgrade_cmd.run(_args(check=False))
    assert code == 0
    assert popened == [["uv", "tool", "upgrade", "--compile-bytecode", "makker"]]
    assert "new window" in capsys.readouterr().out


def test_registry_errors_without_uv(monkeypatch, capsys) -> None:
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("registry"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "9.9.9")
    monkeypatch.setattr(upgrade_cmd.shutil, "which", lambda _name: None)

    code = upgrade_cmd.run(_args(check=False))
    assert code == 1
    assert "uv` is not on PATH" in capsys.readouterr().err


def test_unknown_install_still_updates_the_environment(monkeypatch, capsys) -> None:
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("unknown"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "9.9.9")
    steps = []
    monkeypatch.setattr(upgrade_cmd, "update_workspace_env", lambda ws, **_k: steps.append(ws) or 0)

    code = upgrade_cmd.run(_args(check=False))
    assert code == 0
    assert "isn't installed as a managed package" in capsys.readouterr().err
    assert len(steps) == 1


def test_up_to_date_install_updates_the_environment(monkeypatch, capsys) -> None:
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("registry"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "0.0.0")
    steps = []
    monkeypatch.setattr(upgrade_cmd, "update_workspace_env", lambda ws, **_k: steps.append(ws) or 0)

    assert upgrade_cmd.run(_args(check=False)) == 0
    assert "latest version" in capsys.readouterr().out
    assert len(steps) == 1


def test_env_only_skips_the_install(monkeypatch, capsys) -> None:
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda **_k: pytest.fail("no network"))
    assert upgrade_cmd.run(_args(env_only=True)) == 0
    assert "nothing else to update" in capsys.readouterr().out


def _folder(monkeypatch, *, current: bool, unprepared: tuple = ()) -> list:
    """A folder with a Julia environment Makker makes, ``current`` or not, and a
    record of each time it is made, after what the machine prepares for it
    (``unprepared``: what it has not yet, ``None`` for the base)."""
    from makker.julia import prepared

    made: list = []
    monkeypatch.setattr(upgrade_cmd, "_has_env", lambda ws: True)
    monkeypatch.setattr(upgrade_cmd, "renew_prepared", lambda: [])
    monkeypatch.setattr(upgrade_cmd, "env_plugins", lambda ws: [])
    monkeypatch.setattr(prepared, "current", lambda ws, plugins: current)
    monkeypatch.setattr(prepared, "ready", lambda plugin=None: None not in unprepared)
    monkeypatch.setattr(
        prepared, "unprepared", lambda ws, plugins: [p for p in unprepared if p is not None]
    )
    monkeypatch.setattr(
        prepared, "prepare", lambda which=None, *, quiet=False: made.append((which, quiet))
    )

    def project_env(ws, plugins):
        made.append(ws)
        return prepared.Made(ws / "env", "Made this project's Julia environment again.")

    monkeypatch.setattr(prepared, "project_env", project_env)
    return made


def test_env_step_leaves_a_current_environment(monkeypatch, capsys) -> None:
    made = _folder(monkeypatch, current=True)
    monkeypatch.setattr(upgrade_cmd, "decide_sysimage", lambda *a, **k: pytest.fail("unchanged"))
    assert upgrade_cmd.run(_args(env_only=True)) == 0
    assert "up to date" in capsys.readouterr().out
    assert made == []


def test_env_step_makes_the_environment_again(monkeypatch, capsys) -> None:
    made = _folder(monkeypatch, current=False)
    images = []
    monkeypatch.setattr(
        upgrade_cmd, "decide_sysimage", lambda *a, **k: images.append(k["choice"]) or False
    )

    assert upgrade_cmd.run(_args(env_only=True, sysimage="off")) == 0
    out = capsys.readouterr().out
    assert "Made this project's Julia environment again." in out
    assert len(made) == 1
    assert images == ["off"]  # new packages make an image stale, so it is asked about


def test_env_step_prepares_what_the_folder_is_made_from_where_it_shows(monkeypatch, capsys) -> None:
    """A machine that comes from an older version has nothing prepared: the
    minutes of compiling are announced and shown, not spent in silence."""
    from makker.plugins import environments

    plugin = environments.get("jutuldarcy")
    made = _folder(monkeypatch, current=False, unprepared=(None, plugin))
    monkeypatch.setattr(upgrade_cmd, "decide_sysimage", lambda *a, **k: False)

    assert upgrade_cmd.run(_args(env_only=True)) == 0
    # The base, then the plugin, each with its output shown, before the folder's.
    assert made[:2] == [(None, False), (plugin, False)] and len(made) == 3
    out = capsys.readouterr().out
    assert "(the base, JutulDarcy), which takes a few minutes" in out


def test_env_step_stops_where_the_machine_cannot_prepare(monkeypatch, capsys) -> None:
    from makker.julia import prepared
    from makker.julia.env_setup import EnvSetupError
    from makker.plugins import environments

    renew = upgrade_cmd.renew_prepared
    broken, other = environments.get("mocca"), environments.get("jutuldarcy")
    made = _folder(monkeypatch, current=False)
    monkeypatch.setattr(upgrade_cmd, "renew_prepared", renew)
    monkeypatch.setattr(upgrade_cmd, "_outgrown", lambda: [broken, other])
    monkeypatch.setattr(upgrade_cmd, "decide_sysimage", lambda *a, **k: False)

    def prepare(which=None, *, quiet=False):
        if which is broken:
            raise EnvSetupError("Mocca does not resolve")
        made.append(which)

    monkeypatch.setattr(prepared, "prepare", prepare)

    # A plugin this folder does not use: the others and the folder go on.
    assert upgrade_cmd.run(_args(env_only=True)) == 0
    assert "Mocca does not resolve" in capsys.readouterr().err
    assert made[0] is other and len(made) == 2

    made.clear()
    monkeypatch.setattr(upgrade_cmd, "env_plugins", lambda ws: [broken])
    assert upgrade_cmd.run(_args(env_only=True)) == 1
    assert made == [other]


def test_check_reports_work_left_for_the_first_session(monkeypatch, capsys) -> None:
    monkeypatch.setattr(upgrade_cmd, "install_info", lambda: InstallInfo("registry"))
    monkeypatch.setattr(upgrade_cmd, "refresh_cache", lambda force=False: "0.0.0")
    made = _folder(monkeypatch, current=False)

    assert upgrade_cmd.run(_args(check=True)) == 0
    out = capsys.readouterr().out
    assert "to be brought up to date for this version of Makker" in out
    assert "makker upgrade --env-only" in out
    assert made == []  # a check changes nothing


@pytest.mark.parametrize(
    ("interactive", "answer", "rebuild", "still_on"),
    [(False, None, True, True), (True, "", True, True), (True, "n", False, False)],
)
def test_a_system_image_is_rebuilt_or_switched_off(
    tmp_path, monkeypatch, interactive, answer, rebuild, still_on
) -> None:
    """An update makes the image stale, so the user picks: rebuild it or stop using it."""
    from makker.workspace import load_workspace_config

    write_config(tmp_path, plugins=("jutuldarcy",), julia={"sysimage": True})
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)

    assert upgrade_cmd.decide_sysimage(tmp_path, interactive=interactive) is rebuild
    assert load_workspace_config(tmp_path).sysimage is still_on
