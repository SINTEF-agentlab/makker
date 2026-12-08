"""``makker init`` is gone, and ``makker setup --sim`` with it: each says what replaced it."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from makker.interfaces.cli.main import main


def test_init_says_what_to_do_instead_and_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # An error, so a script that still calls it stops there.
    assert main(["init", "--sim", "jutuldarcy", "--workspace", str(tmp_path)]) == 2
    said = capsys.readouterr().err
    assert "makker plugins add jutuldarcy" in said
    assert "makker setup --with jutuldarcy" in said
    assert list(tmp_path.iterdir()) == []


def test_init_says_where_each_of_its_options_went(capsys: pytest.CaptureFixture[str]) -> None:
    old = ["init", "--sim", "battmo", "--sysimage", "--force", "--source-path", "/src/BattMo.jl"]
    assert main([*old, "--no-precompile"]) == 2
    said = capsys.readouterr().err
    assert "makker sysimage build" in said
    assert "delete the folder's .makker/julia-env" in said
    assert "[plugin.battmo]" in said and 'source_path = "/src/BattMo.jl"' in said

    assert main(["init"]) == 2
    assert "makker plugins add <name>" in capsys.readouterr().err


def test_the_lines_init_prints_for_a_windows_checkout_can_be_pasted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    checkout = r"C:\Users\me\JutulDarcy.jl"
    assert main(["init", "--sim", "jutuldarcy", "--source-path", checkout]) == 2
    printed = capsys.readouterr().err
    pasted = printed[printed.index("[plugin.jutuldarcy]") :]
    assert tomllib.loads(pasted) == {"plugin": {"jutuldarcy": {"source_path": checkout}}}


def test_setup_with_sim_its_old_alias_says_the_same(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["setup", "--sim", "mocca"]) == 2
    said = capsys.readouterr().err
    assert "`makker setup --sim` is gone" in said
    assert "makker setup --with mocca" in said
