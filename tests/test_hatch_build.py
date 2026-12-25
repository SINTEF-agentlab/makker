"""The build hook that builds the web UI into the package (``hatch_build.py``)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def hatch_build(monkeypatch) -> ModuleType:
    """The hook's module, with a stand-in for hatchling, which only a build has."""
    interface = ModuleType("hatchling.builders.hooks.plugin.interface")
    interface.BuildHookInterface = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, interface.__name__, interface)
    for parent in ("", ".builders", ".builders.hooks", ".builders.hooks.plugin"):
        monkeypatch.setitem(sys.modules, f"hatchling{parent}", ModuleType(f"hatchling{parent}"))
    spec = importlib.util.spec_from_file_location("hatch_build", ROOT / "hatch_build.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("prints", "enough"),
    [
        ("v22.12.0\n", True),
        ("v24.0.0\n", True),
        ("v22.11.0\n", False),  # Vite needs 22.12
        ("v20.19.0\n", False),
        ("", False),
        ("no version set\n", False),
        (OSError("Exec format error"), False),
    ],
)
def test_which_node_can_build_the_ui(hatch_build, monkeypatch, prints, enough) -> None:
    def run(*_args, **_kwargs):
        if isinstance(prints, OSError):
            raise prints
        return SimpleNamespace(stdout=prints)

    monkeypatch.setattr(hatch_build.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(hatch_build.subprocess, "run", run)
    assert hatch_build._has_node() is enough


@pytest.mark.parametrize(
    ("system", "found", "runs"),
    [
        ("posix", "/bin/npm", "/bin/npm"),
        ("nt", "nodejs/npm", "nodejs/npm.cmd"),  # Python 3.12.0 finds the bash script
        ("nt", "nodejs/npm.CMD", "nodejs/npm.CMD"),
        ("nt", "Scripts/npm.EXE", "Scripts/npm.EXE"),
    ],
)
def test_the_hook_runs_npm(hatch_build, monkeypatch, tmp_path, system, found, runs) -> None:
    (tmp_path / "src/makker/interfaces/server/webapp").mkdir(parents=True)
    calls: list[list[str]] = []
    monkeypatch.setattr(hatch_build, "os", SimpleNamespace(name=system))
    monkeypatch.setattr(hatch_build.shutil, "which", lambda _name: found)
    monkeypatch.setattr(hatch_build.subprocess, "run", lambda argv, **_kw: calls.append(argv))
    hook = hatch_build.WebUIBuildHook()
    hook.root = str(tmp_path)

    hook.initialize("editable", {})
    assert calls == []
    hook.initialize("standard", {})
    assert [call[0] for call in calls] == [runs, runs]
    # Vite and TypeScript are dev dependencies, which NODE_ENV=production leaves out.
    assert "--include=dev" in calls[0]


def test_the_container_gets_the_hook() -> None:
    assert "!hatch_build.py" in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
