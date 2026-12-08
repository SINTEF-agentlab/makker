"""``makker sysimage`` subcommand: build, inspect and remove a system image.

Building one is the slowest thing Makker does, and the folder that has one
is expected to keep it. So the two commands that change what is on disk also
change the folder's setting to match: a successful build turns the image on, and
clearing it turns it off. Leaving those apart is how a workspace ends up either
asking for an image it no longer has, or quietly taking the slow path over an
image it does.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace as dc_replace
from pathlib import Path

from makker.interfaces.cli._helpers import (
    add_plugin_flags,
    add_workspace_flags,
    env_plugins,
    named_plugins,
    put_named_plugins,
)
from makker.paths import workspace_root
from makker.workspace import (
    load_workspace_config,
    resolve_julia_project,
    write_workspace_config,
)

ACTIONS = ("build", "status", "clear")


def build_parser(prog: str = "makker sysimage") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Manage this folder's Julia system image: every package it uses, "
            "pre-linked into one file the session starts from."
        ),
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=ACTIONS,
        help="build a new image, show the current one (default), or remove it.",
    )
    add_plugin_flags(parser)
    parser.add_argument(
        "--cpu-target",
        default="native",
        help=(
            "CPU the image is compiled for. The default, 'native', is the fastest "
            "code for this machine and will not run on another. Pass a portable "
            "target (e.g. 'generic') to build an image for other hardware."
        ),
    )
    add_workspace_flags(parser)
    return parser


def run(args: argparse.Namespace) -> int:
    from makker import sysimage as sysimage_mod
    from makker import sysimage_build

    ws = workspace_root()
    config = load_workspace_config(ws)
    project = resolve_julia_project(ws)

    if args.action == "status":
        print(sysimage_build.describe(ws, project))
        return 0

    if args.action == "clear":
        try:
            removed = sysimage_mod.clear(ws)
        except OSError as exc:
            print(f"Could not remove the system image: {exc}", file=sys.stderr)
            return 1
        print("Removed the system image." if removed else "No system image to remove.")
        # Turned off in the same breath. A folder still set to use an image it no
        # longer has would start Julia without one, and say so, at every launch.
        if config.sysimage:
            write_workspace_config(dc_replace(config, sysimage=False), workspace=ws)
            print("This folder no longer starts from one.")
        return 0

    return _build(args, ws, project, config)


def _build(args: argparse.Namespace, ws: Path, project: Path, config) -> int:
    from makker.julia.requirements import JuliaRequirementError, require_julia

    try:
        require_julia()
    except JuliaRequirementError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    from makker.plugins import listing

    if named_plugins(args):
        if not put_named_plugins(args, ws):
            return 2
        config = load_workspace_config(ws)
    entries = listing.project_list(ws, config)
    return 0 if build_for_workspace(ws, entries, config, cpu_target=args.cpu_target) else 1


def build_for_workspace(
    ws: Path,
    entries: Sequence[str],
    config,
    *,
    cpu_target: str = "native",
    skip_current: bool = False,
) -> bool:
    """Make the project's environment current, build and install the image of
    it, and record the folder's opt-in.

    The one build path. ``skip_current`` is for a caller that builds as one step
    of a larger command: an image that still matches the environment just made
    is left alone rather than rebuilt identically, since a rebuild costs tens of
    minutes and changes nothing. The explicit command never skips: asking for a
    build gets one.
    """

    from makker import sysimage as sysimage_mod
    from makker import sysimage_build
    from makker.julia.env_setup import EnvSetupError
    from makker.plugins.base import collect_warm_code, discover_plugins

    result = None
    try:
        project = prepare_environment(ws, entries)
        current = (
            skip_current
            and sysimage_mod.decide(ws, project, enabled=True).status == sysimage_mod.CURRENT
        )
        if current:
            print("\nSystem image already matches this environment; skipping the rebuild.")
        else:
            result = sysimage_build.build(
                workspace=ws,
                julia_project=project,
                cpu_target=cpu_target,
                warmup_code=collect_warm_code(discover_plugins()),
            )
    except (EnvSetupError, sysimage_build.SysimageBuildError) as exc:
        print(f"\nerror: {exc}", file=sys.stderr)
        return False
    except KeyboardInterrupt:
        # Nothing was installed: the image is built under a temporary name and
        # only moved into place once it has passed verification.
        print("\nBuild interrupted; the existing image (if any) is untouched.", file=sys.stderr)
        return False
    if result is not None:
        print(f"\nSystem image built in {result.seconds / 60:.0f} min: {result.path}")
        print(
            f"  contains: {result.contained} packages "
            f"({len(result.packages)} direct dependencies and everything they load)"
        )
        if result.warmup_failures:
            # Said again, at the end, where it cannot be missed: the warning
            # itself went by thousands of lines ago, and the image looks
            # perfectly healthy afterwards: it is only slower at the work the
            # snippet was there to bake, which is usually the first plot.
            print(
                f"  warning: {len(result.warmup_failures)} warm-up snippet(s) failed, so "
                "what they cover is not baked in and a session compiles it at first use:",
                file=sys.stderr,
            )
            for failure in result.warmup_failures:
                print(f"    {failure}", file=sys.stderr)
    # Read again: a build takes long enough for the config to be changed meanwhile.
    config = load_workspace_config(ws)
    if config.sysimage is not True:
        write_workspace_config(dc_replace(config, sysimage=True), workspace=ws)
        print("  this folder now starts from it; `--no-sysimage` skips it for one run.")
    return True


def prepare_environment(ws: Path, entries: Sequence[str]) -> Path:
    """Make the project's Julia environment what a session would run against,
    with the packages of the plugins its list names and of the installed ones;
    where it is."""

    from makker.julia import prepared
    from makker.sysimage_build import apply_windows_preferences

    made = prepared.project_env(ws, env_plugins(ws, entries))
    if made.note:
        print(made.note)
    apply_windows_preferences(made.path)
    return made.path
