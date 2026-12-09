"""Makker's own Julia, which ``makker setup`` fetches for a machine without one.

It is the official build of the version this release was tested with, checked
against the SHA-256 listed here and unpacked in the data folder. Nothing else
on the machine changes: no entry on PATH, no shell profile. Once fetched, it
is the Julia Makker uses, also where another is on PATH: a process puts its
``bin`` first on its own PATH (:func:`use_own`), so the kernel, a job and
anything else the session starts find the same ``julia``.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from makker.paths import state_home

JULIA_VERSION = "1.13.4"
_SITE = "https://julialang-s3.julialang.org/bin/"
# The official builds, by system and machine as Python names them: where each
# is under the site, and its SHA-256 from the site's own list
# (``bin/checksums/julia-<version>.sha256``). A new version is a new table.
_BUILDS: dict[tuple[str, str], tuple[str, str]] = {
    ("Darwin", "arm64"): (
        "mac/aarch64/1.13/julia-1.13.4-macaarch64.tar.gz",
        "8e58a1993ecbadb9a762a987eefa4e484b364a8560349609cc05e93287b9a8fe",
    ),
    ("Darwin", "x86_64"): (
        "mac/x64/1.13/julia-1.13.4-mac64.tar.gz",
        "c84de0fcb4268841f296fd56c47c27383d81358033428389b0d1882b110b9bcd",
    ),
    ("Linux", "x86_64"): (
        "linux/x64/1.13/julia-1.13.4-linux-x86_64.tar.gz",
        "cf1658f13b91facccd57d41464d7125a0e48a1d24f49062d71532d04d4ec4130",
    ),
    ("Linux", "aarch64"): (
        "linux/aarch64/1.13/julia-1.13.4-linux-aarch64.tar.gz",
        "d1814cb51e49a1ecd0c95ff0e4ac267ec5ddaba051f5eed2d866d55e40274de5",
    ),
    ("Windows", "AMD64"): (
        "winnt/x64/1.13/julia-1.13.4-win64.zip",
        "ce956aa7c158be0e87be8b0857d950afab3b54e061e1b08f868087731d81417c",
    ),
}
INSTALL_HINT = "Install Julia yourself (https://julialang.org/install), then open a new terminal."


class JuliaFetchError(RuntimeError):
    pass


def own_dir() -> Path:
    """Where Makker's own Julia is unpacked, one folder per version."""
    return state_home() / "julia" / "dist"


def own_julia() -> Path | None:
    """The ``julia`` that ``makker setup`` fetched, the newest if there are several."""
    name = "julia.exe" if os.name == "nt" else "julia"
    found = sorted(
        own_dir().glob(f"julia-*/bin/{name}"),
        key=lambda path: [int(n) for n in re.findall(r"\d+", path.parts[-3])],
    )
    return found[-1] if found else None


def is_own(path: str | None) -> bool:
    return path is not None and own_dir() in Path(path).parents


def use_own() -> str | None:
    """Put Makker's own Julia first on this process's PATH, when there is one."""
    own = own_julia()
    if own is None:
        return None
    rest = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p != str(own.parent)]
    os.environ["PATH"] = os.pathsep.join([str(own.parent), *rest])
    return str(own)


def build() -> tuple[str, str] | None:
    """This system's official build: its address and SHA-256. None where there is none."""
    system = platform.system()
    if system == "Linux" and platform.libc_ver()[0] != "glibc":
        return None
    found = _BUILDS.get((system, platform.machine()))
    return (_SITE + found[0], found[1]) if found else None


def fetch_julia(report: Callable[[str], None] = print) -> Path:
    """Download this system's build, check it and unpack it. Returns its ``julia``.

    The folder appears whole or not at all, and an older one is removed after.
    """
    found = build()
    if found is None:
        raise JuliaFetchError(f"There is no official Julia build for this system. {INSTALL_HINT}")
    url, sha256 = found
    home = own_dir()
    # Kept until it is unpacked, so that a failed unpack does not cost the download.
    archive = home.parent / "download" / url.rsplit("/", 1)[-1]
    try:
        home.mkdir(parents=True, exist_ok=True)
        if not (archive.is_file() and _sha256(archive) == sha256):
            archive.parent.mkdir(exist_ok=True)
            _download(url, archive, sha256, report)
        with tempfile.TemporaryDirectory(dir=home, prefix=".fetch-") as tmp:
            report("Unpacking.")
            unpacked = Path(tmp) / "unpacked"
            if archive.suffix == ".zip":
                with zipfile.ZipFile(archive) as packed:
                    packed.extractall(unpacked)
            else:
                with tarfile.open(archive) as packed:
                    packed.extractall(unpacked, filter="data")
            (top,) = unpacked.iterdir()  # julia-<version>/
            target = home / top.name
            shutil.rmtree(target, ignore_errors=True)
            _move(top, target)
    except OSError as exc:  # a full disk, a file another program still holds
        raise JuliaFetchError(
            f"Julia could not be unpacked into {home}: {exc}. Run `makker setup` again, "
            f"or: {INSTALL_HINT}"
        ) from exc
    archive.unlink(missing_ok=True)
    for other in home.glob("julia-*"):
        if other != target:
            shutil.rmtree(other, ignore_errors=True)
    julia = own_julia()
    if julia is None:
        raise JuliaFetchError(f"The Julia build at {url} holds no `julia`. {INSTALL_HINT}")
    return julia


def _move(source: Path, target: Path) -> None:
    """Rename, tried again for a few seconds: on Windows a virus scanner holds
    files it has just seen written for a moment, and the rename is refused."""
    for wait in (0.5, 1, 2, 4):
        try:
            return source.rename(target)
        except PermissionError:
            time.sleep(wait)
    source.rename(target)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as packed:
        while chunk := packed.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, to: Path, sha256: str, report: Callable[[str], None]) -> None:
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=60) as reply, to.open("wb") as out:
            total = int(reply.headers.get("Content-Length") or 0)
            done = tenths = 0
            while chunk := reply.read(1 << 20):
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if total and done * 10 // total > tenths:
                    tenths = done * 10 // total
                    report(f"  {tenths * 10}% of {total / 1e6:.0f} MB")
    except OSError as exc:  # no network, a refused address, a full disk
        raise JuliaFetchError(
            f"Julia could not be downloaded from {url}: {exc}. Run `makker setup` again, "
            f"or: {INSTALL_HINT}"
        ) from exc
    if digest.hexdigest() != sha256:
        to.unlink(missing_ok=True)
        raise JuliaFetchError(
            f"The download from {url} is not the file Makker expects (its SHA-256 differs), "
            "so it was not unpacked. Run `makker setup` again."
        )
