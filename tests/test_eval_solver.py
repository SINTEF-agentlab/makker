"""The eval solver's session: the Julia environment a sample runs on."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest


@pytest.mark.parametrize(
    ("needs_env", "julia", "base", "wanted"),
    [
        (True, True, False, ["jutuldarcy"]),
        (False, True, True, []),
        (False, True, False, None),
        (False, False, False, None),
    ],
)
async def test_a_sample_runs_on_its_plugins_packages_only_when_it_needs_them(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    needs_env: bool,
    julia: bool,
    base: bool,
    wanted: Any,
) -> None:
    from makker.eval import solver
    from makker.julia import prepared, requirements
    from makker.session_host import SessionHost

    asked: list[Any] = []

    def project_env(workspace: Path, plugins: Any) -> prepared.Made:
        asked.append([plugin.name for plugin in plugins])
        return prepared.Made(workspace / "env")

    started: dict[str, Any] = {}

    async def start(**kwargs: Any) -> Any:
        started.update(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr(prepared, "project_env", project_env)
    monkeypatch.setattr(prepared, "ready", lambda plugin=None: base)
    monkeypatch.setattr(requirements, "julia_on_machine", lambda: julia)
    monkeypatch.setattr(SessionHost, "start", start)
    with pytest.raises(RuntimeError, match="stop here"):
        await solver._run_makker_session(
            plugins=["jutuldarcy"],
            prompt="p",
            fixtures={},
            needs_env=needs_env,
            needs_display=False,
            scratch=tmp_path,
            store=None,
            target="t",
        )
    # Without the need, the base packages alone: a sample's clock is not spent
    # making its plugins' environment. Nor are the base packages compiled for a
    # sample that asked for nothing: where the machine has not prepared them,
    # it gets Julia alone.
    assert asked == ([] if wanted is None else [wanted])
    if wanted is not None:
        assert started["julia_project"] == tmp_path / "workspace" / "env"
    elif julia:
        bare = started["julia_project"]
        assert bare.parent == tmp_path and (bare / "Project.toml").read_text() == ""
    else:
        assert started["julia_project"] is None


def test_a_sample_written_before_plugins_runs_with_the_simulator_it_names() -> None:
    from makker.eval.solver import sample_plugins

    assert sample_plugins({"simulator": "battmo"}, ("jutuldarcy",)) == ["battmo"]
    assert sample_plugins({"plugins": [], "simulator": "battmo"}, ("jutuldarcy",)) == []
    assert sample_plugins({}, ("jutuldarcy",)) == ("jutuldarcy",)


async def test_a_sample_has_a_folder_of_its_own_in_the_shared_temp_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from makker.eval import solver

    async def run(**kwargs: Any) -> Any:
        raise RuntimeError(kwargs["scratch"])

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(solver, "get_model", lambda: "m")
    monkeypatch.setattr(solver, "makker_model", lambda _name: "m")
    monkeypatch.setattr(solver, "_run_makker_session", run)
    (tmp_path / "makker-eval").mkdir(mode=0o500)  # as another user's: not to be written in
    state = SimpleNamespace(metadata={}, input_text="p", store=None)
    with pytest.raises(RuntimeError) as made:
        await solver.makker_solver()(state, None)  # type: ignore[arg-type]
    scratch = made.value.args[0]
    assert scratch.is_dir() and scratch.is_relative_to(tmp_path)
