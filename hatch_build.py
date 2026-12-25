"""Builds the web UI into the package, so that every wheel and sdist has it.

An sdist brings the built UI and not its source, so installing one needs no Node.
A checkout's own environment (``uv sync``) gets no UI: build it there with npm.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WebUIBuildHook(BuildHookInterface):
    def dependencies(self) -> list[str]:
        """Node from PyPI, for a machine that has none or an old one."""
        return ["nodejs-wheel>=24.15,<25"] if self._webapp() and not _has_node() else []

    def initialize(self, version: str, build_data: dict) -> None:
        webapp = self._webapp()
        if webapp is None or version == "editable":
            return
        npm = shutil.which("npm")
        if npm is None:
            raise RuntimeError("Building the web UI needs Node.js 22.12 or newer, with npm.")
        if os.name == "nt" and not Path(npm).suffix:
            npm += ".cmd"  # Python 3.12.0 finds the bash script beside it
        # The build tools are dev dependencies, which NODE_ENV=production leaves out.
        for command in (["ci", "--include=dev", "--no-audit", "--no-fund"], ["run", "build"]):
            subprocess.run([npm, *command], cwd=webapp, check=True)

    def _webapp(self) -> Path | None:
        """The UI's source, which an sdist does not have."""
        webapp = Path(self.root, "src/makker/interfaces/server/webapp")
        return webapp if webapp.is_dir() else None


def _has_node() -> bool:
    """Whether there is a Node that runs, new enough for Vite, and npm."""
    node = shutil.which("node")
    if node is None or shutil.which("npm") is None:
        return False
    try:
        version = subprocess.run([node, "--version"], capture_output=True, text=True).stdout
        major, minor = version.strip().lstrip("v").split(".")[:2]
        return (int(major), int(minor)) >= (22, 12)
    except (OSError, ValueError):
        return False
