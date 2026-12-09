"""The install scripts under ``docs/``, as far as reading them goes."""

from __future__ import annotations

from pathlib import Path

import pytest

DOCS = Path(__file__).parent.parent / "docs"


@pytest.mark.parametrize("script", ["install.sh", "install.ps1"])
def test_the_install_line_takes_no_release_from_before_its_setup(script: str) -> None:
    # The scripts are published with the docs, which can be ahead of the latest
    # release. An older Makker's `setup` is another command: not run as this one.
    assert "makker>=0.7" in (DOCS / script).read_text(encoding="utf-8")


@pytest.mark.parametrize("script", ["install.sh", "install.ps1"])
def test_the_install_line_names_a_python_with_wheels_for_every_package(script: str) -> None:
    # The newest Python uv would pick can lack wheels (dukpy, orjson and
    # zstandard on 3.15), which a machine without a compiler cannot build.
    assert '--python ">=3.12,<3.15"' in (DOCS / script).read_text(encoding="utf-8")


def test_a_uv_just_installed_is_found_where_its_installer_puts_it(tmp_path: Path) -> None:
    """The shell script, run with stand-ins for curl and uv: the installer's
    folder depends on the environment, and the script looks in the same one."""
    import os
    import shutil
    import subprocess

    sh = shutil.which("sh")
    if sh is None or os.name == "nt":
        pytest.skip("needs a POSIX shell")
    data = tmp_path / "data"
    installed = tmp_path / "bin"
    tools = tmp_path / "tools"
    for folder in (data, installed, tools):
        folder.mkdir()
    # What "installs" uv: a curl whose output, piped to sh, writes uv into
    # $XDG_DATA_HOME/../bin, as uv's installer does when only that is set.
    ran_at = tmp_path / "ran"
    uv = f'#!/bin/sh\necho "uv $*" >> {ran_at}\n[ "$1 $2" = "tool dir" ] && echo {tools}\nexit 0\n'
    (tmp_path / "uv").write_text(uv)
    curl = tools / "curl"
    curl.write_text(
        f"#!/bin/sh\necho 'cp {tmp_path / 'uv'} {installed / 'uv'}; chmod +x {installed / 'uv'}'\n"
    )
    makker = tools / "makker"
    makker.write_text(f'#!/bin/sh\necho "makker $*" >> {tmp_path / "ran"}\n')
    for script in (curl, makker):
        script.chmod(0o755)
    env = {
        "PATH": f"{tools}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "HOME": str(tmp_path / "home"),
        "XDG_DATA_HOME": str(data),
    }
    done = subprocess.run(
        [sh, str(DOCS / "install.sh"), "--yes"],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    ran = (tmp_path / "ran").read_text().splitlines()
    assert (
        ran[0].startswith(
            "uv tool install --upgrade --compile-bytecode --python >=3.12,<3.15 makker"
        )
        and ran[-1] == "makker setup --yes"
    )
