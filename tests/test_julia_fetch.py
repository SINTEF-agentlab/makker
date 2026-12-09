"""Makker's own Julia: fetching it, and using it where the machine has none."""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from makker.julia import fetch, requirements
from makker.julia.requirements import julia_on_machine  # the real one: a fixture stubs the module's

_EXE = "julia.exe" if os.name == "nt" else "julia"


def _archive(folder: Path, version: str = "9.9.9", *, zipped: bool = False) -> tuple[str, str]:
    """A build as the download site has them, as a ``file:`` address and its
    SHA-256: a ``.tar.gz``, or a ``.zip`` as the Windows build is."""
    folder.mkdir(parents=True, exist_ok=True)
    body = b"#!/bin/sh\necho julia\n"
    if zipped:
        path = folder / f"julia-{version}.zip"
        with zipfile.ZipFile(path, "w") as packed:
            packed.writestr(f"julia-{version}/bin/{_EXE}", body)
        return path.as_uri(), hashlib.sha256(path.read_bytes()).hexdigest()
    path = folder / f"julia-{version}.tar.gz"
    with tarfile.open(path, "w:gz") as packed:
        program = tarfile.TarInfo(f"julia-{version}/bin/{_EXE}")
        program.mode = 0o755
        program.size = len(body)
        packed.addfile(program, io.BytesIO(body))
    return path.as_uri(), hashlib.sha256(path.read_bytes()).hexdigest()


def _own(version: str) -> Path:
    """A Julia as ``makker setup`` leaves one."""
    julia = fetch.own_dir() / f"julia-{version}" / "bin" / _EXE
    julia.parent.mkdir(parents=True)
    julia.write_text("")
    julia.chmod(0o755)
    return julia


def _versions(monkeypatch: pytest.MonkeyPatch, by_folder: dict[Path, str]) -> None:
    """Each ``julia`` answers ``--version`` by the folder it lies in."""

    def run(argv, **_kwargs):
        version = by_folder[Path(argv[0]).parent]
        return subprocess.CompletedProcess(argv, 0, f"julia version {version}\n", "")

    monkeypatch.setattr("makker.julia.run._run", run)


def test_the_builds_are_of_the_version_and_carry_a_checksum() -> None:
    assert {system for system, _ in fetch._BUILDS} == {"Darwin", "Linux", "Windows"}
    for where, sha256 in fetch._BUILDS.values():
        assert f"julia-{fetch.JULIA_VERSION}-" in where
        assert len(sha256) == 64 and int(sha256, 16)


def test_a_system_without_an_official_build_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch.platform, "system", lambda: "Plan9")
    assert fetch.build() is None
    with pytest.raises(fetch.JuliaFetchError, match="no official Julia build"):
        fetch.fetch_julia()


def test_julia_is_fetched_checked_and_unpacked_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = _own("9.9.8")
    monkeypatch.setattr(fetch, "build", lambda: _archive(tmp_path / "site"))
    said: list[str] = []
    julia = fetch.fetch_julia(said.append)

    assert julia == fetch.own_dir() / "julia-9.9.9" / "bin" / _EXE and julia.is_file()
    assert os.name == "nt" or os.access(julia, os.X_OK)
    assert said[-2:] == ["  100% of 0 MB", "Unpacking."]
    # Only the new one is left: no older version, nothing half done.
    assert [p.name for p in fetch.own_dir().iterdir()] == ["julia-9.9.9"] and not older.exists()
    assert fetch.own_julia() == julia and fetch.is_own(str(julia))
    assert not fetch.is_own("/usr/bin/julia") and not fetch.is_own(None)


def test_julia_is_fetched_from_a_zip_as_the_windows_build_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = _own("9.9.8")
    monkeypatch.setattr(fetch, "build", lambda: _archive(tmp_path / "site", zipped=True))
    julia = fetch.fetch_julia(lambda _line: None)

    assert julia == fetch.own_dir() / "julia-9.9.9" / "bin" / _EXE and julia.is_file()
    assert [p.name for p in fetch.own_dir().iterdir()] == ["julia-9.9.9"] and not older.exists()


@pytest.mark.parametrize("zipped", [False, True])
def test_a_fetch_that_cannot_be_unpacked_says_so_and_leaves_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    zipped: bool,
) -> None:
    from makker.interfaces.cli.main import main

    def full(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    older = _own("9.9.8")
    found = _archive(tmp_path / "site", zipped=zipped)
    monkeypatch.setattr(fetch, "build", lambda: found)
    monkeypatch.setattr(zipfile.ZipFile if zipped else tarfile.TarFile, "extractall", full)
    with pytest.raises(fetch.JuliaFetchError, match="could not be unpacked") as failed:
        fetch.fetch_julia(lambda _line: None)
    assert "No space left on device" in str(failed.value)
    # The one that was there is still the only one.
    assert [p.name for p in fetch.own_dir().iterdir()] == ["julia-9.9.8"] and older.exists()

    # `makker setup` says it in a line, with what to do instead.
    monkeypatch.setattr(
        requirements, "check_julia", lambda: requirements.JuliaCheck(found=False, error="none")
    )
    assert main(["setup", "--yes", "--state-home", str(tmp_path / "state")]) == 1
    said = capsys.readouterr().err
    assert said.startswith("error: Julia could not be unpacked") and "Traceback" not in said
    assert "https://julialang.org/install" in said


def test_an_unpack_refused_for_a_moment_is_tried_again_and_a_failed_one_keeps_the_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On Windows a virus scanner holds new files open for a moment after they
    # are written, and the folder's rename is refused meanwhile.
    rename, refused = Path.rename, []

    def held(self: Path, target: Path) -> Path:
        if len(refused) < 2:
            refused.append(self)
            raise PermissionError(5, "Access is denied")
        return rename(self, target)

    monkeypatch.setattr(fetch.time, "sleep", lambda _s: None)
    monkeypatch.setattr(Path, "rename", held)
    url, sha256 = _archive(tmp_path / "site")
    monkeypatch.setattr(fetch, "build", lambda: (url, sha256))
    assert fetch.fetch_julia(lambda _line: None).is_file() and len(refused) == 2
    assert not any((fetch.own_dir().parent / "download").iterdir())  # unpacked, so gone

    # Refused for good: the download is kept, and the next try does not fetch it again.
    monkeypatch.setattr(Path, "rename", lambda *_a: (_ for _ in ()).throw(PermissionError(5, "x")))
    with pytest.raises(fetch.JuliaFetchError, match="could not be unpacked"):
        fetch.fetch_julia(lambda _line: None)
    monkeypatch.setattr(Path, "rename", rename)
    said: list[str] = []
    (tmp_path / "site" / "julia-9.9.9.tar.gz").unlink()  # the site is gone
    assert fetch.fetch_julia(said.append).is_file() and said == ["Unpacking."]


def test_a_download_that_is_not_the_expected_file_is_not_unpacked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, _ = _archive(tmp_path / "site")
    monkeypatch.setattr(fetch, "build", lambda: (url, "0" * 64))
    with pytest.raises(fetch.JuliaFetchError, match="SHA-256 differs"):
        fetch.fetch_julia(lambda _line: None)
    assert list(fetch.own_dir().iterdir()) == [] and fetch.own_julia() is None

    missing = (tmp_path / "site" / "gone.tar.gz").as_uri()
    monkeypatch.setattr(fetch, "build", lambda: (missing, "0" * 64))
    with pytest.raises(fetch.JuliaFetchError, match="could not be downloaded"):
        fetch.fetch_julia(lambda _line: None)
    assert list(fetch.own_dir().iterdir()) == []


def test_makkers_own_julia_is_used_where_path_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert not julia_on_machine()
    assert not requirements.check_julia().found

    _own("1.11.0")
    own = _own("1.13.4")  # the newest of those fetched
    _versions(monkeypatch, {own.parent: "1.13.4"})
    requirements.check_julia.cache_clear()
    assert julia_on_machine()
    check = requirements.check_julia()
    assert check.ok and check.version == (1, 13, 4) and fetch.is_own(check.path)
    # On this process's PATH, so what a session starts finds the same one.
    assert os.environ["PATH"].split(os.pathsep) == [str(own.parent), str(tmp_path / "empty")]


def test_makkers_own_julia_comes_before_one_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Julia installed later, or on the PATH of only some front ends, does
    not swap the one the project's environment was made with."""
    on_path = tmp_path / "bin" / _EXE
    on_path.parent.mkdir()
    on_path.write_text("")
    on_path.chmod(0o755)
    monkeypatch.setenv("PATH", str(on_path.parent))
    _versions(monkeypatch, {on_path.parent: "1.12.0"})
    check = requirements.check_julia()
    assert check.version == (1, 12, 0) and not fetch.is_own(check.path)

    own = _own("1.13.4")
    _versions(monkeypatch, {on_path.parent: "1.12.0", own.parent: "1.13.4"})
    requirements.check_julia.cache_clear()
    check = requirements.check_julia()
    assert check.version == (1, 13, 4) and fetch.is_own(check.path)
    assert os.environ["PATH"].split(os.pathsep)[0] == str(own.parent)


async def test_a_session_finds_makkers_own_julia_where_path_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its jobs, and a Julia on a project of the user's own, start ``julia`` by
    PATH, also before any step has asked which Julia there is."""
    from makker.agent import builder
    from makker.plugins import base as plugins
    from makker.session_host import SessionHost

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    own = _own("1.13.4")
    monkeypatch.setattr(requirements, "julia_on_machine", julia_on_machine)
    monkeypatch.setattr(plugins, "discover_plugins", lambda: [])
    monkeypatch.setattr(builder, "build_agent", lambda session, **kw: (object(), None))
    workspace = tmp_path / "ws"
    workspace.mkdir()

    host = await SessionHost.start(
        workspace=workspace, state_root=tmp_path / "sessions", surface="cli", mcp=False
    )
    try:
        assert os.environ["PATH"].split(os.pathsep)[0] == str(own.parent)
        assert host.session.jobs._job_env()["PATH"].split(os.pathsep)[0] == str(own.parent)
    finally:
        await host.aclose()
