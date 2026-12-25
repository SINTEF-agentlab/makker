"""What the user has agreed a folder may bring: programs to run, packages to install.

A folder can carry things that run on the user's machine (a ``.mcp.json`` that
starts servers, and later a plugin folder). Nothing it brings starts until
the user agrees, and the answer is kept per folder, per item, with a hash of the
item: a changed command asks again. One store for every kind of item, so a
plugin's servers and a project's ``.mcp.json`` are answered the same way.

Stored in ``state_home()/trust.json``, never in the folder: a folder cannot vouch
for itself.
"""

from __future__ import annotations

from pathlib import Path

from makker import settings_files
from makker.paths import state_home

TRUST_FILE = "trust.json"


def _path() -> Path:
    return state_home() / TRUST_FILE


def _load() -> dict[str, dict[str, str]]:
    try:
        folders = settings_files.read(_path()).get("folders")
    except settings_files.SettingsFileError:
        return {}
    if not isinstance(folders, dict):
        return {}
    return {
        str(folder): {str(k): str(v) for k, v in items.items()}
        for folder, items in folders.items()
        if isinstance(items, dict)
    }


def _key(folder: Path) -> str:
    return str(folder.resolve())


def is_trusted(folder: Path, item: str, digest: str) -> bool:
    """Whether the user agreed to ``item`` (``mcp:<name>``) in ``folder``, as it is now."""
    return _load().get(_key(folder), {}).get(item) == digest


def set_trusted(folder: Path, item: str, digest: str | None) -> None:
    """Agree to ``item`` as it is now (its ``digest``), or take that back (``None``)."""
    with settings_files.change(_path()) as data:
        folders = data.setdefault("folders", {})
        items = folders.setdefault(_key(folder), {})
        settings_files.put(items, item, digest)
        settings_files.put(folders, _key(folder), items)
