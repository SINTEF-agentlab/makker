"""The Julia ``Pkg`` steps behind a project's environment, and the local
packages plugins ask for by path."""

from __future__ import annotations

import errno
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from makker import file_lock
from makker.julia import env_setup, prepared


def testworkspace_env_lock_serializes_processes(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    ready = tmp_path / "ready"
    acquired = tmp_path / "acquired"
    script = (
        "from pathlib import Path\n"
        "import sys\n"
        "from makker.julia.env_setup import workspace_env_lock\n"
        "Path(sys.argv[2]).touch()\n"
        "with workspace_env_lock(Path(sys.argv[1])):\n"
        "    Path(sys.argv[3]).touch()\n"
    )
    process = None
    try:
        with env_setup.workspace_env_lock(workspace):
            process = subprocess.Popen(
                [sys.executable, "-c", script, str(workspace), str(ready), str(acquired)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            deadline = time.monotonic() + 10
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert ready.exists(), "child failed before attempting the lock"
            time.sleep(0.2)
            assert process.poll() is None
            assert not acquired.exists()
        _, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, stderr.decode(errors="replace")
        assert acquired.exists()
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()


def test_a_lock_goes_on_in_the_thread_that_holds_it_and_waits_in_another(tmp_path: Path) -> None:
    import threading

    entered = threading.Event()

    def other() -> None:
        with env_setup.workspace_env_lock(tmp_path):
            entered.set()

    thread = threading.Thread(target=other)
    with env_setup.workspace_env_lock(tmp_path):
        with env_setup.workspace_env_lock(tmp_path):  # as making the environment stages
            pass
        thread.start()
        assert not entered.wait(0.3)
    assert entered.wait(5)
    thread.join()


@pytest.mark.parametrize("error", [errno.EACCES, errno.EAGAIN, errno.EBADF])
def test_windows_lock_retries_only_contention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: int
) -> None:
    calls: list[int] = []

    def locking(_fd: int, mode: int, _length: int) -> None:
        calls.append(mode)
        if mode == 1 and len(calls) == 1:
            raise OSError(error, "lock failed")

    monkeypatch.setattr(file_lock, "os", SimpleNamespace(name="nt"))
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(LK_NBLCK=1, LK_UNLCK=2, locking=locking)
    )
    if error != errno.EACCES:
        with pytest.raises(OSError, match="lock failed"), env_setup.workspace_env_lock(tmp_path):
            pass
        assert calls == [1]
    else:
        with env_setup.workspace_env_lock(tmp_path):
            pass
        assert calls == [1, 1, 2]
    assert (tmp_path / ".makker" / "env-prepare.lock").read_bytes() == b""


def test_manifest_has_package_format_2(tmp_path: Path) -> None:
    proj = tmp_path / "env"
    proj.mkdir()
    (proj / "Manifest.toml").write_text(
        'julia_version = "1.12.0"\n'
        'manifest_format = "2.0"\n\n'
        "[deps]\n"
        "[[deps.BattMo]]\n"
        'uuid = "6f0c0536-3c2c-4762-a987-c605a8a6f898"\n'
        'version = "1.0.0"\n',
        encoding="utf-8",
    )
    assert env_setup.manifest_has_package(proj, "BattMo") is True
    assert env_setup.manifest_has_package(proj, "JutulDarcy") is False


def test_manifest_has_package_missing_manifest(tmp_path: Path) -> None:
    proj = tmp_path / "env"
    proj.mkdir()
    assert env_setup.manifest_has_package(proj, "BattMo") is False


def _env(tmp_path: Path, compat: str) -> Path:
    env = tmp_path / "env"
    env.mkdir()
    (env / "Project.toml").write_text(
        f'[deps]\nFoo = "uuid"\nJutul = "uuid-j"\nOther = "uuid-o"\n\n[compat]\n{compat}',
        encoding="utf-8",
    )
    (env / "Manifest.toml").write_text("# original\n", encoding="utf-8")
    return env


def _checkout(tmp_path: Path, compat: str = "") -> Path:
    source = tmp_path / "FooSource"
    source.mkdir()
    (source / "Project.toml").write_text(
        f'name = "Foo"\nuuid = "uuid"\nversion = "0.5.0-DEV"\n\n[compat]\n{compat}',
        encoding="utf-8",
    )
    return source


@pytest.mark.parametrize("fails", [False, True])
def test_a_checkout_is_developed_and_a_failure_leaves_the_environment_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    env = _env(tmp_path, 'Foo = "0.1"\njulia = "1.10"\n')
    before = (env / "Project.toml").read_bytes()
    source = _checkout(tmp_path)
    captured: dict[str, list[str]] = {}

    def _fake_run(argv, **_kwargs):
        # The checkout's version is not held to the prepared bound.
        compat = tomllib.loads((env / "Project.toml").read_text())["compat"]
        assert compat == {"julia": "1.10"}
        captured["argv"] = argv
        if fails:
            (env / "Manifest.toml").write_text("# partial resolve\n", encoding="utf-8")
        return SimpleNamespace(returncode=1 if fails else 0, stdout=None)

    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/julia")
    monkeypatch.setattr("makker.julia.run._run", _fake_run)

    if fails:
        with pytest.raises(env_setup.EnvSetupError):
            env_setup.develop_checkout(env, "Foo", source)
        assert (env / "Project.toml").read_bytes() == before
        assert (env / "Manifest.toml").read_text() == "# original\n"
    else:
        env_setup.develop_checkout(env, "Foo", source)

    argv = captured["argv"]
    assert "/usr/bin/julia" in argv  # argv[0] may be `xvfb-run` on headless Linux
    assert any(arg.startswith("--project=") for arg in argv)
    assert f'Pkg.develop(path=raw"{source}")' in argv[-1]


def test_a_checkout_ahead_of_the_registry_brings_its_own_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unreleased simulator that needs a newer shared package must resolve."""

    env = _env(tmp_path, 'Foo = "0.4"\nJutul = "0.5.4"\nOther = "1"\njulia = "1.10"\n')
    source = _checkout(tmp_path, 'Jutul = "0.6"\njulia = "1.11"\n')
    seen: list[dict] = []

    def _fake_run(argv, **_kwargs):
        seen.append(tomllib.loads((env / "Project.toml").read_text())["compat"])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/julia")
    monkeypatch.setattr("makker.julia.run._run", _fake_run)

    env_setup.develop_checkout(env, "Foo", source)

    # Foo and Jutul follow the checkout; what it doesn't bound keeps the prepared one's.
    assert seen == [{"Other": "1", "julia": "1.10"}]


def test_a_folder_that_is_not_the_package_is_refused(tmp_path: Path) -> None:
    env = _env(tmp_path, "")
    other = tmp_path / "Bar"
    other.mkdir()
    (other / "Project.toml").write_text('name = "Bar"\nuuid = "uuid-b"\n', encoding="utf-8")
    with pytest.raises(env_setup.EnvSetupError, match="must be a Foo checkout"):
        env_setup.develop_checkout(env, "Foo", other)


def test_developing_says_when_julia_is_missing_or_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _env(tmp_path, "")
    source = _checkout(tmp_path)
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(env_setup.EnvSetupError, match="julia"):
        env_setup.develop_checkout(env, "Foo", source)

    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/julia")
    monkeypatch.setattr(
        "makker.julia.run._run", lambda *a, **kw: SimpleNamespace(returncode=17, stdout=None)
    )
    with pytest.raises(env_setup.EnvSetupError, match="code 17"):
        env_setup.develop_checkout(env, "Foo", source)


def test_precompile_runs_instantiate_and_precompile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _env(tmp_path, "")
    captured: list[str] = []

    def _fake_run(argv, **_kwargs):
        captured.append(argv[-1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("shutil.which", lambda _: "/usr/bin/julia")
    monkeypatch.setattr("makker.julia.run._run", _fake_run)

    env_setup.precompile_env(env)

    # The plotting bake is the environment's Makker @compile_workload, which
    # Pkg.precompile runs, not a separate GLMakie eval here.
    assert any("Pkg.instantiate()" in cmd for cmd in captured)
    assert any("Pkg.precompile()" in cmd for cmd in captured)


# ---------------------------------------------------------------------------
# A folder with a Julia project of its own.


@pytest.fixture
def own_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with a Julia project of its own, and a Julia that is not run."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "Project.toml").write_text('[deps]\nFoo = "uuid"\n', encoding="utf-8")
    (workspace / "Manifest.toml").write_text("[deps.Foo]\n", encoding="utf-8")
    monkeypatch.setattr("makker.julia.requirements.require_julia", lambda: None)
    monkeypatch.setattr(env_setup, "precompile_env", lambda project, **kw: None)
    return workspace


def test_a_folders_own_project_is_used_as_it_is(
    own_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = (own_project / "Project.toml").read_text()
    monkeypatch.setattr(env_setup, "resolve_and_instantiate", lambda *a, **kw: pytest.fail())
    assert prepared.project_env(own_project, []) == prepared.Made(own_project)
    assert (own_project / "Project.toml").read_text() == before
    assert not (own_project / ".makker" / "julia-env").exists()


def test_another_julia_than_the_environment_was_made_with_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.julia import requirements
    from makker.julia.fetch import own_dir
    from makker.workspace import workspace_julia_env

    env = workspace_julia_env(tmp_path)
    env.mkdir(parents=True)
    (env / "Manifest.toml").write_text('julia_version = "1.13.4"\n', encoding="utf-8")

    def julia(version: str, path: str) -> None:
        found = requirements.JuliaCheck(True, path, (1, 0, 0), version)
        monkeypatch.setattr(requirements, "check_julia", lambda: found)

    julia("1.13.4", "/usr/bin/julia")
    assert prepared.julia_changed(tmp_path) == ""
    julia("1.12.6", "/usr/bin/julia")
    assert prepared.julia_changed(tmp_path) == (
        "Julia 1.12.6 (from PATH, /usr/bin/julia) runs here, and this project's Julia "
        "environment was made with Julia 1.13.4, so it is made again for this one."
    )
    julia("1.14.0", str(own_dir() / "julia-1.14.0" / "bin" / "julia"))
    assert prepared.julia_changed(tmp_path).startswith("Julia 1.14.0 (Makker's own) runs here")
