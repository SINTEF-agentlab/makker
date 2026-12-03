"""``makker init`` / ``makker setup`` subcommand."""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace as dc_replace
from pathlib import Path

from makker.interfaces.cli._helpers import (
    add_workspace_flags,
    folder_simulator,
    not_set_up,
)
from makker.paths import workspace_root
from makker.simulators import registry
from makker.workspace import (
    WorkspaceConfig,
    load_workspace_config,
    merge_simulator_config,
    workspace_config_path,
    write_workspace_config,
)

INIT_COMMANDS = frozenset({"init", "setup"})


def build_parser(prog: str = "makker init") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument(
        "--sim",
        choices=registry.names(),
        required=False,
        help=(
            "Simulator to bootstrap. If omitted, auto-detect from Project.toml. A "
            "folder with plugins, or --python, needs none."
        ),
    )
    parser.add_argument(
        "--source-path",
        type=Path,
        default=None,
        help=(
            "Local checkout of the simulator package to ``Pkg.develop``. "
            "Persisted to .makker/config.toml."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Replace an existing workspace Julia env with a fresh copy of the "
            "simulator template, discarding packages added to it. To update it in "
            "place instead, run `makker upgrade`."
        ),
    )
    # Precompile is on by default: a fresh workspace should be ready for any
    # interface, so the first session doesn't stall for minutes baking the env (and
    # the web-plotting overlay). `--no-precompile` is the quick-bootstrap escape
    # hatch (CI, "I'll bake later"); the first session then builds what's missing.
    parser.add_argument(
        "--precompile",
        "--instantiate",
        action="store_true",
        dest="precompile",
        help="Instantiate + precompile the env and the web-plotting overlay (the default).",
    )
    parser.add_argument(
        "--no-precompile",
        action="store_false",
        dest="precompile",
        help="Skip the bake; bootstrap config + env only (the first session builds the rest).",
    )
    parser.set_defaults(precompile=True)
    # Opt-in, and sticky once taken: the setting is written to the folder's
    # config, so a later plain `init` here rebuilds the image without being asked
    # again. That matters because it roughly triples what `init` costs, which is
    # a bad default for the users who never wanted one.
    parser.add_argument(
        "--sysimage",
        action="store_true",
        help=(
            "Also build a Julia system image for this folder, and start from it "
            "from now on. Adds a long build (tens of minutes) to init, and takes "
            "most of the package loading out of every session afterwards."
        ),
    )
    parser.add_argument(
        "--python",
        action="store_true",
        help=(
            "Give sessions in this folder a Python REPL, with a Python environment "
            "of the folder's own (made on first use). With a simulator it runs beside "
            "the Julia REPL; without one it makes the folder a project of its own."
        ),
    )
    add_workspace_flags(parser)
    return parser


def run(args: argparse.Namespace) -> int:
    from makker.julia.requirements import JuliaRequirementError, require_julia
    from makker.simulators.env_setup import EnvSetupError, bootstrap_workspace

    ws = workspace_root()
    config = load_workspace_config(ws)

    sim_name = folder_simulator(args.sim, ws)
    if sim_name is None:
        return _init_without_simulator(args, ws, config)

    # Fail early with clear remediation if Julia is missing or too old.
    try:
        require_julia()
    except JuliaRequirementError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        adapter = registry.get(sim_name)
    except KeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    sim_cfg = config.simulator_config(sim_name)
    source_path = args.source_path or sim_cfg.source_path

    try:
        project = bootstrap_workspace(
            adapter,
            workspace=ws,
            source_path=source_path,
            precompile=args.precompile,
            force=args.force,
        )
    except EnvSetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    new_config = config
    if new_config.simulator != sim_name:
        new_config = new_config.with_simulator(sim_name)
    if source_path is not None:
        new_config = merge_simulator_config(new_config, sim_name, source_path=source_path)
    if args.sysimage:
        new_config = dc_replace(new_config, sysimage=True)
    if args.python:
        new_config = dc_replace(new_config, python=True)
    write_workspace_config(new_config, workspace=ws)

    print(f"Workspace ready at {ws}")
    print(f"  config:        {workspace_config_path(ws)}")
    print(f"  julia project: {project}")
    if source_path is not None:
        print(f"  dev source:    {source_path}")
    if args.force:
        print("  env:           replaced from template (--force)")
    if args.precompile:
        from makker.workspace import warm_failure_is_current

        # Not "done" when the package that makes a session start fast did not build.
        if warm_failure_is_current(project):
            print("  precompile:    done, except the fast start-up (see `makker doctor`)")
        else:
            print("  precompile:    done (Pkg.instantiate + Pkg.precompile)")
        _note_headless_plotting()
    else:
        print("  precompile:    skipped (--no-precompile); the first session will build the env")

    # Last, and only when this folder has opted in. The precompiled environment
    # above is the build's input, not a duplicate of it: the image is a snapshot
    # of the packages as they load, and they load from what precompile just baked.
    if (args.sysimage or new_config.sysimage) and not _build_sysimage(
        adapter, ws, project, new_config
    ):
        return 1

    _maybe_prompt_for_provider_key(new_config)
    return 0


def _init_without_simulator(args: argparse.Namespace, ws: Path, config: WorkspaceConfig) -> int:
    """Set up a project that names no simulator: its plugins, or Python alone.
    Nothing of Julia is checked or installed."""
    if not (config.plugins or args.python or config.python):
        print(f"error: {not_set_up()}", file=sys.stderr)
        return 2
    if args.python:
        config = dc_replace(config, python=True)
    write_workspace_config(config, workspace=ws)
    print(f"Workspace ready at {ws}")
    print(f"  config:        {workspace_config_path(ws)}")
    if config.plugins:
        print(f"  plugins:    {', '.join(config.plugins)}")
    if config.python is not False:
        print("  python:        its environment is made on the first `run_python`")
    _maybe_prompt_for_provider_key(config)
    return 0


def _build_sysimage(adapter, ws: Path, project: Path, config) -> bool:
    """Build this folder's system image as the final step of ``init``.

    Delegates to the one shared build path, with ``skip_current``: a re-``init``
    of a folder whose image still matches its environment gets its image left
    alone instead of an identical twenty-minute rebuild. A failure is loud and
    fatal to ``init``, because the folder is now set to start from an image it
    does not have, and every later launch would refuse until someone noticed.
    """

    from makker import sysimage_build
    from makker.interfaces.cli.sysimage import build_for_workspace

    print(
        f"\nBuilding the Julia system image (about {sysimage_build.TYPICAL_BUILD_MINUTES} "
        "minutes; it compiles every package in the environment into one file)..."
    )
    if build_for_workspace(adapter, ws, project, config, skip_current=True):
        return True
    print(
        "The environment is ready, but this folder is set to start from a "
        "system image it does not have. Retry with `makker sysimage build`, "
        "or drop the setting with `makker sysimage clear`.",
        file=sys.stderr,
    )
    return False


def _note_headless_plotting() -> None:
    """After precompiling, note when GLMakie can't render here (headless, no xvfb).

    The plot warm-up is best-effort and silently skipped on a headless box, so
    without this the user wouldn't learn that plotting needs xvfb until a plot
    call fails mid-session. Simulation itself is unaffected.
    """

    from makker.display import (
        plotting_display_available,
        xvfb_opted_out,
    )

    if plotting_display_available():
        return
    hint = (
        "unset MAKKER_NO_XVFB and install xvfb"
        if xvfb_opted_out()
        else "install xvfb (e.g. `sudo apt-get install -y xvfb`)"
    )
    print(
        "  note:          no display and xvfb not available, so GLMakie plotting "
        f"is unavailable here.\n                 To enable plots, {hint}. "
        "Simulation works without it."
    )


def _maybe_prompt_for_provider_key(config: WorkspaceConfig) -> None:
    """Offer to save an API key when the resolved model's provider has none.

    Prompts only with a TTY; otherwise prints a note. Local models are skipped.
    """
    import getpass
    import sys

    from makker.credentials import missing_credential, store_credential
    from makker.models import provider_info, resolve_model
    from makker.user_config import load_user_config

    model_id = resolve_model(
        None, workspace_model=config.model, user_model=load_user_config().model
    )
    env_var = missing_credential(model_id)
    if env_var is None:
        return

    info = provider_info(model_id)
    label = info.label if info else model_id
    if not sys.stdin.isatty():
        provider = model_id.partition(":")[0]
        print(
            f"\nNote: {label} needs {env_var}, which isn't set. Set it with "
            f"`makker key {provider}`, add it to your shell or a .env, or launch "
            "`makker` and pick a model to be prompted for it.",
            file=sys.stderr,
        )
        return

    print(f"\n{label} ({model_id}) needs an API key, but {env_var} isn't set.")
    try:
        value = getpass.getpass(
            f"Paste {env_var} to save it for future runs (leave blank to skip): "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if not value:
        print(
            "Skipped. Set it later with `makker key <provider>`, the model selector, "
            "a .env, or your shell."
        )
        return
    path = store_credential(env_var, value)
    print(f"Saved {env_var} to {path}.")
