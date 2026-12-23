"""Makker's plugin folders as other agents read them.

Each folder the catalogue lists is written in two layouts: the Agent Plugins
standard's (``plugin.json``, ``mcp.json``) and Claude Code's
(``.claude-plugin/plugin.json``, ``.mcp.json``). These keep the two, the
catalogue and Makker's own reading of the folder saying the same.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from makker.plugins.folder import read_folder

REPO = Path(__file__).resolve().parents[1]
CATALOGUE = REPO / ".claude-plugin" / "marketplace.json"
BUNDLED = REPO / "src" / "makker" / "plugins" / "bundled"
SCHEMAS = "https://agent-plugins.org/schemas/1.0.0/"
# The standard's manifest takes these fields and no others.
MANIFEST_FIELDS = {
    "$schema",
    "name",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
    "extensions",
}
MAKKER = {"makker": {"type": "stdio", "command": "makker", "args": ["mcp", "serve"]}}


def _json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


ENTRIES = _json(CATALOGUE)["plugins"]


def test_the_catalogue_lists_makker_first() -> None:
    catalogue = _json(CATALOGUE)
    assert catalogue["name"] == "makker" and catalogue["owner"]["name"]
    assert ENTRIES[0]["name"] == "makker"
    # A path from the repository's root, inside it.
    assert all(
        entry["source"].startswith("./") and ".." not in entry["source"] for entry in ENTRIES
    )


def test_the_catalogue_lists_every_shipped_plugin() -> None:
    shipped = {path.parent.name for path in BUNDLED.glob("*/plugin.toml")}
    assert shipped and {entry["name"] for entry in ENTRIES} == {"makker", *shipped}


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda entry: entry["name"])
def test_a_listed_folder_says_the_same_in_both_layouts(entry: dict[str, Any]) -> None:
    folder = REPO / entry["source"]
    standard = _json(folder / "plugin.json")
    assert set(standard) <= MANIFEST_FIELDS
    assert standard.pop("$schema") == SCHEMAS + "plugin.schema.json"
    assert standard == _json(folder / ".claude-plugin" / "plugin.json")
    assert (standard["name"], standard["description"]) == (entry["name"], entry["description"])

    servers = _json(folder / "mcp.json")
    assert servers.pop("$schema") == SCHEMAS + "mcp.schema.json"
    assert servers == _json(folder / ".mcp.json")
    # The server is Makker itself, named the same in every folder so that a
    # client with two of them starts one.
    assert servers["mcpServers"] == MAKKER


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda entry: entry["name"])
def test_makker_reads_a_listed_folder_without_starting_itself(entry: dict[str, Any]) -> None:
    folder = read_folder(REPO / entry["source"])
    assert (folder.name, folder.description) == (entry["name"], entry["description"])
    assert folder.skill_dirs and not folder.problems and not folder.unused
    assert not folder.servers


def test_a_folders_other_servers_are_kept(tmp_path: Path) -> None:
    servers = {**MAKKER, "tides": {"type": "stdio", "command": "tide-server"}}
    (tmp_path / "mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    assert list(read_folder(tmp_path).servers) == ["tides"]
