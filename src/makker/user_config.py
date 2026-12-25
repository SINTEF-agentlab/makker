"""User-global configuration shared across every workspace.

Stored at ``state_home()/config.toml`` (see ``paths.user_config_path``). It
shares the top-level ``model`` key with the per-workspace config, and the
workspace value wins (see ``resolve_model`` in ``agent.builder``). Secrets are
not stored here — API keys go in the global ``.env`` instead.
"""

from __future__ import annotations

import os
import threading
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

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
    One that cannot be read is a ``WorkspaceConfigError``, as a project's is."""
    from makker.workspace import WorkspaceConfigError

    path = user_config_path()
    if not path.exists():
        return UserConfig()

    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkspaceConfigError(f"{path} cannot be read: {exc}") from exc
    model = data.get("model")
    pinned = data.get("pinned_models")
    settings = data.get("model_settings")
    disabled = data.get("disabled_skills")
    programs = data.get("executables")
    approval = data.get("approval_mode")
    checks = data.get("update_check")
    ollama = data.get("ollama_host")

    def names(key: str) -> tuple[str, ...]:
        value = data.get(key)
        return tuple(n for n in value if isinstance(n, str)) if isinstance(value, list) else ()

    def count(key: str) -> int | None:
        value = data.get(key)
        return value if type(value) is int and value > 0 else None

    return UserConfig(
        model=model if isinstance(model, str) else None,
        pinned_models=tuple(m for m in pinned if isinstance(m, str))
        if isinstance(pinned, list)
        else (),
        model_settings={k: dict(v) for k, v in settings.items() if isinstance(v, dict)}
        if isinstance(settings, dict)
        else {},
        compact_at=count("compact_at"),
        approval_mode=approval if approval in APPROVAL_MODES else None,
        julia_threads="auto" if data.get("julia_threads") == "auto" else count("julia_threads"),
        job_cores=count("job_cores"),
        max_live_sessions=count("max_live_sessions"),
        update_check=checks if isinstance(checks, bool) else None,
        ollama_host=ollama if isinstance(ollama, str) else None,
        disabled_skills=tuple(n for n in disabled if isinstance(n, str))
        if isinstance(disabled, list)
        else (),
        disabled_mcp_servers=names("disabled_mcp_servers"),
        allowed_mcp_servers=names("allowed_mcp_servers"),
        executables={k: v for k, v in programs.items() if isinstance(v, str)}
        if isinstance(programs, dict)
        else {},
    )


def write_user_config(config: UserConfig) -> Path:
    """Persist ``config`` to the user-global config file. Returns the path."""

    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    from makker.workspace import toml_basic_string

    lines: list[str] = []
    if config.model:
        lines.append(f"model = {toml_basic_string(config.model)}")
    if config.pinned_models:
        pinned = ", ".join(toml_basic_string(m) for m in config.pinned_models)
        lines.append(f"pinned_models = [{pinned}]")
    if config.compact_at is not None:
        lines.append(f"compact_at = {int(config.compact_at)}")
    if config.approval_mode:
        lines.append(f"approval_mode = {toml_basic_string(config.approval_mode)}")
    if config.julia_threads is not None:
        threads = config.julia_threads
        lines.append(
            f"julia_threads = {threads}" if threads != "auto" else 'julia_threads = "auto"'
        )
    if config.job_cores is not None:
        lines.append(f"job_cores = {config.job_cores}")
    if config.max_live_sessions is not None:
        lines.append(f"max_live_sessions = {config.max_live_sessions}")
    if config.update_check is not None:
        lines.append(f"update_check = {str(config.update_check).lower()}")
    if config.ollama_host:
        lines.append(f"ollama_host = {toml_basic_string(config.ollama_host)}")
    for key in ("disabled_skills", "disabled_mcp_servers", "allowed_mcp_servers"):
        if values := getattr(config, key):
            names = ", ".join(toml_basic_string(n) for n in values)
            lines.append(f"{key} = [{names}]")
    if config.executables:
        lines.append("\n[executables]")
        for name, where in sorted(config.executables.items()):
            lines.append(f"{toml_basic_string(name)} = {toml_basic_string(where)}")
    for model_id, values in sorted(config.model_settings.items()):
        if not values:
            continue
        lines.append(f"\n[model_settings.{toml_basic_string(model_id)}]")
        for key, value in values.items():
            literal = toml_basic_string(value) if isinstance(value, str) else str(int(value))
            lines.append(f"{key} = {literal}")

    body = "\n".join(lines)
    path.write_text(body + "\n" if body else "", encoding="utf-8")
    return path


_updating = threading.Lock()


@contextmanager
def editing_user_config() -> Iterator[UserConfig]:
    """The config as it is, to write a changed one back. Two changes at once (a
    page's requests run in threads) wait for each other, so both hold."""
    with _updating:
        yield load_user_config()


def update_user_config(**changes: Any) -> UserConfig:
    """Change the named fields and leave the rest as the file has them."""
    with editing_user_config() as config:
        config = replace(config, **changes)
        write_user_config(config)
    return config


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
    with editing_user_config() as config:
        programs = {k: v for k, v in config.executables.items() if k != name}
        if path is not None:
            programs[name] = path
        write_user_config(replace(config, executables=programs))
    return path
