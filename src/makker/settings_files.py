"""Changing a settings file: ``config.toml``, ``providers.toml``, ``mcp.json``, ``trust.json``.

Several Makker processes share these files, and people edit them by hand. So a
change is made under a lock, to the file as it is now, and written whole: what
another process saved, a comment or a key Makker does not know stays.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Callable, Iterator, MutableMapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from makker.paths import state_home, write_text


class SettingsFileError(ValueError):
    """A settings file that cannot be read: the file and the reason."""


def read(
    path: Path, parse_toml: Callable[[str], MutableMapping[str, Any]] = tomllib.loads
) -> MutableMapping[str, Any]:
    """What the TOML or JSON file at ``path`` holds; empty when there is none."""
    toml = path.suffix == ".toml"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        text = ""
    except (OSError, ValueError) as exc:
        raise SettingsFileError(f"{path} cannot be read: {exc}") from exc
    try:
        data = parse_toml(text) if toml else json.loads(text.strip() or "{}")
    except ValueError as exc:
        hint = "; a Windows path goes between single quotes" if toml and "\\" in text else ""
        kind = "TOML" if toml else "JSON"
        raise SettingsFileError(f"{path} is not valid {kind}: {exc}{hint}") from exc
    if not isinstance(data, MutableMapping):
        raise SettingsFileError(f"{path} must hold a JSON object")
    return data


def _text(path: Path, data: MutableMapping[str, Any]) -> str:
    import tomlkit

    if path.suffix == ".toml":
        return tomlkit.dumps(data)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


@contextmanager
def change(path: Path) -> Iterator[MutableMapping[str, Any]]:
    """What the file at ``path`` holds now, to change; written back at the end
    unless the block raises. One lock serves every settings file."""
    import tomlkit

    from makker.julia.env_setup import file_lock

    state_home().mkdir(parents=True, exist_ok=True)
    with file_lock(state_home() / "settings.lock"):
        data = read(path, tomlkit.parse)
        before = _text(path, data)
        yield data
        if (after := _text(path, data)) != before:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text(path, after)


def put(data: MutableMapping[str, Any], key: str, value: Any) -> None:
    """Set ``key``, or take it out for ``None`` or an empty value: a default is
    not written down."""
    if value is None or value in ("", [], {}):
        data.pop(key, None)
    else:
        data[key] = value


def put_name(data: MutableMapping[str, Any], key: str, name: str, listed: bool) -> list[str]:
    """Put ``name`` last on the list of names at ``key``, or take it off; the list."""
    names = [str(n) for n in data.get(key, ()) if n != name]
    if listed:
        names.append(name)
    put(data, key, names)
    return names
