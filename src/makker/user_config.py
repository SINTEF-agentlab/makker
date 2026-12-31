"""User-global configuration shared across every workspace.

Stored at ``state_home()/config.toml`` (see ``paths.user_config_path``). It
shares the top-level ``model`` key with the per-workspace config, and the
workspace value wins (see ``resolve_model`` in ``agent.builder``). Secrets are
not stored here — API keys go in the global ``.env`` instead.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from makker import settings_files
from makker.paths import user_config_path

# ``agent.approval.ApprovalMode``'s, the one that asks most first; spelled out, as
# that module loads the agent stack.
APPROVAL_MODES = ("ask", "workspace", "auto")


@dataclass(frozen=True)
class UserConfig:
    """Contents of the user-global ``config.toml``. Empty is fine."""

    model: str | None = None
    # Models pinned to the top of the model menu, in the order pinned.
    pinned_models: tuple[str, ...] = ()
    # Per-model settings (effort, output limit, context size), keyed by model id;
    # see ``model_settings``.
    model_settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Where automatic compaction runs, in percent of the window; see
    # ``context_budget.compact_percent``.
    compact_at: int | None = None
    # The approval mode of a session someone watches (the web and terminal UIs)
    # when the launch names none; see ``agent.approval``.
    approval_mode: str | None = None
    # Julia's compute threads: a count, or "auto" for every core; see
    # ``julia.threads``.
    julia_threads: int | str | None = None
    # How many cores the jobs of one session may use together; see ``jobs.manager``.
    job_cores: int | None = None
    # How many sessions the web server keeps open; see ``server.manager``.
    max_live_sessions: int | None = None
    # Whether to look for a new release; see ``update_check``.
    update_check: bool | None = None
    # Whether a finished turn ends with what could follow; see ``agent.next_steps``.
    next_steps: bool | None = None
    # Whether the agent may use the programs open on the computer; see
    # ``plugins.listing.with_settings``.
    computer_use: bool | None = None
    # Where Ollama answers; see ``ollama_client.host``.
    ollama_host: str | None = None
    # Skills turned off by name, wherever they are; see ``agent.skills``.
    disabled_skills: tuple[str, ...] = ()
    # MCP servers turned off by name, wherever they are configured, and those
    # whose tools run without asking; see ``mcp_servers`` and ``agent.approval``.
    disabled_mcp_servers: tuple[str, ...] = ()
    allowed_mcp_servers: tuple[str, ...] = ()
    # ``[executables]``: where a program a plugin needs is on this machine, for
    # every project; a project's own table wins.
    executables: dict[str, str] = field(default_factory=dict)


def load_user_config() -> UserConfig:
    """Read the user-global ``config.toml`` if present; else an empty config.
    Raises ``SettingsFileError`` for one that cannot be read."""

    data = settings_files.read(user_config_path())
    model = data.get("model")
    settings = data.get("model_settings")
    programs = data.get("executables")
    approval = data.get("approval_mode")
    ollama = data.get("ollama_host")

    def names(key: str) -> tuple[str, ...]:
        value = data.get(key)
        return tuple(n for n in value if isinstance(n, str)) if isinstance(value, list) else ()

    def switch(key: str) -> bool | None:
        value = data.get(key)
        return value if isinstance(value, bool) else None

    def count(key: str) -> int | None:
        value = data.get(key)
        return value if type(value) is int and value > 0 else None

    return UserConfig(
        model=model if isinstance(model, str) else None,
        pinned_models=names("pinned_models"),
        model_settings={k: dict(v) for k, v in settings.items() if isinstance(v, dict)}
        if isinstance(settings, dict)
        else {},
        compact_at=count("compact_at"),
        approval_mode=approval if approval in APPROVAL_MODES else None,
        julia_threads="auto" if data.get("julia_threads") == "auto" else count("julia_threads"),
        job_cores=count("job_cores"),
        max_live_sessions=count("max_live_sessions"),
        update_check=switch("update_check"),
        next_steps=switch("next_steps"),
        computer_use=switch("computer_use"),
        ollama_host=ollama if isinstance(ollama, str) else None,
        disabled_skills=names("disabled_skills"),
        disabled_mcp_servers=names("disabled_mcp_servers"),
        allowed_mcp_servers=names("allowed_mcp_servers"),
        executables={k: v for k, v in programs.items() if isinstance(v, str)}
        if isinstance(programs, dict)
        else {},
    )


def change_user_config() -> AbstractContextManager[MutableMapping[str, Any]]:
    """The user-global file's contents, to change (``settings_files.change``)."""
    return settings_files.change(user_config_path())


def update_user_config(**changes: Any) -> None:
    """Change the named settings and leave the rest as the file has them. ``None``
    goes back to the default."""
    with change_user_config() as data:
        for key, value in changes.items():
            settings_files.put(data, key, value)


def set_program(name: str, path: str | None) -> str | None:
    """Save where the program ``name`` is on this machine, for every project, or
    forget it. Raises ``ValueError`` for a path that is no program."""
    if path is not None:
        found = Path(os.path.abspath(Path(path).expanduser()))
        if not found.is_file():
            raise ValueError(f"There is no file {found}.")
        if not os.access(found, os.X_OK):
            raise ValueError(f"{found} is not a program: it cannot be run.")
        path = str(found)
    with change_user_config() as data:
        programs = data.setdefault("executables", {})
        settings_files.put(programs, name, path)
        settings_files.put(data, "executables", programs)
    return path
