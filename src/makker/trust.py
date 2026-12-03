"""What the user has agreed a folder may bring: programs to run, packages to install.

A folder can carry things that run on the user's machine (a ``.mcp.json`` that
starts servers, and later an extension folder). Nothing it brings starts until
the user agrees, and the answer is kept per folder, per item, with a hash of the
item: a changed command asks again. One store for every kind of item, so an
extension's servers and a project's ``.mcp.json`` are answered the same way.

Stored in ``state_home()/trust.json``, never in the folder: a folder cannot vouch
for itself.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from makker.paths import state_home

TRUST_FILE = "trust.json"


def _path() -> Path:
    return state_home() / TRUST_FILE


def _load() -> dict[str, dict[str, str]]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    folders = data.get("folders") if isinstance(data, dict) else None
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
    folders = _load()
    items = folders.setdefault(_key(folder), {})
    if digest is None:
        items.pop(item, None)
    else:
        items[item] = digest
    if not items:
        folders.pop(_key(folder), None)
    path = _path()
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(json.dumps({"folders": folders}, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, path)
