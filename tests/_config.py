"""Shared helper: a project's config file as a test needs it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import tomli_w

from makker.workspace import ensure_workspace_dir, workspace_config_path


def write_config(workspace: Path, **values: Any) -> Path:
    """Make ``.makker/config.toml`` say ``values`` and nothing else."""
    ensure_workspace_dir(workspace)
    path = workspace_config_path(workspace)
    path.write_text(tomli_w.dumps(values), encoding="utf-8")
    return path
