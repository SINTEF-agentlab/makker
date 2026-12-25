"""``makker upgrade``: bring the install and the Julia packages up to date.

Three things can fall behind. The install: a newer Makker may be released. The
machine: the Julia packages prepared on it are for the Makker that prepared them.
The folder: its Julia environment is a copy of one prepared on the machine, and
follows it. One command handles them in order: upgrade Makker the right way for
how it was installed, prepare again what the machine has prepared, then make the
current folder's Julia environment follow.

``--check`` reports them without changing anything; ``--env-only`` skips the first
step (also how a freshly upgraded install is asked to do the rest).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from makker import __version__
from makker.interfaces.cli._helpers import add_workspace_flags, env_plugins
from makker.paths import workspace_root
from makker.update_check import (
    install_info,
    is_newer,
    refresh_cache,
    upgrade_command,
    uv_tool_name,
    uv_upgrade,
)

# The Windows upgrade finishes after this process exits, so the new version updates
# the workspace when it next launches there instead.
_NEXT_LAUNCH_HINT = (
    "A folder's Julia environment follows the new version the next time a session "
    "starts there (or run `makker upgrade --env-only`)."
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="makker upgrade",
        description=(
            "Upgrade Makker to the latest release, then bring the Julia packages "
            "prepared on this machine, and this folder's Julia environment, up to "
            "what it supports."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Report the installed and latest versions and this folder's environment; "
            "change nothing."
        ),
    )
    parser.add_argument(
        "--env-only",
        action="store_true",
        help="Only update the Julia packages and environment; don't upgrade Makker itself.",
    )
    parser.add_argument(
        "--sysimage",
        choices=("rebuild", "off"),
        help=(
            "When this folder starts from a system image, rebuild it after the update "
            "or stop using one. Asked when run from a terminal; otherwise it is rebuilt."
        ),
    )
    add_workspace_flags(parser)
    return parser


def run(args: argparse.Namespace) -> int:
    ws = workspace_root()
    if args.env_only:
        return update_workspace_env(ws, sysimage=args.sysimage)

    info = install_info()
    latest = refresh_cache(force=True)  # synchronous, bypasses the cache TTL
    print(f"Installed: {__version__}")
    print(f"Latest:    {latest or 'unknown (offline, or no release published yet)'}")
    newer = latest is not None and is_newer(latest)

    if args.check:
        if newer:
            print(f"\nA newer version is available. Upgrade with `{upgrade_command(info)}`.")
        elif latest is not None:
            print("\nYou're on the latest version.")
        _report_workspace_env(ws)
        return 0

    if newer and info.method not in {"editable", "unknown"}:
        # Upgrade the install, then let the *new* version update the environment:
        # this process still runs the old code and the old plugin lists.
        code = _run_uv_tool_upgrade()
        if code != 0 or os.name == "nt":
            return code
        return _env_step_with_new_install(ws, args)

    if newer and info.method == "editable":
        where = f" (in {info.location})" if info.location else ""
        print(
            f"\nThis is a development checkout{where}. Update it with "
            f"`{upgrade_command(info)}`, then run `makker upgrade` again to update "
            "this folder's Julia environment."
        )
        return 0
    if newer:
        print(
            "\nMakker isn't installed as a managed package, so it can't upgrade "
            "itself. Install it with `uv tool install makker`.",
            file=sys.stderr,
        )
    elif latest is not None:
        print("\nYou're on the latest version.")
    return update_workspace_env(ws, sysimage=args.sysimage)


# ---------------------------------------------------------------------------
# What the machine has prepared.


def _outgrown() -> list:
    """The prepared environments this Makker has outgrown: ``None`` for the
    base, else the plugin. One the machine never prepared is not among them."""
    from makker.julia import prepared
    from makker.plugins import environments

    had = [None, *environments.by_name().values()]
    return [
        each
        for each in had
        if prepared.env_dir(each.name if each else prepared.BASE).is_dir()
        and not prepared.ready(each)
    ]


def _named(outgrown: list) -> str:
    return ", ".join(each.label if each else "the base" for each in outgrown)


def renew_prepared() -> list:
    """Prepare again what the machine has prepared and this Makker has outgrown.

    Here, where waiting is expected, and not behind the first session after
    the upgrade. Projects follow at their next session, in seconds. Returns what
    could not be prepared, as ``_outgrown`` lists it: one plugin that fails does
    not keep the others back.
    """
    from makker.julia.env_setup import EnvSetupError
    from makker.julia.requirements import JuliaRequirementError

    outgrown = _outgrown()
    failed = []
    for each in outgrown:
        try:
            _prepare([each])
        except JuliaRequirementError as exc:  # holds for all of them
            print(f"error: {exc}", file=sys.stderr)
            return outgrown
        except EnvSetupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            failed.append(each)
    return failed


def _prepare(which: list) -> None:
    """Prepare each of ``which`` (``None`` for the base) with its work shown,
    saying first what it is and that it takes time."""
    from makker.julia import prepared

    if not which:
        return
    print(
        f"Preparing this machine's Julia packages for this version of Makker "
        f"({_named(which)}), which takes a few minutes.",
        flush=True,
    )
    for each in which:
        prepared.prepare(each)


# ---------------------------------------------------------------------------
# The folder's Julia environment.


def env_behind(ws: Path) -> bool:
    """Whether the Julia packages prepared on this machine, or this folder's
    environment, are behind this version of Makker. Reads files only."""
    from makker.julia import prepared

    return bool(_outgrown()) or not prepared.current(ws, env_plugins(ws))


def _has_env(ws: Path) -> bool:
    """Whether this folder has a Julia environment Makker makes."""
    from makker.workspace import user_owns_root_project, workspace_julia_env

    return not user_owns_root_project(ws) and (workspace_julia_env(ws) / "Project.toml").is_file()


def _report_workspace_env(ws: Path) -> None:
    from makker.julia import prepared

    if outgrown := _outgrown():
        print(
            f"The Julia packages prepared on this machine ({_named(outgrown)}) are for "
            "another version of Makker. Prepare them again with `makker upgrade --env-only`."
        )
    if not _has_env(ws):
        return
    if prepared.current(ws, env_plugins(ws)):
        print("This folder's Julia environment is up to date.")
    else:
        print(
            "This folder's Julia environment is to be brought up to date for this "
            "version of Makker. Do it now with `makker upgrade --env-only`."
        )


def update_workspace_env(ws: Path, *, sysimage: str | None = None) -> int:
    """Bring this folder's Julia environment to what the installed version makes.

    ``sysimage`` (``"rebuild"`` or ``"off"``) answers the system image question in
    advance; see ``decide_sysimage``. What the machine has prepared comes first:
    the folder's environment is a copy that follows it.
    """
    from makker.julia import prepared
    from makker.julia.env_setup import EnvSetupError
    from makker.julia.requirements import JuliaRequirementError

    plugins = env_plugins(ws)
    here = {None, *(plugin.name for plugin in plugins)}
    if any((each and each.name) in here for each in renew_prepared()):
        return 1
    if not _has_env(ws):
        print("No Julia environment Makker makes in this folder, so nothing else to update.")
        return 0
    if prepared.current(ws, plugins):
        print("This folder's Julia environment is up to date.")
        return 0
    # Asked first, before what can be minutes of work: the image is built from
    # the packages as they are.
    rebuild_image = decide_sysimage(ws, interactive=sys.stdin.isatty(), choice=sysimage)
    print("Bringing this folder's Julia environment up to date for this version of Makker.")
    try:
        # What it is made from, where the machine has not prepared it yet (it
        # has nothing, coming from a version before these were kept): here,
        # with the work shown, and not in silence behind the folder's own.
        base = [] if prepared.ready() else [None]
        _prepare([*base, *prepared.unprepared(ws, plugins)])
        made = prepared.project_env(ws, plugins)
    except (EnvSetupError, JuliaRequirementError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(made.note or f"Updated the Julia environment at {made.path}.")
    return 0 if not rebuild_image or _build_sysimage(ws) else 1


def _build_sysimage(ws: Path) -> bool:
    """Build this folder's system image for the environment as it is now.

    A failure is loud and fatal: the folder is set to start from an image it
    does not have, and every later launch would refuse until someone noticed.
    """

    from makker import sysimage_build
    from makker.interfaces.cli.sysimage import build_for_workspace
    from makker.workspace import load_workspace_config

    config = load_workspace_config(ws)
    print(
        f"\nBuilding the Julia system image (about {sysimage_build.TYPICAL_BUILD_MINUTES} "
        "minutes; it compiles every package in the environment into one file)..."
    )
    if build_for_workspace(ws, config.plugins, config, skip_current=True):
        return True
    print(
        "The environment is ready, but this folder is set to start from a "
        "system image it does not have. Retry with `makker sysimage build`, "
        "or drop the setting with `makker sysimage clear`.",
        file=sys.stderr,
    )
    return False


def decide_sysimage(ws: Path, *, interactive: bool, choice: str | None = None) -> bool:
    """Whether to rebuild this folder's system image after updating its environment.

    The image is built from the old packages, so every session would start without
    it until it is rebuilt. Rebuilding takes a while, so the user chooses between
    that and turning the image off: up front with ``choice`` (``"rebuild"`` or
    ``"off"``, as the web UI does), or when asked in a terminal. Otherwise it is
    rebuilt.
    """

    from makker import sysimage as sysimage_mod
    from makker.sysimage_build import TYPICAL_BUILD_MINUTES
    from makker.workspace import load_workspace_config, update_workspace_config

    if not load_workspace_config(ws).sysimage:
        return False
    asked = choice is None and interactive
    if asked:
        rebuild = _ask(
            f"This folder starts Julia from a system image, which must be rebuilt for the "
            f"new packages (about {TYPICAL_BUILD_MINUTES} minutes). Rebuild it? If not, "
            "the folder stops using one; build it later with `makker sysimage build`. "
            "[Y/n] "
        )
        choice = "rebuild" if rebuild else "off"
    if choice != "off":
        if not asked:
            print(
                f"This folder starts from a system image, so it will be rebuilt for the new "
                f"packages (about {TYPICAL_BUILD_MINUTES} minutes).",
                flush=True,
            )
        return True
    sysimage_mod.clear(ws)
    update_workspace_config(ws, sysimage=False)
    print("This folder no longer starts from a system image.", flush=True)
    return False


def _ask(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() in ("", "y", "yes")
    except EOFError:
        return False


def _env_step_with_new_install(ws: Path, args: argparse.Namespace) -> int:
    """Run the environment update with the newly installed Makker, passing on
    the flags that step reads."""

    # The launcher this process started from: uv has just upgraded it in place.
    # Looking it up on PATH instead could find another install entirely, so when
    # Makker was not started through its own launcher (it runs inside another
    # tool, say) the interpreter of this same environment stands in for it.
    launcher = Path(sys.argv[0])
    if launcher.name.startswith("makker") and launcher.exists():
        command = [str(launcher)]
    else:
        command = [sys.executable, "-m", "makker"]
    flags = ["--workspace", str(ws)]
    if args.state_home is not None:
        flags += ["--state-home", str(args.state_home.resolve())]
    if args.sysimage is not None:
        flags += ["--sysimage", args.sysimage]
    print("\n$ makker upgrade --env-only", flush=True)
    return subprocess.run([*command, "upgrade", "--env-only", *flags], check=False).returncode


def _run_uv_tool_upgrade() -> int:
    if shutil.which("uv") is None:
        print(
            "\nerror: `uv` is not on PATH, so the install can't be upgraded "
            "automatically. Install uv (https://docs.astral.sh/uv/), then run "
            f"`uv tool upgrade {uv_tool_name()}`.",
            file=sys.stderr,
        )
        return 1

    argv = uv_upgrade()
    if os.name == "nt":
        return _upgrade_detached_windows(argv)

    print(f"\n$ {' '.join(argv)}", flush=True)
    result = subprocess.run(argv, check=False)
    if result.returncode != 0:
        print(
            f"\nerror: upgrade failed (uv exited {result.returncode}).",
            file=sys.stderr,
        )
    return result.returncode


def _upgrade_detached_windows(argv: list[str]) -> int:
    """Run the upgrade in a separate console, then let this process exit.

    On Windows the running ``makker.exe`` launcher is locked, so ``uv tool
    upgrade`` can't overwrite it from within this process (it fails copying the
    entrypoint). Launch uv in its own console and return so Makker exits and
    frees the executable; uv builds and updates the venv first, reaching the
    launcher copy only after we're gone. Falls back to manual instructions if the
    detached launch can't start.
    """

    new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    try:
        subprocess.Popen(argv, creationflags=new_console, close_fds=True)
    except OSError as exc:
        print(
            f"\nerror: couldn't start the upgrade ({exc}). Run it yourself from a "
            f"new terminal (not from inside Makker):\n    uv tool upgrade {uv_tool_name()}",
            file=sys.stderr,
        )
        return 1
    print(
        "\nUpgrading in a new window. Windows can't replace Makker's own "
        "running executable, so this process will exit to release it — reopen "
        f"Makker once the other window finishes.\n{_NEXT_LAUNCH_HINT}"
    )
    return 0
